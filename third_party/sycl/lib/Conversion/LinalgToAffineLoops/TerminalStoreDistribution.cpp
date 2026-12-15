#include "sycl/include/Conversion/LinalgToAffineLoops/Passes.h"
#include "sycl/include/Utils/StridedCopy.h"
#include "mlir/Dialect/Affine/IR/AffineOps.h"
#include "mlir/Dialect/Arith/IR/Arith.h"
#include "mlir/Dialect/Func/IR/FuncOps.h"
#include "mlir/Dialect/GPU/IR/GPUDialect.h"
#include "mlir/Dialect/MemRef/IR/MemRef.h"
#include "mlir/Dialect/SCF/IR/SCF.h"
#include "mlir/Dialect/Utils/StaticValueUtils.h"
#include "mlir/IR/BuiltinOps.h"
#include "mlir/Interfaces/SideEffectInterfaces.h"
#include "mlir/IR/SymbolTable.h"
#include "llvm/ADT/STLExtras.h"
#include "llvm/ADT/DenseSet.h"
#include <algorithm>
#include <limits>
#include <optional>

using namespace mlir;
namespace {
static bool defaultMemoryAttributes(Operation *op, bool half = false) {
  for (NamedAttribute attr : op->getAttrs()) {
    if (half && isa<affine::AffineLoadOp>(op) &&
        attr.getName().strref() == "map" && isa<AffineMapAttr>(attr.getValue()))
      continue;
    if (half && attr.getName().strref() == "sycl.scalar_half_bits" &&
        isa<UnitAttr>(attr.getValue()))
      continue;
    auto value = dyn_cast<BoolAttr>(attr.getValue());
    if (attr.getName().strref() != "nontemporal" || !value || value.getValue())
      return false;
  }
  return true;
}

static bool groupUniform(Value v, func::FuncOp function, DenseSet<Value> &known) {
  if (known.contains(v)) return true;
  if (auto arg = dyn_cast<BlockArgument>(v))
    return arg.getOwner() == &function.front();
  Operation *op = v.getDefiningOp();
  if (!op) return false;
  // This backend emits gpu.global_id as Triton program/work-group ID.
  if (isa<gpu::GlobalIdOp, arith::ConstantOp>(op)) return true;
  if (op->getNumRegions() || !isMemoryEffectFree(op) ||
      !(isa<affine::AffineApplyOp>(op) ||
        op->getName().getDialectNamespace() == "arith")) return false;
  if (!llvm::all_of(op->getOperands(), [&](Value x) {
        return groupUniform(x, function, known);
      })) return false;
  known.insert(v);
  return true;
}

static bool unsafePriorPhase(affine::AffineForOp root, bool requireParallelReads) {
  bool unsafe = false;
  for (Operation &phase : *root->getBlock()) {
    if (&phase == root.getOperation()) break;
    // On short output copies the extra distribution barrier can cost more
    // than it saves if a serial input phase dominates the kernel. Test the
    // actual schedule, including loads that feed a later local transpose.
    bool serial = requireParallelReads && !phase.hasAttr("sycl.distribute");
    phase.walk([&](Operation *op) {
      if (serial) {
        Value source;
        if (auto l = dyn_cast<memref::LoadOp>(op)) source = l.getMemRef();
        if (auto l = dyn_cast<affine::AffineLoadOp>(op)) source = l.getMemRef();
        if (source && !source.getDefiningOp<memref::AllocOp>()) unsafe = true;
      }
      Value target;
      if (auto s = dyn_cast<memref::StoreOp>(op)) target = s.getMemRef();
      if (auto s = dyn_cast<affine::AffineStoreOp>(op)) target = s.getMemRef();
      if (target) {
        if (!target.getDefiningOp<memref::AllocOp>()) unsafe = true;
      } else if (op->getNumRegions()) {
        if (!isa<affine::AffineForOp, scf::ForOp, scf::IfOp>(op)) unsafe = true;
      } else if (!isa<memref::AllocOp, memref::LoadOp, affine::AffineLoadOp,
                      memref::ReinterpretCastOp, memref::DeallocOp,
                      affine::AffineYieldOp, scf::YieldOp, gpu::BarrierOp>(op) &&
                 !isMemoryEffectFree(op)) unsafe = true;
    });
  }
  return unsafe;
}

// Coefficients are interpreted modulo 2^bits. Add/multiply-by-constant and
// integer casts preserve this congruence at the smallest width along the path,
// even if a uniform base causes signed wrap before widening to index. Proving
// injectivity modulo that width therefore proves actual address injectivity.
struct LinearForm {
  SmallVector<int64_t> coefficients;
  unsigned bits = 64;
};
static unsigned width(Type type) {
  if (type.isIndex()) return 64;
  if (auto integer = dyn_cast<IntegerType>(type)) return integer.getWidth();
  return 0;
}
static bool assignChecked(int64_t &out, __int128 value) {
  if (value < std::numeric_limits<int64_t>::min() ||
      value > std::numeric_limits<int64_t>::max()) return false;
  out = static_cast<int64_t>(value);
  return true;
}
static std::optional<LinearForm> addressForm(
    Value value, affine::AffineForOp root, ArrayRef<affine::AffineForOp> loops,
    func::FuncOp function, DenseSet<Value> &uniform, unsigned depth,
    bool allowAffine, unsigned &budget);

// Interpret only the linear subset of affine maps. Substitute SSA operands
// recursively so narrow integer wrap through index casts retains its weakest
// congruence width. Uniform symbols affect the base, never justify uniqueness.
static std::optional<LinearForm> affineAddressForm(
    AffineExpr expr, unsigned dims, ValueRange operands,
    affine::AffineForOp root, ArrayRef<affine::AffineForOp> loops,
    func::FuncOp function, DenseSet<Value> &uniform, unsigned depth,
    unsigned &budget) {
  if (depth > 64 || !budget) return std::nullopt;
  --budget;
  if (auto dim = dyn_cast<AffineDimExpr>(expr))
    return addressForm(operands[dim.getPosition()], root, loops, function,
                       uniform, depth+1, true, budget);
  if (auto symbol = dyn_cast<AffineSymbolExpr>(expr))
    return addressForm(operands[dims+symbol.getPosition()], root, loops,
                       function, uniform, depth+1, true, budget);
  if (isa<AffineConstantExpr>(expr))
    return LinearForm{SmallVector<int64_t>(loops.size(), 0), 64};
  auto binary = dyn_cast<AffineBinaryOpExpr>(expr);
  if (!binary) return std::nullopt;
  if (binary.getKind() == AffineExprKind::Add) {
    auto a = affineAddressForm(binary.getLHS(), dims, operands, root, loops,
                               function, uniform, depth+1, budget);
    auto b = affineAddressForm(binary.getRHS(), dims, operands, root, loops,
                               function, uniform, depth+1, budget);
    if (!a || !b) return std::nullopt;
    a->bits = std::min(a->bits, b->bits);
    for (unsigned i = 0; i < loops.size(); ++i)
      if (!assignChecked(a->coefficients[i],
                         __int128(a->coefficients[i])+b->coefficients[i]))
        return std::nullopt;
    return a;
  }
  if (binary.getKind() == AffineExprKind::Mul) {
    auto coefficient = dyn_cast<AffineConstantExpr>(binary.getRHS());
    auto input = binary.getLHS();
    if (!coefficient) {
      coefficient = dyn_cast<AffineConstantExpr>(binary.getLHS());
      input = binary.getRHS();
    }
    if (!coefficient) return std::nullopt; // No dynamic symbolic stride.
    auto form = affineAddressForm(input, dims, operands, root, loops, function,
                                  uniform, depth+1, budget);
    if (!form) return std::nullopt;
    for (auto &value : form->coefficients)
      if (!assignChecked(value, __int128(value)*coefficient.getValue()))
        return std::nullopt;
    return form;
  }
  // Floor/ceil division and modulo are not injective linear substitutions.
  return std::nullopt;
}
static std::optional<LinearForm> addressForm(
    Value value, affine::AffineForOp root, ArrayRef<affine::AffineForOp> loops,
    func::FuncOp function, DenseSet<Value> &uniform, unsigned depth,
    bool allowAffine, unsigned &budget) {
  if (depth > 64 || !budget ||
      width(value.getType()) < 32 || width(value.getType()) > 64)
    return std::nullopt;
  --budget;
  LinearForm result{SmallVector<int64_t>(loops.size(), 0), width(value.getType())};
  for (unsigned i = 0; i < loops.size(); ++i)
    if (value == affine::AffineForOp(loops[i]).getInductionVar()) {
      result.coefficients[i] = 1;
      return result;
    }
  if (root.isDefinedOutsideOfLoop(value)) {
    if (!groupUniform(value, function, uniform)) return std::nullopt;
    return result;
  }
  auto *op = value.getDefiningOp();
  if (!op) return std::nullopt;
  if (isa<arith::ConstantOp>(op)) return result;
  if (auto apply = dyn_cast<affine::AffineApplyOp>(op)) {
    if (!allowAffine) return std::nullopt;
    return affineAddressForm(apply.getAffineMap().getResult(0),
                             apply.getAffineMap().getNumDims(),
                             apply.getMapOperands(), root, loops,
                             function, uniform, depth+1, budget);
  }
  if (isa<arith::IndexCastOp, arith::IndexCastUIOp, arith::ExtSIOp,
          arith::ExtUIOp, arith::TruncIOp>(op)) {
    auto input = addressForm(op->getOperand(0), root, loops, function, uniform, depth+1, allowAffine, budget);
    if (!input) return std::nullopt;
    input->bits = std::min(input->bits, result.bits);
    return input;
  }
  if (isa<arith::AddIOp, arith::SubIOp>(op)) {
    auto a = addressForm(op->getOperand(0), root, loops, function, uniform, depth+1, allowAffine, budget);
    auto b = addressForm(op->getOperand(1), root, loops, function, uniform, depth+1, allowAffine, budget);
    if (!a || !b) return std::nullopt;
    result.bits = std::min({result.bits, a->bits, b->bits});
    for (unsigned i = 0; i < loops.size(); ++i)
      if (!assignChecked(result.coefficients[i], __int128(a->coefficients[i]) +
          (isa<arith::SubIOp>(op) ? -__int128(b->coefficients[i]) : __int128(b->coefficients[i]))))
        return std::nullopt;
    return result;
  }
  if (isa<arith::MulIOp>(op)) {
    for (unsigned side = 0; side < 2; ++side) {
      auto constant = getConstantIntValue(op->getOperand(side));
      if (!constant) continue;
      auto input = addressForm(op->getOperand(1-side), root, loops, function, uniform, depth+1, allowAffine, budget);
      if (!input) return std::nullopt;
      input->bits = std::min(input->bits, result.bits);
      for (int64_t &coefficient : input->coefficients)
        if (!assignChecked(coefficient, __int128(coefficient) * *constant)) return std::nullopt;
      return input;
    }
  }
  // Dynamic stride, division/modulo, select and loaded scatter indices need a
  // stronger proof; do not infer independence from a familiar kernel pattern.
  return std::nullopt;
}
static bool uniqueAddresses(const LinearForm &form,
                            ArrayRef<affine::AffineForOp> loops, unsigned pointerBits) {
  SmallVector<std::pair<__int128, int64_t>> dimensions;
  for (unsigned i = 0; i < loops.size(); ++i) {
    int64_t extent = affine::AffineForOp(loops[i]).getConstantUpperBound();
    if (extent == 1) continue;
    __int128 coefficient = form.coefficients[i];
    if (coefficient < 0) coefficient = -coefficient;
    if (!coefficient) return false;
    dimensions.emplace_back(coefficient, extent);
  }
  llvm::sort(dimensions, [](auto a, auto b) { return a.first < b.first; });
  __int128 span = 0, modulus = __int128(1) << std::min(form.bits, pointerBits);
  for (auto [stride, extent] : dimensions) {
    // Superincreasing strides prevent cancellation of different coordinates.
    if (stride <= span) return false;
    span += stride * (extent-1);
    if (span >= modulus) return false;
  }
  return !dimensions.empty();
}

// With fewer than four waves of stores we can compare every address, even
// when dimension spans interleave. A common base cancels modulo the weakest
// arithmetic width. Include byte scaling and use unsigned wrap throughout.
static bool uniqueShortAddresses(const LinearForm &form,
                                 ArrayRef<affine::AffineForOp> loops,
                                 unsigned pointerBits, uint64_t count) {
  uint64_t mask = (uint64_t(1) << std::min(form.bits, pointerBits)) - 1;
  SmallVector<uint64_t> offsets;
  offsets.reserve(count);
  for (uint64_t i = 0; i < count; ++i) {
    uint64_t offset = 0, index = i;
    for (auto [loop, coefficient] : llvm::zip(loops, form.coefficients)) {
      uint64_t extent = affine::AffineForOp(loop).getConstantUpperBound();
      offset += index % extent * uint64_t(coefficient);
      index /= extent;
    }
    offsets.push_back(offset & mask);
  }
  llvm::sort(offsets);
  return std::adjacent_find(offsets.begin(), offsets.end()) == offsets.end();
}

enum class StoreKind { Wide, Half, SmallTile, ShortCopy, StridedCopy };

// Keep at least eight loop iterations even at the largest ordered-unroll
// factor. Shorter scalar and two-column reductions both lost unroll gains
// on gfx906. Use the original work, including before launch specialization.
static bool hasLongWideningReduction(scf::ForOp producer) {
  auto lower = getConstantIntValue(producer.getLowerBound());
  auto upper = getConstantIntValue(producer.getUpperBound());
  auto step = getConstantIntValue(producer.getStep());
  if (!lower || *lower != 0 || !upper || *upper < 64 || !step ||
      (*step != 1 && *step != 2 && *step != 4 && *step != 8) ||
      *upper % *step)
    return false;

  // Check actual updates rather than trusting a schedule marker. Native
  // f32 loads have a different unroll cost; keep that schedule unchanged.
  auto widened = [&](Value operand) {
    auto ext = operand.getDefiningOp<arith::ExtFOp>();
    if (!ext || !ext.getIn().getType().isF16())
      return false;
    auto load = ext.getIn().getDefiningOp<memref::LoadOp>();
    return load && load->getBlock() == producer.getBody() &&
           load.getMemRef().getDefiningOp<memref::AllocOp>();
  };
  auto yield = cast<scf::YieldOp>(producer.getBody()->getTerminator());
  for (auto [arg, value] :
       llvm::zip(producer.getRegionIterArgs(), yield.getOperands())) {
    Value carry = value;
    for (int64_t i = 0; i < *step; ++i) {
      auto add = carry.getDefiningOp<arith::AddFOp>();
      if (!add || add->getBlock() != producer.getBody())
        return false;
      auto product = add.getRhs().getDefiningOp<arith::MulFOp>();
      if (!product || !widened(product.getLhs()) || !widened(product.getRhs()))
        return false;
      carry = add.getLhs();
    }
    if (carry != arg)
      return false;
  }
  return true;
}

// Distributing the short copy can erase the benefit of forwarding an LDS
// fill. Select the copy only when all its cells come directly from the
// same constant-seeded reduction. No fill, reload or recycled storage.
static bool hasRegisterProducer(memref::LoadOp load, affine::AffineForOp copy) {
  scf::ForOp producer;
  DenseSet<Value> stored;
  for (Operation *user : load.getMemRef().getUsers()) {
    if (user == load || isa<memref::DeallocOp>(user))
      continue;
    auto store = dyn_cast<memref::StoreOp>(user);
    if (!store || !defaultMemoryAttributes(store))
      return false;
    Value value = store.getValueToStore();
    auto loop = value.getDefiningOp<scf::ForOp>();
    if (!loop || (producer && producer != loop) ||
        store->getBlock() != loop->getBlock() || !value.hasOneUse() ||
        !stored.insert(value).second)
      return false;
    producer = loop;
  }
  if (!producer || stored.size() != producer.getNumResults() ||
      !llvm::all_of(producer.getInitArgs(), [](Value seed) {
        return seed.getDefiningOp<arith::ConstantOp>() && seed.getType().isF32();
      }))
    return false;
  if (!hasLongWideningReduction(producer))
    return false;
  // Reconstruct the complete parallel domain from loop bounds and store
  // indices. The two-column tiler partitions the last axis into halves.
  unsigned lanes = producer.getNumResults();
  if (lanes != 1 && lanes != 2)
    return false;
  auto shape = cast<MemRefType>(load.getMemRef().getType()).getShape();
  SmallVector<Value> indices(shape.size());
  Operation *phase = producer;
  for (unsigned i = shape.size(); i-- > 0;) {
    auto loop = dyn_cast<affine::AffineForOp>(phase->getParentOp());
    int64_t factor = i + 1 == shape.size() ? lanes : 1;
    if (!loop || !loop.hasConstantBounds() || loop.getConstantLowerBound() ||
        loop.getStep() != 1 || loop.getNumResults() ||
        !loop->hasAttr("sycl.parallel") || loop->hasAttr("sycl.reduction") ||
        shape[i] % factor || loop.getConstantUpperBound() != shape[i] / factor)
      return false;
    indices[i] = loop.getInductionVar();
    phase = loop;
  }
  if (phase->getBlock() != copy->getBlock() || !phase->isBeforeInBlock(copy))
    return false;
  for (unsigned i = 0; i < lanes; ++i) {
    auto result = producer.getResult(i);
    auto store = cast<memref::StoreOp>(*result.getUsers().begin());
    auto address = store.getIndices();
    if (lanes == 1)
      return llvm::equal(address, indices);
    auto apply = address.back().getDefiningOp<affine::AffineApplyOp>();
    auto *ctx = copy.getContext();
    auto expr = getAffineDimExpr(0, ctx) + i * (shape.back() / lanes);
    if (!llvm::equal(address.drop_back(), ArrayRef<Value>(indices).drop_back()) ||
        !apply || apply.getMapOperands().size() != 1 ||
        apply.getMapOperands()[0] != indices.back() ||
        apply.getAffineMap() != AffineMap::get(1, 0, expr))
      return false;
  }
  return true;
}

// Both short schedules require a direct, one-to-one masked LDS copy.
static memref::LoadOp maskedSnapshot(memref::StoreOp store,
                                     ArrayRef<affine::AffineForOp> loops) {
  auto load = store.getValueToStore().getDefiningOp<memref::LoadOp>();
  auto mask = dyn_cast<scf::IfOp>(store->getParentOp());
  auto inner = loops.back();
  if (!load || !load.getResult().hasOneUse() ||
      load->getBlock() != inner.getBody() || !mask ||
      mask->getBlock() != inner.getBody() || mask.getNumResults() ||
      store->getBlock() != mask.thenBlock() ||
      load.getIndices().size() != loops.size())
    return {};
  auto type = cast<MemRefType>(load.getMemRef().getType());
  if (type.getMemorySpace()) return {};
  for (unsigned i = 0; i < loops.size(); ++i) {
    auto loop = loops[i];
    if (loop->hasAttr("sycl.scalar_memory_volatile") ||
        type.getDimSize(i) != loop.getConstantUpperBound() ||
        load.getIndices()[i] != loop.getInductionVar())
      return {};
  }
  return load;
}

static bool planStore(affine::AffineForOp root, StoreKind kind = StoreKind::Wide,
                      affine::AffineForOp input = {}) {
  bool half = kind == StoreKind::Half;
  bool small = kind == StoreKind::SmallTile;
  bool strided = kind == StoreKind::StridedCopy;
  bool copy = kind == StoreKind::ShortCopy || strided;
  StringRef marker = copy ? "sycl.short_copy_output" :
                     small ? "sycl.small_tile_store" :
                     half ? "sycl.half_store_distribution" :
                            "sycl.terminal_store_distribution";
  // A previous scheduling marker is a request to re-prove, not a capability.
  // Later transformations may have changed the body or the address arithmetic.
  if (root->hasAttr(marker)) {
    root->removeAttr("sycl.distribute");
    root->removeAttr("sycl.distribution_depth");
    root->removeAttr(marker);
  }
  auto function = dyn_cast<func::FuncOp>(root->getParentOp());
  if (!function || root->hasAttr("sycl.distribute")) return false;
  // No later read/write can depend on which work-item performed this store.
  for (Operation *next = root->getNextNode(); next; next = next->getNextNode())
    if (!isa<memref::DeallocOp, func::ReturnOp>(next)) return false;
  SmallVector<affine::AffineForOp> loops;
  auto loop = root;
  uint64_t total = 1;
  while (loop) {
    if (loops.size() == 3 || !loop.hasConstantBounds() || loop.getNumResults() ||
        loop.getConstantLowerBound() != 0 || loop.getConstantUpperBound() <= 0 ||
        loop.getStep() != 1 || loop->hasAttr("sycl.reduction") ||
        total > uint64_t(INT64_MAX) / loop.getConstantUpperBound()) return false;
    total *= loop.getConstantUpperBound();
    loops.push_back(loop);
    auto &ops = loop.getBody()->getOperations();
    if (ops.size() != 2 || !isa<affine::AffineForOp>(ops.front())) break;
    loop = cast<affine::AffineForOp>(&ops.front());
  }
  if (copy && (total < 64 || total >= 256)) return false;
  if (small && (total < 128 || total >= 256 || loops.size() < 2))
    return false;
  if (!small && !copy && total < 256) return false;
  if (unsafePriorPhase(root, small)) return false;
  bool legal = true;
  unsigned reads = 0;
  memref::StoreOp store;
  DenseSet<Value> uniform;
  auto localBuffer = [&](Value buffer) {
    auto alloc = buffer.getDefiningOp<memref::AllocOp>();
    if ((half || small || copy) && alloc)
      for (Operation *user : buffer.getUsers())
        if (!isa<memref::LoadOp, memref::StoreOp, affine::AffineLoadOp,
                 affine::AffineStoreOp, memref::DeallocOp>(user))
          return false;
    return alloc && alloc->getBlock() == root->getBlock() &&
           alloc->isBeforeInBlock(root) && alloc.getType().hasStaticShape() &&
           alloc.getType().getLayout().isIdentity() &&
           !alloc->hasAttr("sycl.thread_private");
  };
  root.walk([&](Operation *op) {
    for (Value operand : op->getOperands())
      if (root.isDefinedOutsideOfLoop(operand) && !localBuffer(operand) &&
          !groupUniform(operand, function, uniform)) legal = false;
    if (isa<affine::AffineForOp>(op)) {
      if (!llvm::any_of(loops, [&](auto l) { return l.getOperation() == op; })) legal = false;
    } else if (isa<affine::AffineYieldOp, scf::YieldOp>(op)) {
    } else if (auto write = dyn_cast<memref::StoreOp>(op)) {
      bool bits = half || (copy && write.getValueToStore().getType().isF16());
      if (store || !defaultMemoryAttributes(op, bits)) legal = false;
      store = write;
    } else if (auto read = dyn_cast<memref::LoadOp>(op)) {
      bool bits = half || (copy && read.getType().isF16());
      if (!localBuffer(read.getMemRef()) || !defaultMemoryAttributes(op, bits))
        legal = false;
      ++reads;
    } else if (auto read = dyn_cast<affine::AffineLoadOp>(op)) {
      if (!localBuffer(read.getMemRef()) ||
          (half ? !defaultMemoryAttributes(op, true) : !op->getAttrs().empty())) legal = false;
      ++reads;
    } else if (auto view = dyn_cast<memref::ReinterpretCastOp>(op)) {
      auto arg = dyn_cast<BlockArgument>(view.getSource());
      if (!arg || arg.getOwner() != &function.front() ||
          !isa<UnrankedMemRefType>(arg.getType())) legal = false;
    } else if (auto condition = dyn_cast<scf::IfOp>(op)) {
      if (!llvm::all_of(condition.getResultTypes(), [](Type t) { return t.isIntOrIndexOrFloat(); })) legal = false;
    } else if (op->getNumRegions() || !isMemoryEffectFree(op) ||
               !(isa<affine::AffineApplyOp>(op) ||
                 op->getName().getDialectNamespace() == "arith")) legal = false;
  });
  if (!legal || !store || !reads) return false;
  auto view = store.getMemRef().getDefiningOp<memref::ReinterpretCastOp>();
  if (!view || view.getMixedOffsets().size() != 1 || view.getMixedStrides().size() != 1 ||
      store.getIndices().size() != 1 || getConstantIntValue(store.getIndices()[0]) != std::optional<int64_t>(0) ||
      getConstantIntValue(view.getMixedStrides()[0]) != std::optional<int64_t>(1)) return false;
  Type element = store.getValueToStore().getType();
  memref::LoadOp snapshot;
  if (small || copy) {
    half = copy && element.isF16();
    snapshot = maskedSnapshot(store, loops);
    if (!snapshot || reads != 1 || (!half && !element.isF32()) ||
        view.getType().getRank() != 1 || view.getType().getDimSize(0) != 1 ||
        (small && !hasRegisterProducer(snapshot, root)))
      return false;
  } else if (half) {
    // Preserve IEEE payload bits without conversion or arithmetic. The final
    // half-copy guard emits volatile uint16_t member accesses even under this
    // proven distributed schedule. No aggregate half-copy bypass is allowed.
    Value value = store.getValueToStore();
    auto *load = value.getDefiningOp();
    if (!element.isF16() || !value.hasOneUse() || reads != 1 ||
        !isa_and_nonnull<memref::LoadOp, affine::AffineLoadOp>(load) ||
        view.getType().getRank() != 1 || view.getType().getDimSize(0) != 1)
      return false;
  } else if (!(element.isF32() || element.isF64() ||
               element.isInteger(32) || element.isInteger(64))) return false;
  auto offset = dyn_cast<Value>(view.getMixedOffsets()[0]);
  if (!offset) return false;
  // General linear-affine output copies had stable gfx906 regressions for
  // wide values, including unit strides. Retain only the measured profitable
  // class here: half copies whose serial path requires volatile bit accesses.
  // The pre-existing wide arithmetic-address domain is unchanged.
  // A depth bound alone does not bound repeated traversal of a shared SSA DAG.
  // Exhausting this analysis budget conservatively retains the serial path.
  if (strided) {
    if (!mlir::triton::sycl::stridedCopyLayout(root, store)) return false;
  } else {
    unsigned budget = 1024;
    auto form = addressForm(offset, root, loops, function, uniform, 0, half, budget);
    // Account for element-to-byte scaling of the 64-bit target pointer.
    unsigned pointerBits = half ? 63 :
        (element.isF64() || element.isInteger(64) ? 61 : 62);
    if (!form) return false;
    if (copy ? !uniqueShortAddresses(*form, loops, pointerBits, total)
             : !uniqueAddresses(*form, loops, pointerBits))
      return false;
  }
  // Commit the schedules together. Failed output proofs must never change
  // the read phase. Its trailing barrier fences both address spaces.
  if (copy && (!input || !mlir::triton::sycl::planShortCopyInput(
                             input, snapshot.getMemRef())))
    return false;
  OpBuilder builder(root);
  if (!copy && !isa_and_nonnull<gpu::BarrierOp>(root->getPrevNode()))
    builder.create<gpu::BarrierOp>(root.getLoc());
  root->setAttr("sycl.distribute", builder.getUnitAttr());
  root->setAttr("sycl.distribution_depth", builder.getI64IntegerAttr(loops.size()));
  root->setAttr(marker, builder.getUnitAttr());
  if (strided) root->setAttr("sycl.strided_copy", builder.getUnitAttr());
  if (half) {
    // The optimizer's standalone output must already emit safe copies. The
    // final guard pass later re-plans these attributes after all scheduling.
    store.getValueToStore().getDefiningOp()->setAttr(
        "sycl.scalar_half_bits", builder.getUnitAttr());
    store->setAttr("sycl.scalar_half_bits", builder.getUnitAttr());
  }
  return true;
}
struct ShortCopyDistributionPass
    : PassWrapper<ShortCopyDistributionPass, OperationPass<ModuleOp>> {
  MLIR_DEFINE_EXPLICIT_INTERNAL_INLINE_TYPE_ID(ShortCopyDistributionPass)
  StringRef getArgument() const final { return "sycl-short-copy-distribution"; }
  StringRef getDescription() const final {
    return "Distribute both phases of short masked copies with a snapshot fence";
  }
  void runOnOperation() override {
    for (auto function : getOperation().getOps<func::FuncOp>())
      mlir::triton::sycl::planShortCopy(
          function, mlir::triton::sycl::CopySchedule::Static);
  }
};
struct StridedCopyDistributionPass
    : PassWrapper<StridedCopyDistributionPass, OperationPass<ModuleOp>> {
  MLIR_DEFINE_EXPLICIT_INTERNAL_INLINE_TYPE_ID(StridedCopyDistributionPass)
  StringRef getArgument() const final { return "sycl-strided-copy-distribution"; }
  StringRef getDescription() const final {
    return "Specialize masked copies on disjoint runtime strides";
  }
  void runOnOperation() override {
    for (auto function : getOperation().getOps<func::FuncOp>())
      mlir::triton::sycl::planShortCopy(
          function, mlir::triton::sycl::CopySchedule::Strided);
  }
};
struct SmallTileStorePass
    : PassWrapper<SmallTileStorePass, OperationPass<ModuleOp>> {
  MLIR_DEFINE_EXPLICIT_INTERNAL_INLINE_TYPE_ID(SmallTileStorePass)
  StringRef getArgument() const final { return "sycl-small-tile-store"; }
  StringRef getDescription() const final {
    return "Distribute short masked f32 tile stores with unique addresses";
  }
  void getDependentDialects(DialectRegistry &registry) const override {
    registry.insert<gpu::GPUDialect>();
  }
  void runOnOperation() override {
    for (auto function : getOperation().getOps<func::FuncOp>())
      for (auto loop : function.getOps<affine::AffineForOp>())
        planStore(loop, StoreKind::SmallTile);
  }
};
struct TerminalStoreDistributionPass
    : PassWrapper<TerminalStoreDistributionPass, OperationPass<ModuleOp>> {
  MLIR_DEFINE_EXPLICIT_INTERNAL_INLINE_TYPE_ID(TerminalStoreDistributionPass)
  StringRef getArgument() const final { return "sycl-terminal-store-distribution"; }
  StringRef getDescription() const final { return "Distribute terminal local-to-external stores with proven unique addresses"; }
  void getDependentDialects(DialectRegistry &registry) const override { registry.insert<gpu::GPUDialect>(); }
  void runOnOperation() override {
    SmallVector<affine::AffineForOp> candidates;
    getOperation().walk([&](affine::AffineForOp loop) {
      if (isa<func::FuncOp>(loop->getParentOp())) candidates.push_back(loop);
    });
    for (auto loop : candidates) planStore(loop);
  }
};
} // namespace
namespace mlir::triton::sycl {
void planShortCopy(func::FuncOp function, CopySchedule schedule) {
  bool tryStatic = schedule == CopySchedule::Static;
  bool tryStrided = schedule == CopySchedule::Strided;
  function->removeAttr("sycl.short_copy_min_group");
  SmallVector<affine::AffineForOp> phases;
  for (auto loop : function.getOps<affine::AffineForOp>()) {
    if (loop->hasAttr("sycl.short_copy_input") ||
        loop->hasAttr("sycl.short_copy_output")) {
      if (loop->hasAttr("sycl.short_copy_output")) {
        // Preserve the other pass's request, but re-prove its legality.
        if (loop->hasAttr("sycl.strided_copy")) tryStrided = true;
        else tryStatic = true;
      }
      loop->removeAttr("sycl.strided_copy");
      loop->removeAttr("sycl.short_copy_input");
      loop->removeAttr("sycl.short_copy_output");
      loop->removeAttr("sycl.distribute");
      loop->removeAttr("sycl.distribution_depth");
    }
    phases.push_back(loop);
  }
  if (phases.size() != 2 || !function.getBody().hasOneBlock()) return;
  // Only scalar address setup may separate the phases. Do not reschedule
  // arbitrary programs with a reduction, alias, intervening read or reuse.
  for (auto &op : function.front()) {
    if (isa<affine::AffineForOp, memref::AllocOp, memref::ReinterpretCastOp, func::ReturnOp,
            gpu::GlobalIdOp, affine::AffineApplyOp>(op)) continue;
    if (isa<memref::DeallocOp>(op) && phases.back()->isBeforeInBlock(&op))
      continue;
    if (op.getName().getDialectNamespace() != "arith" ||
        op.getNumRegions() || !isMemoryEffectFree(&op)) return;
  }
  // Small groups can lose to serial half copies on gfx906. Keep the
  // original kernel below half a wave; specialize only direct entries.
  auto module = function->getParentOfType<ModuleOp>();
  if (!module || !SymbolTable::symbolKnownUseEmpty(function, module)) return;
  if ((tryStatic && planStore(phases.back(), StoreKind::ShortCopy, phases.front())) ||
      (tryStrided && planStore(phases.back(), StoreKind::StridedCopy, phases.front())))
    function->setAttr("sycl.short_copy_min_group",
                      Builder(function.getContext()).getI64IntegerAttr(32));
}
std::unique_ptr<OperationPass<ModuleOp>> createStridedCopyDistributionPass() {
  return std::make_unique<StridedCopyDistributionPass>();
}
std::unique_ptr<OperationPass<ModuleOp>> createShortCopyDistributionPass() {
  return std::make_unique<ShortCopyDistributionPass>();
}
bool planTerminalStoreDistribution(affine::AffineForOp loop) {
  return planStore(loop);
}
bool planHalfStoreDistribution(affine::AffineForOp loop) {
  return planStore(loop, StoreKind::Half);
}
bool planSmallTileStore(affine::AffineForOp loop) {
  return planStore(loop, StoreKind::SmallTile);
}
std::unique_ptr<OperationPass<ModuleOp>> createSmallTileStorePass() {
  return std::make_unique<SmallTileStorePass>();
}
std::unique_ptr<OperationPass<ModuleOp>> createTerminalStoreDistributionPass() {
  return std::make_unique<TerminalStoreDistributionPass>();
}
} // namespace mlir::triton::sycl
