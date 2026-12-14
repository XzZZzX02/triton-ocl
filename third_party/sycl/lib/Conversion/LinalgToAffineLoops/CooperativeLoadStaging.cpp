#include "sycl/include/Conversion/LinalgToAffineLoops/Passes.h"
#include "mlir/Dialect/Affine/IR/AffineOps.h"
#include "mlir/Dialect/Arith/IR/Arith.h"
#include "mlir/Dialect/Func/IR/FuncOps.h"
#include "mlir/Dialect/GPU/IR/GPUDialect.h"
#include "mlir/Dialect/MemRef/IR/MemRef.h"
#include "mlir/Dialect/SCF/IR/SCF.h"
#include "mlir/IR/BuiltinOps.h"
#include "mlir/Interfaces/SideEffectInterfaces.h"
#include "llvm/ADT/DenseMap.h"
#include "llvm/ADT/DenseSet.h"
#include "llvm/ADT/STLExtras.h"

using namespace mlir;
namespace {
static bool hasDefaultMemoryAttributes(Operation *op) {
  for (NamedAttribute attr : op->getAttrs()) {
    auto value = dyn_cast<BoolAttr>(attr.getValue());
    if (attr.getName().strref() != "nontemporal" || !value || value.getValue())
      return false;
  }
  return true;
}

// The emitter's phase barrier fences local storage. A prior external store
// might alias the source argument and be visible only to its original owner.
// Do not move subsequent reads to other lanes without proving a global fence.
static bool hasPriorExternalWrite(affine::AffineForOp root) {
  bool unsafe = false;
  for (Operation &phase : *root->getBlock()) {
    if (&phase == root.getOperation()) break;
    phase.walk([&](Operation *op) {
      Value target;
      if (auto write = dyn_cast<memref::StoreOp>(op)) target = write.getMemRef();
      if (auto write = dyn_cast<affine::AffineStoreOp>(op)) target = write.getMemRef();
      if (target) {
        if (!target.getDefiningOp<memref::AllocOp>()) unsafe = true;
      } else if (op->getNumRegions()) {
        if (!isa<affine::AffineForOp, scf::ForOp, scf::IfOp>(op)) unsafe = true;
      } else if (!isa<memref::AllocOp, memref::LoadOp, affine::AffineLoadOp,
                      memref::ReinterpretCastOp, memref::DeallocOp,
                      affine::AffineYieldOp, scf::YieldOp>(op) &&
                 !isMemoryEffectFree(op)) {
        unsafe = true;
      }
    });
  }
  return unsafe;
}

static bool isGroupUniform(Value value, func::FuncOp function,
                           DenseSet<Value> &uniform) {
  if (uniform.contains(value)) return true;
  if (auto argument = dyn_cast<BlockArgument>(value))
    return argument.getOwner() == &function.front();
  auto *op = value.getDefiningOp();
  if (!op) return false;
  // In this backend gpu.global_id represents Triton's program/work-group ID.
  if (isa<gpu::GlobalIdOp, arith::ConstantOp>(op)) {
    uniform.insert(value);
    return true;
  }
  if (op->getNumRegions() || !isMemoryEffectFree(op) ||
      !(isa<affine::AffineApplyOp>(op) ||
        op->getName().getDialectNamespace() == "arith"))
    return false;
  if (!llvm::all_of(op->getOperands(), [&](Value operand) {
        return isGroupUniform(operand, function, uniform);
      })) return false;
  uniform.insert(value);
  return true;
}

// A full wave of four-output register tiles is also the minimum workload
// for general cooperative staging. Saturate before multiplying large extents.
constexpr int64_t waveSize = 64;
constexpr int64_t fullTile = 4 * waveSize;

// LocalMemoryReuse can share equal-typed allocations in disjoint phases.
// Even a single dot can have a later residual read in a recycled slot.
// Staging can erase the reuse speedup. Keep the original schedule whenever
// two intervals are disjoint, independently of the reuse option. For each
// type the latest first use must not follow the earliest last use.
static bool mayReuseLocalMemory(func::FuncOp function) {
  struct Interval {
    Operation *first = nullptr;
    Operation *last = nullptr;
  };
  DenseMap<Type, Interval> overlap;
  for (auto alloc : function.getOps<memref::AllocOp>()) {
    if (!alloc.getType().hasStaticShape())
      continue;
    Interval live;
    for (Operation *user : alloc.getResult().getUsers()) {
      if (isa<memref::DeallocOp>(user))
        continue;
      auto *phase = alloc->getBlock()->findAncestorOpInBlock(*user);
      if (!phase)
        return true;
      if (!live.first || phase->isBeforeInBlock(live.first))
        live.first = phase;
      if (!live.last || live.last->isBeforeInBlock(phase))
        live.last = phase;
    }
    if (!live.first)
      continue;
    auto &common = overlap[alloc.getType()];
    if (!common.first || common.first->isBeforeInBlock(live.first))
      common.first = live.first;
    if (!common.last || live.last->isBeforeInBlock(common.last))
      common.last = live.last;
    if (common.last->isBeforeInBlock(common.first))
      return true;
  }
  return false;
}

static int64_t tileSize(Value buffer) {
  auto alloc = buffer.getDefiningOp<memref::AllocOp>();
  if (!alloc || !alloc.getType().getLayout().isIdentity() ||
      alloc.getType().getMemorySpace() || alloc->hasAttr("sycl.thread_private"))
    return 0;
  int64_t size = 1;
  for (int64_t dim : alloc.getType().getShape()) {
    if (dim <= 0)
      return 0;
    size = std::min(fullTile, size * std::min(dim, fullTile));
  }
  return size;
}

static memref::LoadOp inputLoad(Value value) {
  if (auto ext = value.getDefiningOp<arith::ExtFOp>())
    value = ext.getIn();
  return value.getDefiningOp<memref::LoadOp>();
}

// Check the actual lane addresses produced by scalar replacement and the
// column tiler. Each lane owns a disjoint slice of the last dimension.
static bool matchesColumn(Value index, affine::AffineForOp columns,
                          unsigned lane, unsigned lanes) {
  if (lanes == 1)
    return index == columns.getInductionVar();
  auto apply = index.getDefiningOp<affine::AffineApplyOp>();
  if (!apply || apply.getMapOperands().size() != 1 ||
      apply.getMapOperands()[0] != columns.getInductionVar())
    return false;
  auto *ctx = columns.getContext();
  auto expr = getAffineDimExpr(0, ctx) + lane * columns.getConstantUpperBound();
  return apply.getAffineMap() == AffineMap::get(1, 0, expr);
}

// Return the smaller operand of a single, complete A[...,m,k] * B[...,k,n]
// reduction. With a separate LDS fill and reload, removing the serial copy
// can reverse the benefit of forwarding. Require constant SSA seeds and a
// write-only output phase, independently of how that schedule was formed.
static Value smallOperand(scf::ForOp dot) {
  auto lower = dot.getLowerBound().getDefiningOp<arith::ConstantIndexOp>();
  auto upper = dot.getUpperBound().getDefiningOp<arith::ConstantIndexOp>();
  auto step = dot.getStep().getDefiningOp<arith::ConstantIndexOp>();
  unsigned lanes = dot.getNumResults();
  if (!lower || lower.value() || !upper || upper.value() <= 0 || !step ||
      step.value() != 1 || (lanes != 1 && lanes != 4))
    return {};
  SmallVector<affine::AffineForOp> loops;
  for (auto loop = dyn_cast<affine::AffineForOp>(dot->getParentOp()); loop;
       loop = dyn_cast<affine::AffineForOp>(loop->getParentOp())) {
    if (!loop.hasConstantBounds() || loop.getConstantLowerBound() ||
        loop.getStep() != 1 || loop.getConstantUpperBound() <= 0 ||
        loop.getNumResults() || !loop->hasAttr("sycl.parallel") ||
        loop->hasAttr("sycl.reduction") ||
        (!loops.empty() && loop.getBody()->getOperations().size() != 2))
      return {};
    loops.push_back(loop);
  }
  unsigned rank = loops.size();
  if (rank != 2 && rank != 3)
    return {};
  auto root = loops.back();
  auto depth = root->getAttrOfType<IntegerAttr>("sycl.distribution_depth");
  if (!isa<func::FuncOp>(root->getParentOp()) ||
      !root->hasAttr("sycl.distribute") || !depth || depth.getInt() != rank)
    return {};
  auto columns = loops.front();
  if (columns.getConstantUpperBound() > INT64_MAX / lanes)
    return {};
  SmallVector<int64_t> shape;
  SmallVector<Value> indices;
  for (auto loop : llvm::reverse(loops)) {
    shape.push_back(loop.getConstantUpperBound());
    indices.push_back(loop.getInductionVar());
  }
  shape.back() *= lanes;
  Value a, b, c;
  DenseSet<Operation *> accesses;
  auto yield = cast<scf::YieldOp>(dot.getBody()->getTerminator());
  for (unsigned lane = 0; lane < lanes; ++lane) {
    auto result = dot.getResult(lane);
    if (!dot.getInitArgs()[lane].getDefiningOp<arith::ConstantOp>() ||
        !result.getType().isF32() || !result.hasOneUse())
      return {};
    auto out = dyn_cast<memref::StoreOp>(*result.getUsers().begin());
    auto add = yield.getOperand(lane).getDefiningOp<arith::AddFOp>();
    if (!out || out->getBlock() != columns.getBody() ||
        out.getIndices().size() != rank || !add ||
        add.getLhs() != dot.getRegionIterArgs()[lane])
      return {};
    auto mul = add.getRhs().getDefiningOp<arith::MulFOp>();
    if (!mul)
      return {};
    auto lhs = inputLoad(mul.getLhs());
    auto rhs = inputLoad(mul.getRhs());
    if (!lhs || !rhs || lhs->getBlock() != dot.getBody() ||
        rhs->getBlock() != dot.getBody() || lhs.getType() != rhs.getType())
      return {};
    accesses.insert(lhs);
    accesses.insert(rhs);
    accesses.insert(out);
    if (lane == 0) {
      a = lhs.getMemRef();
      b = rhs.getMemRef();
      c = out.getMemRef();
      if (a == b || a == c || b == c || tileSize(c) != fullTile ||
          !llvm::equal(cast<MemRefType>(out.getMemRef().getType()).getShape(),
                       shape))
        return {};
      auto aShape = shape, bShape = shape;
      aShape.back() = bShape[rank - 2] = upper.value();
      if (!llvm::equal(cast<MemRefType>(lhs.getMemRef().getType()).getShape(),
                       aShape) ||
          !llvm::equal(cast<MemRefType>(rhs.getMemRef().getType()).getShape(),
                       bShape))
        return {};
    }
    indices.back() = out.getIndices().back();
    auto aIndex = indices, bIndex = indices;
    aIndex.back() = bIndex[rank - 2] = dot.getInductionVar();
    if (!matchesColumn(indices.back(), columns, lane, lanes) ||
        lhs.getMemRef() != a || rhs.getMemRef() != b || out.getMemRef() != c ||
        !llvm::equal(out.getIndices(), indices) ||
        !llvm::equal(lhs.getIndices(), aIndex) ||
        !llvm::equal(rhs.getIndices(), bIndex))
      return {};
  }
  for (auto *op : {dot.getOperation(), columns.getOperation()}) {
    for (Operation &child : op->getRegion(0).front().without_terminator())
      if (&child != dot.getOperation() && !accesses.contains(&child) &&
          (child.getNumRegions() || !isMemoryEffectFree(&child)))
        return {};
  }
  for (Operation *user : c.getUsers()) {
    if (root->isAncestor(user)) {
      if (!accesses.contains(user))
        return {};
    } else {
      auto *phase = root->getBlock()->findAncestorOpInBlock(*user);
      if (!phase || !root->isBeforeInBlock(phase))
        return {};
    }
  }
  int64_t left = tileSize(a), right = tileSize(b);
  if (std::min(left, right) < waveSize || left == right ||
      std::max(left, right) < fullTile)
    return {};
  return left < right ? a : b;
}

// Follow at most one complete, local permutation between the masked input
// and the product. Reject extra readers, writers and escaping buffers.
static bool feedsOperand(affine::AffineForOp stage, memref::StoreOp write,
                         Value operand, scf::ForOp dot) {
  Value buffer = write.getMemRef();
  Operation *writer = write;
  if (buffer != operand) {
    affine::AffineLoadOp load;
    for (auto *user : buffer.getUsers()) {
      if (user == writer || isa<memref::DeallocOp>(user))
        continue;
      if (load || !isa<affine::AffineLoadOp>(user))
        return false;
      load = cast<affine::AffineLoadOp>(user);
    }
    if (!load || !load.getResult().hasOneUse() ||
        !load.getAffineMap().isIdentity() ||
        tileSize(buffer) != tileSize(operand))
      return false;
    auto copy =
        dyn_cast<affine::AffineStoreOp>(*load.getResult().getUsers().begin());
    if (!copy || copy->getBlock() != load->getBlock() ||
        copy.getMemRef() != operand || !copy.getAffineMap().isIdentity() ||
        copy.getMapOperands().size() != load.getMapOperands().size())
      return false;
    auto src = cast<MemRefType>(load.getMemRef().getType()).getShape();
    auto dst = cast<MemRefType>(copy.getMemRef().getType()).getShape();
    Operation *phase = copy;
    for (unsigned i = dst.size(); i-- > 0;) {
      auto loop = dyn_cast<affine::AffineForOp>(phase->getParentOp());
      if (!loop || !loop.hasConstantBounds() || loop.getStep() != 1 ||
          loop.getConstantLowerBound() ||
          loop.getConstantUpperBound() != dst[i] ||
          loop.getInductionVar() != copy.getMapOperands()[i] ||
          !loop->hasAttr("sycl.parallel"))
        return false;
      auto it = llvm::find(load.getMapOperands(), loop.getInductionVar());
      if (it == load.getMapOperands().end() ||
          src[it - load.getMapOperands().begin()] != dst[i])
        return false;
      phase = loop;
    }
    if (phase->getBlock() != stage->getBlock() ||
        !stage->isBeforeInBlock(phase))
      return false;
    stage = cast<affine::AffineForOp>(phase);
    writer = copy;
  }
  auto *compute = stage->getBlock()->findAncestorOpInBlock(*dot);
  if (!compute || !stage->isBeforeInBlock(compute))
    return false;
  for (auto *user : operand.getUsers())
    if (user != writer && !isa<memref::DeallocOp>(user) &&
        !(isa<memref::LoadOp>(user) && user->getBlock() == dot.getBody()))
      return false;
  return true;
}

constexpr StringRef smallTileMarker = "sycl.small_tile_staging";

// Fresh local output, unique element writes, external reads only: no other
// iteration can change the value loaded or the destination of this iteration.
// The original predicate and all address arithmetic stay in place. Only the
// local store dialect and proven parallel iterator annotations change; the
// emitter owns thread assignment and barriers.
static bool planStage(affine::AffineForOp root, Value operand = {}, scf::ForOp dot = {}) {
  auto function = dyn_cast<func::FuncOp>(root->getParentOp());
  if (!function || root->hasAttr("sycl.distribute") ||
      root->hasAttr("sycl.scalar_memory_volatile") ||
      root->hasAttr("sycl.cooperative_load_staging") ||
      root->hasAttr(smallTileMarker) || hasPriorExternalWrite(root))
    return false;
  SmallVector<affine::AffineForOp> loops;
  auto loop = root;
  while (loop) {
    if (loops.size() == 3 || !loop.hasConstantBounds() || loop.getNumResults() ||
        loop.getConstantLowerBound() != 0 || loop.getConstantUpperBound() <= 0 ||
        loop.getStep() != 1 || loop->hasAttr("sycl.reduction"))
      return false;
    loops.push_back(loop);
    auto &operations = loop.getBody()->getOperations();
    if (operations.size() != 2 || !isa<affine::AffineForOp>(operations.front()))
      break;
    loop = cast<affine::AffineForOp>(&operations.front());
  }
  memref::StoreOp store;
  for (Operation &op : loops.back().getBody()->without_terminator()) {
    if (auto write = dyn_cast<memref::StoreOp>(&op)) {
      if (store) return false;
      store = write;
    }
  }
  if (!store || !hasDefaultMemoryAttributes(store)) return false;
  auto alloc = store.getMemRef().getDefiningOp<memref::AllocOp>();
  if (!alloc || alloc->getBlock() != root->getBlock() ||
      !alloc->isBeforeInBlock(root) || !alloc.getType().hasStaticShape() ||
      !alloc.getType().getLayout().isIdentity() ||
      alloc.getType().getRank() != static_cast<int64_t>(loops.size()) ||
      store.getIndices().size() != loops.size())
    return false;
  int64_t count = 1;
  for (unsigned dim = 0; dim < loops.size(); ++dim) {
    int64_t extent = loops[dim].getConstantUpperBound();
    if (extent != alloc.getType().getDimSize(dim) ||
        store.getIndices()[dim] != loops[dim].getInductionVar())
      return false;
    count = std::min(fullTile, count * std::min(fullTile, extent));
  }
  // One gfx906 wave can amortize distribution for a masked operand or
  // an entire copy whose terminal store was independently proved safe.
  bool shortCopy = operand && !dot;
  if (shortCopy && llvm::any_of(loops, [](affine::AffineForOp l) {
        return l->hasAttr("sycl.scalar_memory_volatile");
      }))
    return false;
  if (operand) {
    auto type = alloc.getType().getElementType();
    auto mask = store.getValueToStore().getDefiningOp<scf::IfOp>();
    if (count < waveSize || count >= fullTile || (dot && loops.size() < 2) ||
        (!type.isF16() && !type.isF32()) || !mask ||
        mask->getBlock() != store->getBlock() || mask.getNumResults() != 1 ||
        (shortCopy ? store.getMemRef() != operand
                   : !feedsOperand(root, store, operand, dot)))
      return false;
    auto load = mask.thenYield().getOperand(0).getDefiningOp<memref::LoadOp>();
    if (!load || load->getBlock() != mask.thenBlock() ||
        !mask.elseYield().getOperand(0).getDefiningOp<arith::ConstantOp>())
      return false;
  } else if (count < fullTile) {
    return false;
  }
  for (Operation *user : alloc.getResult().getUsers())
    if (!isa<memref::LoadOp, memref::StoreOp, affine::AffineLoadOp,
             affine::AffineStoreOp, memref::DeallocOp>(user))
      return false;

  bool legal = true;
  unsigned reads = 0;
  DenseSet<Value> uniform;
  root.walk([&](Operation *op) {
    for (Value value : op->getOperands()) {
      if (!root.isDefinedOutsideOfLoop(value) || value == alloc.getResult())
        continue;
      // A broadcast may have a hoisted external view. Prove all captured
      // indices uniform; the load proof below still checks the source.
      auto view = value.getDefiningOp<memref::ReinterpretCastOp>();
      if (shortCopy && view && isa<memref::LoadOp>(op) &&
          llvm::all_of(view->getOperands(), [&](Value arg) {
            return isGroupUniform(arg, function, uniform);
          }))
        continue;
      if (!isGroupUniform(value, function, uniform)) legal = false;
    }
    if (isa<affine::AffineForOp>(op)) {
      if (!llvm::any_of(loops, [&](auto l) { return l.getOperation() == op; })) legal = false;
    } else if (isa<affine::AffineYieldOp, scf::YieldOp>(op)) {
      // Only the accepted loop/if terminators can occur in this tree.
    } else if (auto write = dyn_cast<memref::StoreOp>(op)) {
      if (write != store) legal = false;
    } else if (auto read = dyn_cast<memref::LoadOp>(op)) {
      auto view = read.getMemRef().getDefiningOp<memref::ReinterpretCastOp>();
      auto argument = view ? dyn_cast<BlockArgument>(view.getSource()) : BlockArgument();
      if (!view || !argument || argument.getOwner() != &function.front() ||
          !isa<UnrankedMemRefType>(argument.getType()) || !hasDefaultMemoryAttributes(op))
        legal = false;
      ++reads;
    } else if (auto view = dyn_cast<memref::ReinterpretCastOp>(op)) {
      auto arg = dyn_cast<BlockArgument>(view.getSource());
      if (!arg || arg.getOwner() != &function.front() ||
          !isa<UnrankedMemRefType>(arg.getType())) legal = false;
    } else if (auto condition = dyn_cast<scf::IfOp>(op)) {
      if (condition.getNumResults() == 0 ||
          !llvm::all_of(condition.getResultTypes(), [](Type t) { return t.isIntOrIndexOrFloat(); }))
        legal = false;
    } else if (op->getNumRegions() || !isMemoryEffectFree(op) ||
               !(isa<affine::AffineApplyOp>(op) ||
                 op->getName().getDialectNamespace() == "arith")) {
      legal = false;
    }
  });
  if (!legal || !reads || (operand && reads != 1))
    return false;
  OpBuilder builder(store);
  if (shortCopy) {
    // Leave the original memref store in place. Only the paired planner
    // may assign ownership here, even if WorkDistribution runs again.
    root->setAttr("sycl.short_copy_input", builder.getUnitAttr());
    root->setAttr("sycl.distribute", builder.getUnitAttr());
    root->setAttr("sycl.distribution_depth",
                  builder.getI64IntegerAttr(loops.size()));
    return true;
  }
  builder.create<affine::AffineStoreOp>(store.getLoc(), store.getValueToStore(),
                                        store.getMemRef(), store.getIndices());
  store.erase();
  for (auto parallel : loops)
    parallel->setAttr("sycl.parallel", builder.getUnitAttr());
  if (operand) {
    // This runs after promotion. Replanning the entire function would lose
    // the existing distribution of the now memref-based accumulator stores.
    // The perfect nest above covers every destination index exactly once.
    root->setAttr(smallTileMarker, builder.getUnitAttr());
    root->setAttr("sycl.distribute", builder.getUnitAttr());
    root->setAttr("sycl.distribution_depth",
                  builder.getI64IntegerAttr(loops.size()));
  } else {
    root->setAttr("sycl.cooperative_load_staging", builder.getUnitAttr());
  }
  return true;
}

struct CooperativeLoadStagingPass
    : PassWrapper<CooperativeLoadStagingPass, OperationPass<ModuleOp>> {
  MLIR_DEFINE_EXPLICIT_INTERNAL_INLINE_TYPE_ID(CooperativeLoadStagingPass)
  StringRef getArgument() const final { return "sycl-cooperative-load-staging"; }
  StringRef getDescription() const final {
    return "Prove independent scalarized external-to-local load stages for distribution";
  }
  void getDependentDialects(DialectRegistry &registry) const override {
    registry.insert<affine::AffineDialect>();
  }
  void runOnOperation() override {
    SmallVector<affine::AffineForOp> candidates;
    getOperation().walk([&](affine::AffineForOp loop) {
      if (isa<func::FuncOp>(loop->getParentOp())) candidates.push_back(loop);
    });
    for (auto root : candidates) planStage(root);
  }
};

struct SmallTileStagingPass
    : PassWrapper<SmallTileStagingPass, OperationPass<ModuleOp>> {
  MLIR_DEFINE_EXPLICIT_INTERNAL_INLINE_TYPE_ID(SmallTileStagingPass)
  StringRef getArgument() const final { return "sycl-small-tile-staging"; }
  StringRef getDescription() const final {
    return "Distribute masked loads of small shared matrix operands";
  }
  void getDependentDialects(DialectRegistry &registry) const override {
    registry.insert<affine::AffineDialect>();
  }
  void runOnOperation() override {
    for (auto function : getOperation().getOps<func::FuncOp>()) {
      // Staging only a prefix of a multi-dot kernel changes the timing of
      // local allocation reuse across reductions.
      scf::ForOp dot;
      unsigned reductions = 0;
      function.walk([&](affine::AffineForOp loop) {
        reductions += loop->hasAttr("sycl.reduction");
      });
      function.walk([&](scf::ForOp loop) {
        dot = loop;
        ++reductions;
      });
      if (reductions != 1 || !dot || !function.getBody().hasOneBlock() ||
          mayReuseLocalMemory(function))
        continue;
      if (Value operand = smallOperand(dot))
        for (auto root : function.getOps<affine::AffineForOp>())
          if (planStage(root, operand, dot))
            break;
    }
  }
};
} // namespace
namespace mlir::triton::sycl {
bool planShortCopyInput(affine::AffineForOp loop, Value buffer) {
  return planStage(loop, buffer);
}
std::unique_ptr<OperationPass<ModuleOp>> createCooperativeLoadStagingPass() {
  return std::make_unique<CooperativeLoadStagingPass>();
}
std::unique_ptr<OperationPass<ModuleOp>> createSmallTileStagingPass() {
  return std::make_unique<SmallTileStagingPass>();
}
} // namespace mlir::triton::sycl
