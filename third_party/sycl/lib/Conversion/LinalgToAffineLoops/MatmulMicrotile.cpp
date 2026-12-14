#include "mlir/Dialect/Affine/IR/AffineOps.h"
#include "mlir/Dialect/Arith/IR/Arith.h"
#include "mlir/Dialect/Func/IR/FuncOps.h"
#include "mlir/Dialect/MemRef/IR/MemRef.h"
#include "mlir/Dialect/SCF/IR/SCF.h"
#include "mlir/IR/BuiltinOps.h"
#include "mlir/IR/IRMapping.h"
#include "sycl/include/Conversion/LinalgToAffineLoops/Passes.h"
#include "llvm/ADT/STLExtras.h"
#include "llvm/ADT/SmallPtrSet.h"
#include <array>
#include <limits>
#include <optional>

using namespace mlir;
namespace {

struct Lane {
  memref::StoreOp store;
  memref::LoadOp a, b;
  arith::ExtFOp af, bf;
  arith::MulFOp mul;
  arith::AddFOp add;
};

static bool normalized(affine::AffineForOp loop) {
  return loop && loop.hasConstantBounds() && !loop.getNumResults() &&
         loop.getConstantLowerBound() == 0 && loop.getStep() == 1 &&
         loop.getConstantUpperBound() > 0 && loop->hasAttr("sycl.parallel") &&
         !loop->hasAttr("sycl.reduction");
}

static bool indexMatches(Value value, Value base, int64_t offset) {
  if (!offset && value == base)
    return true;
  auto apply = value.getDefiningOp<affine::AffineApplyOp>();
  return apply && apply.getMapOperands().size() == 1 &&
         apply.getMapOperands()[0] == base &&
         apply.getAffineMap() ==
             AffineMap::get(1, 0,
                            getAffineDimExpr(0, base.getContext()) + offset);
}

static std::optional<int64_t> constantIndex(Value value) {
  if (auto cst = value.getDefiningOp<arith::ConstantIndexOp>())
    return cst.value();
  return std::nullopt;
}

static bool ownedBuffer(Value value, affine::AffineForOp root, Value batch,
                        int64_t batches, int64_t major, int64_t minor) {
  auto alloc = value.getDefiningOp<memref::AllocOp>();
  if (!alloc || !root.isDefinedOutsideOfLoop(value))
    return false;
  auto type = alloc.getType();
  auto shape = type.getShape();
  return type.hasStaticShape() && type.getLayout().isIdentity() &&
         !type.getMemorySpace() && shape.size() == (batch ? 3 : 2) &&
         shape[shape.size() - 2] == major && shape.back() == minor &&
         (!batch || shape.front() == batches);
}

static bool addressMatches(ValueRange address, Value batch, Value first,
                           Value second) {
  return address.size() == (batch ? 3 : 2) &&
         (!batch || address.front() == batch) &&
         address[address.size() - 2] == first && address.back() == second;
}

// Builders can materialize the false default that the assembly printer elides.
// Keep non-default and unknown access attributes out of this transformation.
static bool plainAccess(Operation *operation) {
  return llvm::all_of(operation->getAttrs(), [](NamedAttribute attr) {
    auto hint = dyn_cast<BoolAttr>(attr.getValue());
    return attr.getName().getValue() == "nontemporal" && hint &&
           !hint.getValue();
  });
}

// Recognize the entire four-column microtile, not just a tile marker. Its
// reads are from owned identity-layout scratch and its four writes cover
// disjoint output cells. The two-dimensional tile preserves that coverage.
static bool retile(affine::AffineForOp columns) {
  auto rows = dyn_cast<affine::AffineForOp>(columns->getParentOp());
  if (!normalized(columns) || !normalized(rows) ||
      columns->hasAttr("sycl.distribute") ||
      columns->hasAttr("sycl.two_column_candidate") ||
      columns->hasAttr("sycl.register_tile_rows") ||
      rows.getBody()->getOperations().size() != 2)
    return false;

  auto root = rows;
  Value batch;
  if (!rows->hasAttr("sycl.distribute")) {
    root = dyn_cast<affine::AffineForOp>(rows->getParentOp());
    if (!normalized(root) || root.getBody()->getOperations().size() != 2)
      return false;
    batch = root.getInductionVar();
  }
  auto depth = root->getAttrOfType<IntegerAttr>("sycl.distribution_depth");
  if (!isa<func::FuncOp>(root->getParentOp()) ||
      !root->hasAttr("sycl.distribute") || !depth ||
      depth.getInt() != (batch ? 3 : 2))
    return false;

  const int64_t m = rows.getConstantUpperBound();
  const int64_t nc = columns.getConstantUpperBound();
  const int64_t max = std::numeric_limits<int64_t>::max();
  const int64_t batches = batch ? root.getConstantUpperBound() : 1;
  if (m < 8 || m % 2 || nc < 4 || nc > max / 4 || batches > max / m ||
      batches * m > max / nc || batches * m * nc < 64)
    return false;
  const int64_t n = 4 * nc;

  scf::ForOp reduction;
  SmallVector<memref::StoreOp, 4> stores;
  SmallVector<memref::LoadOp, 4> initialLoads;
  for (Operation &op : columns.getBody()->without_terminator()) {
    if (auto loop = dyn_cast<scf::ForOp>(&op)) {
      if (reduction)
        return false;
      reduction = loop;
    } else if (auto store = dyn_cast<memref::StoreOp>(&op)) {
      stores.push_back(store);
    } else if (auto load = dyn_cast<memref::LoadOp>(&op)) {
      initialLoads.push_back(load);
    } else if (!isa<affine::AffineApplyOp, arith::ConstantIndexOp>(op)) {
      return false;
    }
  }
  if (!reduction || reduction.getNumResults() != 4 || stores.size() != 4 ||
      !reduction->hasAttr("sycl.thread_private") ||
      !reduction->hasAttr("sycl.register_accumulator") ||
      reduction->hasAttr("sycl.ordered_reduction_unroll") ||
      constantIndex(reduction.getLowerBound()) != 0 ||
      constantIndex(reduction.getStep()) != 1)
    return false;
  auto extent = constantIndex(reduction.getUpperBound());
  if (!extent || *extent < 16)
    return false;

  auto yield = cast<scf::YieldOp>(reduction.getBody()->getTerminator());
  auto row = rows.getInductionVar();
  auto column = columns.getInductionVar();
  auto k = reduction.getInductionVar();
  std::array<Lane, 4> lanes;
  llvm::SmallPtrSet<Operation *, 24> body;
  llvm::SmallPtrSet<Operation *, 4> usedInitialLoads;
  auto constant =
      reduction.getInitArgs().front().getDefiningOp<arith::ConstantOp>();
  if (constant && !columns.isDefinedOutsideOfLoop(constant.getResult()))
    return false;
  for (unsigned i = 0; i < lanes.size(); ++i) {
    auto &lane = lanes[i];
    auto result = reduction.getResult(i);
    if (!result.hasOneUse() || !result.getType().isF32())
      return false;
    lane.store = dyn_cast<memref::StoreOp>(*result.getUsers().begin());
    if (!lane.store || !llvm::is_contained(stores, lane.store) ||
        !plainAccess(lane.store))
      return false;
    auto address = lane.store.getIndices();
    if (address.empty() ||
        !addressMatches(address, batch, row, address.back()) ||
        !indexMatches(address.back(), column, i * nc))
      return false;
    Value initial = reduction.getInitArgs()[i];
    if (constant) {
      if (initial != constant.getResult())
        return false;
    } else {
      auto load = initial.getDefiningOp<memref::LoadOp>();
      if (!load || !llvm::is_contained(initialLoads, load) ||
          !plainAccess(load) || load.getMemRef() != lane.store.getMemRef() ||
          load.getIndices() != address)
        return false;
      usedInitialLoads.insert(load);
    }

    lane.add = yield.getOperand(i).getDefiningOp<arith::AddFOp>();
    if (!lane.add || lane.add.getLhs() != reduction.getRegionIterArgs()[i])
      return false;
    lane.mul = lane.add.getRhs().getDefiningOp<arith::MulFOp>();
    if (!lane.mul)
      return false;
    lane.af = lane.mul.getLhs().getDefiningOp<arith::ExtFOp>();
    lane.bf = lane.mul.getRhs().getDefiningOp<arith::ExtFOp>();
    if (!lane.af || !lane.bf)
      return false;
    lane.a = lane.af.getIn().getDefiningOp<memref::LoadOp>();
    lane.b = lane.bf.getIn().getDefiningOp<memref::LoadOp>();
    if (!lane.a || !lane.b || !lane.a.getType().isF16() ||
        !lane.b.getType().isF16() || !plainAccess(lane.a) ||
        !plainAccess(lane.b) ||
        !addressMatches(lane.a.getIndices(), batch, row, k) ||
        !addressMatches(lane.b.getIndices(), batch, k, address.back()))
      return false;
    for (Operation *op : {lane.add.getOperation(), lane.mul.getOperation(),
                          lane.af.getOperation(), lane.bf.getOperation(),
                          lane.a.getOperation(), lane.b.getOperation()}) {
      if (op->getBlock() != reduction.getBody())
        return false;
      body.insert(op);
    }
    auto &first = lanes.front();
    if (i && (lane.store.getMemRef() != first.store.getMemRef() ||
              lane.a.getMemRef() != first.a.getMemRef() ||
              lane.b.getMemRef() != first.b.getMemRef() ||
              lane.add->getAttrs() != first.add->getAttrs() ||
              lane.mul->getAttrs() != first.mul->getAttrs() ||
              lane.af->getAttrs() != first.af->getAttrs() ||
              lane.bf->getAttrs() != first.bf->getAttrs()))
      return false;
  }
  if (body.size() != reduction.getBody()->getOperations().size() - 1 ||
      usedInitialLoads.size() != initialLoads.size())
    return false;
  auto &first = lanes.front();
  auto a = first.a.getMemRef(), b = first.b.getMemRef();
  auto c = first.store.getMemRef();
  if (a == b || a == c || b == c ||
      !ownedBuffer(a, root, batch, batches, m, *extent) ||
      !ownedBuffer(b, root, batch, batches, *extent, n) ||
      !ownedBuffer(c, root, batch, batches, m, n))
    return false;

  // Four independent accumulators and the same number of distributed points.
  // Each K step now loads and widens two elements from each operand, instead
  // of one from A and four from B. The contiguous dimension still varies
  // fastest.
  OpBuilder builder(columns);
  auto loc = columns.getLoc();
  auto tiled = builder.create<affine::AffineForOp>(loc, 0, n / 2);
  tiled->setDiscardableAttrs(columns->getDiscardableAttrDictionary());
  tiled->setAttr("sycl.register_tile_rows", builder.getI64IntegerAttr(2));
  rows.setConstantUpperBound(m / 2);
  builder.setInsertionPointToStart(tiled.getBody());
  auto offset = [&](Value iv, int64_t stride) -> Value {
    auto map =
        AffineMap::get(1, 0, getAffineDimExpr(0, iv.getContext()) + stride);
    return builder.create<affine::AffineApplyOp>(loc, map, iv);
  };
  std::array<Value, 2> rowIndex{row, offset(row, m / 2)};
  std::array<Value, 2> colIndex{tiled.getInductionVar(),
                                offset(tiled.getInductionVar(), n / 2)};
  auto indices = [&](Value first, Value second) {
    SmallVector<Value, 3> index;
    if (batch)
      index.push_back(batch);
    index.append({first, second});
    return index;
  };
  SmallVector<Value, 4> initial;
  for (Value r : rowIndex)
    for (Value s : colIndex)
      initial.push_back(
          constant ? constant.getResult()
                   : builder.create<memref::LoadOp>(loc, c, indices(r, s))
                         .getResult());
  Value lo = builder.create<arith::ConstantIndexOp>(loc, 0);
  Value hi = builder.create<arith::ConstantIndexOp>(loc, *extent);
  Value step = builder.create<arith::ConstantIndexOp>(loc, 1);
  auto next = builder.create<scf::ForOp>(
      loc, lo, hi, step, initial,
      [&](OpBuilder &nested, Location here, Value iv, ValueRange carry) {
        auto widen = [&](Value buffer, Value firstIndex, Value secondIndex,
                         arith::ExtFOp oldCast) -> Value {
          Value load = nested.create<memref::LoadOp>(
              here, buffer, indices(firstIndex, secondIndex));
          IRMapping map;
          map.map(oldCast.getIn(), load);
          return nested.clone(*oldCast, map)->getResult(0);
        };
        std::array<Value, 2> left, right;
        for (unsigned i = 0; i < 2; ++i) {
          left[i] = widen(a, rowIndex[i], iv, first.af);
          right[i] = widen(b, iv, colIndex[i], first.bf);
        }
        SmallVector<Value, 4> result;
        for (unsigned r = 0; r < 2; ++r)
          for (unsigned s = 0; s < 2; ++s) {
            IRMapping map;
            map.map(first.af.getResult(), left[r]);
            map.map(first.bf.getResult(), right[s]);
            nested.clone(*first.mul, map);
            map.map(first.add.getLhs(), carry[r * 2 + s]);
            result.push_back(nested.clone(*first.add, map)->getResult(0));
          }
        nested.create<scf::YieldOp>(here, result);
      });
  next->setAttrs(reduction->getAttrs());
  unsigned i = 0;
  for (Value r : rowIndex)
    for (Value s : colIndex)
      builder.create<memref::StoreOp>(loc, next.getResult(i++), c,
                                      indices(r, s));
  columns.erase();
  return true;
}

struct MatmulMicrotilePass
    : PassWrapper<MatmulMicrotilePass, OperationPass<ModuleOp>> {
  MLIR_DEFINE_EXPLICIT_INTERNAL_INLINE_TYPE_ID(MatmulMicrotilePass)
  StringRef getArgument() const final { return "sycl-matmul-microtile"; }
  StringRef getDescription() const final {
    return "Share both operands in four-output scalar register tiles";
  }
  void getDependentDialects(DialectRegistry &registry) const override {
    registry.insert<affine::AffineDialect, arith::ArithDialect,
                    memref::MemRefDialect, scf::SCFDialect>();
  }
  void runOnOperation() override {
    SmallVector<affine::AffineForOp> candidates;
    getOperation().walk<WalkOrder::PostOrder>([&](affine::AffineForOp loop) {
      auto tile = loop->getAttrOfType<IntegerAttr>("sycl.register_tile");
      if (tile && tile.getInt() == 4)
        candidates.push_back(loop);
    });
    for (auto loop : candidates)
      retile(loop);
  }
};
} // namespace

std::unique_ptr<OperationPass<ModuleOp>>
mlir::triton::sycl::createMatmulMicrotilePass() {
  return std::make_unique<MatmulMicrotilePass>();
}
