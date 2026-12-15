#ifndef TRITON_SYCL_STRIDED_COPY_H
#define TRITON_SYCL_STRIDED_COPY_H

#include "mlir/Dialect/Affine/IR/AffineOps.h"
#include "mlir/Dialect/Arith/IR/Arith.h"
#include "mlir/Dialect/Func/IR/FuncOps.h"
#include "mlir/Dialect/MemRef/IR/MemRef.h"
#include "mlir/Dialect/Utils/StaticValueUtils.h"
#include "llvm/ADT/STLExtras.h"
#include <algorithm>
#include <optional>

namespace mlir::triton::sycl {

// One coefficient per nontrivial axis. Only direct scalar parameters are
// available at dispatch; never try to evaluate a device expression on host.
struct CopyStride {
  int64_t extent;
  Value argument;
  int64_t constant;
};

struct StridedCopyLayout {
  SmallVector<CopyStride, 3> axes;
  unsigned bits;
};

// Recover the same stride expression at planning and translation time.
// The enclosing paired-copy proof checks group uniformity and side effects.
// Integer casts preserve congruence at the narrowest width on the path.
inline std::optional<StridedCopyLayout>
stridedCopyLayout(affine::AffineForOp root, memref::StoreOp store) {
  auto function = dyn_cast<func::FuncOp>(root->getParentOp());
  auto view = store.getMemRef().getDefiningOp<memref::ReinterpretCastOp>();
  if (!function || !view || view.getMixedOffsets().size() != 1 ||
      view.getMixedStrides().size() != 1 || store.getIndices().size() != 1 ||
      getConstantIntValue(store.getIndices()[0]) != 0 ||
      getConstantIntValue(view.getMixedStrides()[0]) != 1)
    return std::nullopt;
  Value offset = dyn_cast<Value>(view.getMixedOffsets()[0]);
  auto element = store.getValueToStore().getType();
  if (!offset || (!element.isF16() && !element.isF32()))
    return std::nullopt;
  StridedCopyLayout result{{}, element.isF16() ? 63u : 62u};
  SmallVector<Value, 3> ivs;
  for (auto loop = root; loop;) {
    if (ivs.size() == 3 || !loop.hasConstantBounds() ||
        loop.getConstantLowerBound() || loop.getStep() != 1 ||
        loop.getConstantUpperBound() <= 0 || !loop->isAncestor(store))
      return std::nullopt;
    ivs.push_back(loop.getInductionVar());
    result.axes.push_back({loop.getConstantUpperBound(), {}, 0});
    loop = dyn_cast<affine::AffineForOp>(&loop.getBody()->front());
  }

  // Accept sums and differences of distinct IVs scaled by one literal or
  // argument. Signs are immaterial to the span proof. Reject a second term
  // for an axis, scaled sums, scatter indices and unsupported arithmetic.
  SmallVector<Value> pending{offset};
  unsigned budget = 256;
  auto strip = [&](Value value) -> Value {
    while (budget) {
      --budget;
      auto type = value.getType();
      if (!type.isIndex() && !type.isInteger(32) && !type.isInteger(64))
        return {};
      if (type.isInteger(32)) result.bits = 32;
      auto *op = value.getDefiningOp();
      if (!isa_and_nonnull<arith::IndexCastOp, arith::IndexCastUIOp,
                           arith::ExtSIOp, arith::ExtUIOp, arith::TruncIOp>(op))
        return value;
      value = op->getOperand(0);
    }
    return {};
  };
  while (!pending.empty()) {
    Value term = strip(pending.pop_back_val());
    if (!term) return std::nullopt;
    if (root.isDefinedOutsideOfLoop(term) || getConstantIntValue(term))
      continue;
    auto *op = term.getDefiningOp();
    if (isa_and_nonnull<arith::AddIOp, arith::SubIOp>(op)) {
      pending.append(op->operand_begin(), op->operand_end());
      continue;
    }
    Value factor;
    if (auto mul = term.getDefiningOp<arith::MulIOp>()) {
      term = strip(mul.getLhs());
      factor = strip(mul.getRhs());
      if (!term || !factor) return std::nullopt;
      if (!llvm::is_contained(ivs, term)) std::swap(term, factor);
    }
    auto it = llvm::find(ivs, term);
    if (it == ivs.end()) return std::nullopt;
    auto &axis = result.axes[it - ivs.begin()];
    if (axis.argument || axis.constant) return std::nullopt;
    if (!factor) {
      axis.constant = 1;
    } else if (auto arg = dyn_cast<BlockArgument>(factor)) {
      if (arg.getOwner() != &function.front()) return std::nullopt;
      axis.argument = arg;
    } else if (auto c = getConstantIntValue(factor); c && *c) {
      axis.constant = *c;
    } else {
      return std::nullopt;
    }
  }
  llvm::erase_if(result.axes, [](const CopyStride &a) { return a.extent == 1; });
  if (!llvm::any_of(result.axes, [](const CopyStride &a) { return bool(a.argument); }) ||
      llvm::any_of(result.axes, [](const CopyStride &a) { return !a.argument && !a.constant; }))
    return std::nullopt;
  return result;
}
} // namespace mlir::triton::sycl

#endif
