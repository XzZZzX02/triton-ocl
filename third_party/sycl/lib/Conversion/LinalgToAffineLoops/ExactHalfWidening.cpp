#include "sycl/include/Conversion/LinalgToAffineLoops/Passes.h"
#include "sycl/include/Utils/HalfWidening.h"
#include "mlir/Dialect/Affine/IR/AffineOps.h"
#include "mlir/Dialect/Func/IR/FuncOps.h"
#include "mlir/Dialect/GPU/IR/GPUDialect.h"
#include "mlir/Dialect/MemRef/IR/MemRef.h"
#include "mlir/Dialect/SCF/IR/SCF.h"
#include "mlir/IR/BuiltinOps.h"
#include "llvm/ADT/STLExtras.h"

using namespace mlir;
using namespace mlir::triton::sycl;

namespace {
bool isExternalView(Value value, func::FuncOp function) {
  auto view = value.getDefiningOp<memref::ReinterpretCastOp>();
  if (!view)
    return false;
  auto arg = dyn_cast<BlockArgument>(view.getSource());
  return arg && arg.getOwner() == &function.front() &&
         isa<UnrankedMemRefType>(arg.getType());
}

bool isLocalHalf(Value value) {
  auto alloc = value.getDefiningOp<memref::AllocOp>();
  return alloc && alloc.getType().getElementType().isF16() &&
         alloc.getType().hasStaticShape() &&
         alloc.getType().getLayout().isIdentity() &&
         !alloc->hasAttr("sycl.thread_private");
}

affine::AffineForOp distributedPhase(Operation *op, StringRef marker) {
  for (auto loop = op->getParentOfType<affine::AffineForOp>(); loop;
       loop = loop->getParentOfType<affine::AffineForOp>()) {
    if (!isa<func::FuncOp>(loop->getParentOp()))
      continue;
    auto depth = loop->getAttrOfType<IntegerAttr>("sycl.distribution_depth");
    if (!loop->getAttrOfType<UnitAttr>("sycl.distribute") ||
        !loop->getAttrOfType<UnitAttr>(marker) || !depth ||
        !depth.getType().isInteger(64) || depth.getInt() <= 0 ||
        loop->hasAttr("sycl.vector_copy"))
      return {};
    auto current = loop;
    int64_t points = 1;
    for (int64_t i = 0, e = depth.getInt(); i < e; ++i) {
      if (!current || !current.hasConstantBounds() ||
          current.getConstantLowerBound() != 0 ||
          current.getConstantUpperBound() <= 0 || current.getStep() != 1 ||
          current.getNumResults() ||
          points > INT64_MAX / current.getConstantUpperBound())
        return {};
      points *= current.getConstantUpperBound();
      if (i + 1 == e)
        return current->isProperAncestor(op) ? loop : affine::AffineForOp{};
      auto &ops = current.getBody()->getOperations();
      if (ops.size() != 2)
        return {};
      current = dyn_cast<affine::AffineForOp>(&ops.front());
    }
  }
  return {};
}

Value loadBuffer(Value value) {
  if (auto load = value.getDefiningOp<memref::LoadOp>())
    return load.getMemRef();
  if (auto load = value.getDefiningOp<affine::AffineLoadOp>())
    return load.getMemRef();
  return {};
}

bool hasStagedInput(arith::ExtFOp ext, affine::AffineForOp output) {
  Value buffer = loadBuffer(ext.getIn());
  if (!buffer || !isLocalHalf(buffer))
    return false;
  Operation *load = ext.getIn().getDefiningOp();
  if (distributedPhase(load, "sycl.terminal_store_distribution") != output)
    return false;

  // Only direct accesses to this allocation are allowed by isCopyOp. Every
  // write to the slot before the terminal phase must be cooperative, and a
  // staging write to a different slot cannot make this conversion eligible.
  bool staged = false;
  for (Operation *user : buffer.getUsers()) {
    if (!isa<memref::StoreOp, affine::AffineStoreOp>(user))
      continue;
    auto input = distributedPhase(user, "sycl.cooperative_load_staging");
    if (!input || input == output || input->getBlock() != output->getBlock() ||
        !input->isBeforeInBlock(output))
      return false;
    staged = true;
  }
  return staged;
}

template <class StoreOp>
bool isOutputStore(StoreOp store, func::FuncOp function) {
  Value value = store.getValueToStore();
  if (value.getType().isF16())
    return isLocalHalf(store.getMemRef());
  auto ext = value.getDefiningOp<arith::ExtFOp>();
  return ext && canWidenHalfExactly(ext) && value.hasOneUse() &&
         isExternalView(store.getMemRef(), function);
}

// A widening in a dot or reduction loop can change the profitability of
// ordered unroll. Do not partially optimize a mixed compute kernel even if
// it also has an eligible-looking store.
bool isCopyOp(Operation *op, func::FuncOp function) {
  if (auto ext = dyn_cast<arith::ExtFOp>(op)) {
    if (!canWidenHalfExactly(ext) || !ext.getResult().hasOneUse())
      return false;
    Operation *user = *ext.getResult().getUsers().begin();
    return isa<memref::StoreOp, affine::AffineStoreOp>(user);
  }
  if (auto store = dyn_cast<memref::StoreOp>(op))
    return isOutputStore(store, function);
  if (auto store = dyn_cast<affine::AffineStoreOp>(op))
    return isOutputStore(store, function);
  auto halfLoad = [&](Value result, Value buffer) {
    return result.getType().isF16() &&
           (isLocalHalf(buffer) || isExternalView(buffer, function));
  };
  if (auto load = dyn_cast<memref::LoadOp>(op))
    return halfLoad(load.getResult(), load.getMemRef());
  if (auto load = dyn_cast<affine::AffineLoadOp>(op))
    return halfLoad(load.getResult(), load.getMemRef());
  if (auto view = dyn_cast<memref::ReinterpretCastOp>(op))
    return isExternalView(view.getResult(), function);
  if (auto alloc = dyn_cast<memref::AllocOp>(op))
    return isLocalHalf(alloc.getResult());
  if (auto dealloc = dyn_cast<memref::DeallocOp>(op))
    return isLocalHalf(dealloc.getMemref());
  if (auto loop = dyn_cast<affine::AffineForOp>(op))
    return loop.getNumResults() == 0;

  auto maskOrIndex = [](Type type) { return type.isIntOrIndex(); };
  auto copyValue = [&](Type type) { return type.isF16() || maskOrIndex(type); };
  if (auto branch = dyn_cast<scf::IfOp>(op))
    return llvm::all_of(branch.getResultTypes(), copyValue);
  if (isa<scf::YieldOp, arith::ConstantOp>(op))
    return llvm::all_of(op->getOperandTypes(), copyValue) &&
           llvm::all_of(op->getResultTypes(), copyValue);
  if (auto ret = dyn_cast<func::ReturnOp>(op))
    return ret.getNumOperands() == 0;
  if (isa<affine::AffineYieldOp, affine::AffineApplyOp, gpu::BarrierOp,
          gpu::GlobalIdOp>(op))
    return true;
  return op->getName().getDialectNamespace() == "arith" &&
         llvm::all_of(op->getOperandTypes(), maskOrIndex) &&
         llvm::all_of(op->getResultTypes(), maskOrIndex);
}

struct ExactHalfWideningPass
    : PassWrapper<ExactHalfWideningPass, OperationPass<ModuleOp>> {
  MLIR_DEFINE_EXPLICIT_INTERNAL_INLINE_TYPE_ID(ExactHalfWideningPass)
  StringRef getArgument() const final { return "sycl-exact-half-widening"; }
  StringRef getDescription() const final {
    return "Use exact binary16 decoding in cooperatively staged f32 copies";
  }
  void runOnOperation() override {
    auto marker = UnitAttr::get(&getContext());
    getOperation().walk([&](arith::ExtFOp op) {
      op->removeAttr(halfWidening);
    });
    getOperation().walk([&](func::FuncOp function) {
      if (!function.getBody().hasOneBlock())
        return;
      SmallVector<arith::ExtFOp> candidates;
      auto result = function.walk([&](Operation *op) {
        if (op == function.getOperation())
          return WalkResult::advance();
        if (!isCopyOp(op, function))
          return WalkResult::interrupt();
        if (auto ext = dyn_cast<arith::ExtFOp>(op)) {
          constexpr StringLiteral terminal = "sycl.terminal_store_distribution";
          auto output = distributedPhase(*ext.getResult().getUsers().begin(), terminal);
          if (output && distributedPhase(ext, terminal) == output &&
              hasStagedInput(ext, output))
            candidates.push_back(ext);
        }
        return WalkResult::advance();
      });
      if (!result.wasInterrupted())
        for (auto ext : candidates)
          ext->setAttr(halfWidening, marker);
    });
  }
};
} // namespace

std::unique_ptr<OperationPass<ModuleOp>>
mlir::triton::sycl::createExactHalfWideningPass() {
  return std::make_unique<ExactHalfWideningPass>();
}
