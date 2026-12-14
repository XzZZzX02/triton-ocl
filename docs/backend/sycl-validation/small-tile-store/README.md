# Parallel writeback of small masked output tiles on gfx906

Enable `small_tile_store=True` to request `sycl-small-tile-store`. It is off by
default and participates in the SYCL cache key. For the current Triton
frontend use work distribution, cooperative load staging, register
accumulator promotion and initializer forwarding. The pass can run with
or without the existing large terminal store pass, two-column register
tiling or ordered unrolling. It uses no MFMA instructions.

[Triton's matrix multiplication tutorial](https://triton-lang.org/main/getting-started/tutorials/03-matrix-multiplication.html)
shows the masked output tile. [CUTLASS's epilogue](https://docs.nvidia.com/cutlass/latest/media/docs/cpp/efficient_gemm.html#epilogue)
motivates separating the thread mapping for computation from the one for
writing results. Here the producer already leaves its results in shared
memory. The change distributes only the final copy across the work-group,
reusing the existing address and mask expressions. The thresholds below
come from dfcs measurements, not performance claims from either project.

## Selection and safety

The existing terminal pass starts at 256 output elements. This schedule
accepts 128–255 elements (at least two waves of independent stores),
counting a physical batch but excluding the grid. It requires a rank two
or three, unit-step, static iteration domain over the complete local f32
buffer and a single masked copy to an external scalar view. A guard proves
that the destination addresses are unique, including narrow integer wrap
and byte-address overflow. Escaping allocations, private or volatile
copies, unsupported memory attributes, prior external writes, unproved
captures or subsequent memory dependencies prevent distribution. The
pass adds a barrier if needed. Re-running work distribution rechecks the
proof rather than trusting a stale store marker.

Profitability also requires all external reads in preceding phases to be
parallel. The local result must come directly from a single constant-seeded
reduction with one output per point or two disjoint column halves. The
pass checks the producer domain, each result's destination and SSA uses.
It follows the ordered f32 adds back to each carry, checking the f16 loads,
conversions and products. A zero-based static domain of at least 64 updates
leaves at least eight iterations at the maximum supported expansion of 8.
The guard counts the original work even if the loop is already expanded.
It runs before launch specialization, so the same rule covers the scalar
alternative. None of the decisions depend on model names, transpose flags
or a list of matrix dimensions.

## Results on dfcs, 2026-12-15

All **326** active timed pairs had lower median duration. The median
reduction across configurations was **9.79%** (0.08%–18.60%). Count a
configuration once per node, kernel and launch. Each round interleaves
variants on one queue. Divide the enabled median event time by the disabled
median event time, then take the median of those ratios across rounds.
There were five rounds of 63 events per arm. These are kernel times.

| Jobs | Surviving cases | Timed pairs | Median reduction per job |
| --- | --- | ---: | --- |
| 23791959, 23791962 | Earlier held-out shapes | 40 | 10.60%, 10.59% |
| 23792324 | Additional scalar shapes | 20 | 10.45% |
| 23792376 | 22 of the 44 representative layouts | 66 | 11.74% |
| 23792381, 23792383 | New shapes, physical batches, large store pass disabled | 200 | 9.27%, 9.30% |

The other 22 layouts used native f32 operands. Their 66 timed controls
had identical source and median change zero. Layouts include NN, NT, TN,
TT, padding, broadcast and negative strides. Across all 158 equal-source
paired controls, median change was zero. Shapes outside these tests and
other external models are unverified.

325 of 326 active pairs improved in every round. For 32×4×128 TN with
96 groups of 48, one round tied and one was slower by 1 ns. Repeating
**all** K=128 dot programs at the two low-margin launches on two nodes
(23792409, 23792415; 11 rounds of 255 events per arm) gave 32 lower
medians, 30 in every round. The same case had two tied rounds on one
node and one 159 ns loss on the other, with a median saving of about
0.08% on each. Treat it as effectively neutral. Repeat jobs are excluded
from the main estimate.

Offline lowering of device IR from 23792381 with gfx906 llc reduced static
global stores from 35 to 1 on 4×32×64 NN and 16 to 1 on 8×16×128 TT.
VGPR counts stayed at 76 and 80 respectively, with no scratch or MFMA.
The short TT fallback has the same instruction stream. These are offline
instruction counts, not dynamic memory transactions.

## Pass interactions

Each four-way driver rotates four schedules on the same queue: neither,
existing pass only, writeback only, both. Six rounds of 80 events per arm
measure both marginal effects. The table shows the median duration
reduction from each switch. Only genuinely active arms count.

| Existing pass | Configurations | Existing alone | Existing after writeback | Writeback alone | Writeback after existing |
| --- | ---: | ---: | ---: | ---: | ---: |
| Ordered unroll (2, 4, 8) | 96 | 3.32% | 4.39% | 10.23% | 10.68% |
| Two columns at local size 64 | 16 | 11.38% | 11.67% | 9.05% | 9.42% |

On every active round writeback improved both schedules and the existing
pass improved the writeback schedule. The old unroll alone lost 0.29%
and 0.21% in two factor-two TT measurements with local size 128. With
writeback, unroll saved 1.07% and 0.65% there. Eight local-size-128
comparisons of the two-column switch used its scalar launch alternative
and are excluded. Jobs: 23792028, 23792029, 23792333, 23792336,
23792389, 23792392.

Two **prerequisites** are structural in the measured frontend. Without
initializer forwarding the independent fill or reload disqualifies the
copy; without cooperative staging the serial external reads disqualify it.
The disabled prerequisite yields identical source with either writeback
setting. With the prerequisite, writeback saved a median 10.12% in 24
forwarding contexts and 10.80% in 48 staging contexts, faster every round.
Both combined schedules beat the all-off arm every round. This tests
conditional benefit, not independent matching. Jobs: 23792333, 23792336,
23792367, 23792368. Twelve comparisons in 23792312 and 23792314 with
real LDS savings from double dots are fallback controls. They cannot prove
independence with active LDS reuse. The same limitation applies to passes
that never match the retained domain.

## Rejected opportunities and replay

- The first copy-only candidate impaired initializer forwarding on a
  two-column reduction. One measured 2.64% gain became a 5.31% loss.
  Require the actual constant seed and complete producer ownership.
- Short scalar reductions lost up to 1.95% of unroll performance. Repeats
  23792008 and 23792009 used unchanged executables and different starting
  orders. The exact reversals varied, but one other node also regressed.
  At 32 steps a tiled case still reversed by 1.02%. Native f32 unroll
  medians were near zero, with different emitted instructions and unstable
  individual signs. Retain only long, widened f16 multiply-add chains.
- At 64 steps the NT tail with serial inputs regressed 0.75% in job
  23792333. All six rounds lost. Check preceding phases for serial reads,
  including when followed by a local transpose.

The clean release build replayed 526 historical variants: 263 disabled,
48 preserved and 215 resolving to the disabled source. The audit compares
MEMIR and generated SYCL hashes. It reuses timings only for complete,
unchanged programs, including the combined header and driver. A changed
arm excludes the entire historical program. The 22 unchanged f16 layout
executables were reused after checking all sources and binary hashes.
The f32 layout controls were rebuilt. The archive includes the rejected
patches, logs, manifests, event samples, LLVM, assembly and accounting.
It contains text only. In the archive, the root is the initial prototype,
`final/` is the intermediate seed guard, `guarded/` the 32-step experiment,
and `release/` the shipped rule.

## Reproduction

The audit covers 28 completed device jobs including rejected variants,
repeats, controls and IR capture: 2,456 launch configurations, 1,872,240
timed events and 222,850,160 element comparisons. The driver checks fresh
output including padding and guards against an ordered host reference.
Non-NaNs compare bitwise, NaNs by classification. Cases include IEEE data,
tails, empty and unit bounds, single work-items and 3D groups. The release
build passed 83 new contracts, 51 small staging contracts and 1,579 previous
checks. The audit requires lower per-configuration medians for active
pairs and reports non-winning rounds separately. It requires every active
interaction round to improve after the new pass is added and requires the
existing pass to remain beneficial with writeback on.

From this directory with Python 3.10+ and GNU coreutils:

```sh
work=$(mktemp -d)
tar xzf dfcs-evidence.tar.gz -C "$work"
(cd "$work/dfcs" && sha256sum -c --quiet content.sha256)
python3 audit.py "$work/dfcs" > "$work/audit.json"
cmp audit.json "$work/audit.json"
```

For new measurements, use the rebuilt SYCL backend on dfcs login10.
Keep the sibling validation directories in place. Create a fresh shared
output directory and set `repo` and `run` to absolute paths. Only the last
command in the example requests a DCU.

```sh
source /public/home/dtune/zzx/triton/env.sh
unset LD_PRELOAD
harness="$repo/docs/backend/sycl-validation/small-tile-store"
export PYTHONPATH="$repo/python:$repo/python/test/sycl"
export TRITON_CACHE_DIR="$run/cache"
/public/home/dtune/zzx/triton/bin/python-triton "$harness/contracts.py" "$run/contracts"
suite=extra
bash "$harness/compile-dfcs.sh" "$repo" "$run" "$suite"
sbatch --chdir="$run" --output="$run/%j.log" "$harness/measure-dfcs.sbatch" "$run" "$suite" 0
```

Repeat with order 1 on another node. Use `coverage` for the layout matrix,
`long`, `ablate` and `factors` for unroll/tiling and `staged` for input
staging. The optional fourth argument `repeat` on `extra` selects the longer
measurements. After order 0 finishes, run `bash "$harness/offline-isa-dfcs.sh" "$run" "$job"`
on login10 for the captured extra suite. The historical audit uses the
archived job IDs; new runs have their own manifests and event directories.
