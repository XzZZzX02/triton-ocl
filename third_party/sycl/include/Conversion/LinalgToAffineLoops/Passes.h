#ifndef LINALG_TO_AFFINE_LOOPS_CONVERSION_PASSES_H
#define LINALG_TO_AFFINE_LOOPS_CONVERSION_PASSES_H

#include "mlir/Pass/Pass.h"
#include "mlir/Transforms/DialectConversion.h"

namespace mlir {
class ModuleOp;
namespace affine { class AffineForOp; }
namespace func { class FuncOp; }
template <typename T> class OperationPass;

namespace triton::sycl {

#define GEN_PASS_DECL
#include "sycl/include/Conversion/LinalgToAffineLoops/Passes.h.inc"

std::unique_ptr<OperationPass<ModuleOp>> createLinalgToAffineLoopsPass();
std::unique_ptr<OperationPass<ModuleOp>> createLocalMemoryReusePass();
bool mayReuseLocalMemory(func::FuncOp function);
std::unique_ptr<OperationPass<ModuleOp>> createFPContractGuardPass();
std::unique_ptr<OperationPass<ModuleOp>> createExactHalfWideningPass();
std::unique_ptr<OperationPass<ModuleOp>> createElementwiseFusionPass();
std::unique_ptr<OperationPass<ModuleOp>> createGroupReductionPass();
std::unique_ptr<OperationPass<ModuleOp>> createRegisterAccumulatorPass();
std::unique_ptr<OperationPass<ModuleOp>>
createMatmulRegisterTilingPass(bool twoColumnFallback = false);
std::unique_ptr<OperationPass<ModuleOp>> createMatmulMicrotilePass();
std::unique_ptr<OperationPass<ModuleOp>> createMatmulThinTilePass();
std::unique_ptr<OperationPass<ModuleOp>> createTwoColumnLaunchGuardPass();
std::unique_ptr<OperationPass<ModuleOp>> createOrderedReductionUnrollPass(unsigned factor);
std::unique_ptr<OperationPass<ModuleOp>> createAccumulatorInitForwardingPass();
std::unique_ptr<OperationPass<ModuleOp>> createWorkDistributionPass();
std::unique_ptr<OperationPass<ModuleOp>> createCooperativeLoadStagingPass();
std::unique_ptr<OperationPass<ModuleOp>> createSmallTileStagingPass();
std::unique_ptr<OperationPass<ModuleOp>> createVectorMemoryPass();
std::unique_ptr<OperationPass<ModuleOp>> createTerminalStoreDistributionPass();
std::unique_ptr<OperationPass<ModuleOp>> createSmallTileStorePass();
std::unique_ptr<OperationPass<ModuleOp>> createShortCopyDistributionPass();
std::unique_ptr<OperationPass<ModuleOp>> createStridedCopyDistributionPass();
bool planShortCopyInput(affine::AffineForOp loop, Value buffer);
enum class CopySchedule { Static, Strided, Recheck };
void planShortCopy(func::FuncOp function, CopySchedule schedule);
std::unique_ptr<OperationPass<ModuleOp>> createSerialHalfCopyGuardPass();
std::unique_ptr<OperationPass<ModuleOp>> createHalfStoreDistributionPass();
bool planHalfStoreDistribution(affine::AffineForOp loop);
// Re-prove marked external stores after another pass rebuilds work ownership.
bool planTerminalStoreDistribution(affine::AffineForOp loop);
bool planSmallTileStore(affine::AffineForOp loop);

#define GEN_PASS_REGISTRATION
#include "sycl/include/Conversion/LinalgToAffineLoops/Passes.h.inc"

} // namespace triton::sycl
} // namespace mlir

#endif
