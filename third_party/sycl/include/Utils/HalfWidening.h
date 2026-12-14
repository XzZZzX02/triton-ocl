#ifndef TRITON_SYCL_HALF_WIDENING_H
#define TRITON_SYCL_HALF_WIDENING_H

#include "mlir/Dialect/Arith/IR/Arith.h"

namespace mlir::triton::sycl {
inline constexpr llvm::StringLiteral halfWidening = "sycl.exact_half_widening";

inline bool canWidenHalfExactly(arith::ExtFOp op) {
  return op.getIn().getType().isF16() && op.getResult().getType().isF32() &&
         !op->hasAttr("sycl.rounding");
}

inline bool useExactHalfWidening(arith::ExtFOp op) {
  return op->getAttrOfType<UnitAttr>(halfWidening) && canWidenHalfExactly(op);
}
} // namespace mlir::triton::sycl

#endif
