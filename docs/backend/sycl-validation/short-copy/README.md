# Distributing short masked copies on gfx906

Enable `short_copy_distribution=True` with `distribute_work=True`. The opt-in
`sycl-short-copy-distribution` pass runs after terminal store scheduling and
before launch specialization and the final half-copy guard. Its option is
part of the SYCL cache key. It targets standalone copies, not matrix products.

[Triton's masked memory example](https://triton-lang.org/main/getting-started/tutorials/01-vector-add.html)
illustrates independent bounds checks. MLIR's [copy-to-thread mapping](https://mlir.llvm.org/docs/Dialects/Transform/#transformstructuredgpumap_copy_to_threads-transformmapcopytothreadsop)
and [thread distribution with synchronization](https://mlir.llvm.org/docs/Dialects/Transform/#transformgpumap_nested_forall_to_threads-transformmapnestedforalltothreads)
motivate planning ownership and synchronization together. [Tillet, Kung and
Cox](https://www.eecs.harvard.edu/~htk/publication/2019-mapl-tillet-kung-cox.pdf)
discuss tile-level parallelization and memory access in Triton. The work and
launch thresholds here come from dfcs measurements.

## Legality and launch choice

The pass requires exactly two top-level affine loop nests in a direct
entry. The first fills a fresh shared buffer with a masked f16 or f32 read
or a constant. The second reads each corresponding element once and writes
it under a separate mask. Both must cover the complete static rank 1–3
buffer with unit steps. Extra effects, private storage, escaping views,
volatile loops and lane-dependent captures disqualify the schedule. A
hoisted broadcast input view must have uniform operands. The backend maps
its program ID to a group ID.

For 64–255 elements the address proof can enumerate the output offsets
without relying on a stride ordering. It rejects duplicates modulo the
narrowest intermediate width, including the byte scaling of a 64-bit
pointer. This accepts reversed and interleaved layouts. An unknown stride
or even a potential collision masked out at runtime fails the proof.
The input and output schedules commit together. The global and local
barrier after the read completes the group snapshot before overlapping
output writes. It does not synchronize different groups. The parallel
f16 output retains the volatile storage-bit guard. Replanning work
ownership checks both phases again.

The unguarded experiment (23792635) slowed five single-work-item half
copies by 69–99%. Below half a wave (32 work-items), the host now launches
the original serial schedule. Above that cutoff, including 32, it launches
a separate parallel kernel. Both launchers use the product of all three
local dimensions after range validation. The small-group specialization
retains the original half accesses. The audit reconstructs the serial
device source for every match and compares it to the disabled source.

## Device results, dfcs, 2026-12-15

| Active schedule | Jobs | Lower medians / pairs | Median reduction |
| --- | --- | ---: | ---: |
| Regular, including tails | 23792698, 23792703, 23792713, 23792715, 23792718, 23792720 | 400 / 400 | 57.32% |
| Launch boundaries and sparse masks | 23792697, 23792702 | 119 / 120 | 34.20% |
| Longer empty and one-write runs | 23792716, 23792733, 23792738 | 240 / 240 | 26.08% |
| All active measurements | | 759 / 760 | 42.74% |

Each pair is one job, program configuration and launch. Repeats count
separately. Each round alternates the two variants on the same queue.
Divide their median device event durations (on/off) and take the median
across rounds. Regular and boundary runs used 7 rounds of 95 samples per
arm. Longer runs used 15 rounds of 191. Timings exclude compilation, host
selection and transfers. In particular the second kernel specialization
can increase code size and JIT work. No end-to-end speedup is inferred.

All 2,800 regular rounds improved. The median reduction was 60.08% for
f16 and 55.39% for f32. Across the full active data, 46 of 7,240 rounds
did not improve. The one slower pair was an empty f32 mask at 32 threads
(+0.83%). Four other measurements of that launch were faster, including
one on the original node. All 290 distinct active program/launch labels
had a median ratio below one across jobs. The 80 small-group controls
(1, 3, 15 and 31 threads) and 120 compile-time controls both had median
ratio 1.00. Individual controls varied: one 512-element f16 case was
25.28% slower despite identical source. In the longer controls 23792826
and 23792827 this became +1.22% and 0%. The median of the 16 longer
control pairs was 1.00. These are observations on gfx906, not a guarantee
for unmeasured hardware, programs or launch sizes.

The 13 completed jobs for this build checked 1,538 launch configurations,
231,419,772 elements including padding and sentinel guards, and 2,424,480
timed events. The driver checks fresh results bitwise before timing each
round, including all 65,536 half encodings in a dense pass. It also checks
248 in-place launches from restored input, with no repeated timed updates.
Strided, broadcast, negative, transposed, interleaved, batched and padded
layouts, mismatched read/write bounds, holes, empty masks, single writes,
and 3D local ranges are included. The 201 dedicated checks include cache
isolation, pass ordering, stale requests, malformed launch tags and static
proofs for non-power-of-two extents. Additional regression suites checked
3,069 cases. The end-to-end frontend tests exercise 64 and 128 elements
in the selected range; they do not time every legal IR extent.

## Composition and generated code

The new schedule is disjoint from the existing matrix and large-copy
schedules. On 44 representative matrix layouts at each of 8×16×64,
8×32×16 and 16×32×32, both MEMIR and generated SYCL matched byte for byte
on/off. The first shape also matched the 44 enabled hashes from the
previous commit's small-tile-store coverage manifest. These programs
exercise register tiling, two-column specialization, ordered unroll,
initializer forwarding, cooperative loads and large and small tile stores.
The large-copy controls retain cooperative loads and wide or half-output
distribution. These comparisons establish unchanged generated code, not
independent speedups from simultaneous matches. The short pass alone with
work distribution improved all 60 regular comparisons. For a shared
rank-two reversed-to-padded case with holes, both f16 and f32 emitted the
same pair of sources alone and under the full option stack.

The offline checks on login10 use the final JIT IR from actual launches
and llc for gfx906. They are not disassembly of the resident device binary.
Seven fallback comparisons had identical instruction streams and resource
counts: three single-lane controls, one output collision and three large
copies. The parallel 64-element f16 sample reduced static conditional
branches 6→2 and VGPRs 45→42, with a flat half store. The f32 negative
stride to transposed copy reduced branches 18→4 and global load/store sites
4→1 each, with VGPRs 44→46. No sampled kernel used scratch or MFMA.

Jobs 23792630 (unguarded) and 23792717 (guarded) aborted in the host
allocator while AdaptiveCpp built a command node. The archive retains
their partial results and backtraces without memory maps. Neither counts
toward accepted measurements. The two affected nodes completed the longer
sparse repeats with the [AdaptiveCpp runtime](https://github.com/AdaptiveCpp/AdaptiveCpp/blob/v25.10.0/doc/env_variables.md)
GC trigger raised above one process's submission count. This test-only
setting also applies to the two longer large-copy controls. The cause of
the intermittent host allocator failure remains unresolved. The production
pipeline does not change runtime settings.

## Reproduction

From this directory, with Python 3.10+ and GNU coreutils:

~~~sh
work=$(mktemp -d)
tar xzf dfcs-evidence.tar.gz -C "$work"
(cd "$work/dfcs" && sha256sum -c --quiet content.sha256)
python3 audit.py "$work/dfcs" > "$work/audit.json"
cmp audit.json "$work/audit.json"
~~~

The guarded results are under dfcs/guard. Earlier measurements and
patches are diagnostic only. The auditor uses the recorded Slurm IDs.
To regenerate cases on dfcs, first build the SYCL backend on login10,
set repo and run to absolute checkout and fresh experiment paths, and
keep the sibling validation harnesses in place. Run only the final
command below through Slurm; it executes the selected DCU benchmark.

~~~sh
base=/public/home/dtune/zzx/triton
source "$base/env.sh"
unset LD_PRELOAD
harness="$repo/docs/backend/sycl-validation/short-copy"
export PYTHONPATH="$repo/python:$repo/python/test/sycl:$harness/../matmul-microtile:$harness/../small-tile-staging"
export TRITON_CACHE_DIR="$run/cache"
"$base/bin/python-triton" "$harness/contracts.py" "$run/contract2"
"$base/bin/python-triton" "$harness/dot_controls.py" "$run/dots.json"
suite=pilot
bash "$harness/compile-dfcs.sh" "$repo" "$run" "$suite"
sbatch --chdir="$run" --output="$run/%j.log" "$harness/measure-dfcs.sbatch" "$run" "$suite" 0 all
~~~

Repeat with order 1 on another node. Compile extended and additional
similarly. The optional subsets are boundary and sparse for pilot, large
for extended. Append defer after the subset to use the 8192-node trigger.
For order 0 pilot all, pilot boundary and extended large, run the following
on login10 after the job completes:

~~~sh
bash "$harness/offline-isa-dfcs.sh" "$run" "$job"
~~~
