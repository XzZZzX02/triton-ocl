# SYCL copies between two local matrices

One-shot bufferization can materialize a `memref.copy` from a shared dot
initializer into a distinct accumulator allocation. The SYCL emitter used
to emit only a barrier if both operands were ordinary rank-two allocations.
The accumulator could then start with uninitialized local memory.

The emitter now assigns each element to one work item using its linear local
ID and the full local range. It indexes both local accessors by row and
column, then fences the destination before the next phase. The new path
requires separate, static identity-layout allocations in the function body;
unhandled rank-two copies fail translation instead of silently omitting the
write. The reinterpret-cast and existing one-dimensional paths are unchanged.

The regression initializes the source and destination to different values,
copies a non-square 7×19 tile, overwrites one destination element, then reads
both buffers and checks the output guard. On dfcs, job `23765266` completed
on gfx906 with 9,660 bit comparisons across f16 and f32, including signed
zeros, subnormals, infinities and NaN payloads. Local ranges are 1, 48, 64,
128, 3×5 and 4×4×4. Frontend checks and AdaptiveCpp compilation ran on
`login10`; Slurm only executed the prepared tests on the DCU.

The archive also has a source replay for 196 versions of the dot kernels
from the microtile study. The emitter produced identical SYCL for 192 of
them. The four changes are the two before/after-microtile pairs that have
the missing accumulator copy.

From the project root, emit the test with
`python-triton python/test/sycl/local_copy_2d.py /path/to/run/copy`.
Compile `python/test/sycl/local_copy_2d.cpp` on the login node with
`acpp --acpp-targets=generic -O2 -std=c++17`, including the generated
`copy/f32` or `copy/f16` directory and writing `run` there. Generate
`copy/binaries.sha256` from that run directory before using
`measure-dfcs.sbatch`. The measured inputs, checksums, results and replay
are in `dfcs-23765266.tar.gz`.
