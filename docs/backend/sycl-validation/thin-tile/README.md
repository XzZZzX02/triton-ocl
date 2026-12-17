# Register tiles for thin matrix products on gfx906

The opt-in `sycl-matmul-thin-tile` pass forms four f32 accumulators directly
from one distributed f16 dot recurrence. It lowered median device duration
by **24.92%** across 410 active comparisons on dfcs. All 2,652 paired rounds
favored the tile. The two fallback populations had median ratio 1.00.
These are kernel event measurements, not end-to-end application timings.

Set `matmul_thin_tile=True` with `distribute_work=True` and
`register_accumulator=True` for the tested frontend. The default is off.
The option participates in the backend cache key. The pass runs just after
the existing [microtile](../matmul-microtile/README.md) and before ordered
unrolling. It does not require the column tiler or the microtile option.

## Why this schedule

[Tensile's ThreadTile](https://github.com/ROCm/Tensile/blob/develop/Tensile/Common.py#L1096-L1100)
and [CLBlast](https://arxiv.org/abs/1705.05249) describe work per thread
in both output dimensions. See CLBlast's [MWI, NWI and private operand loads](
https://github.com/CNugteren/CLBlast/blob/e040b54eb94db94d22131658d96ccbe0711ec5aa/src/kernels/level3/xgemm_part1.opencl).
Here each work-item updates the Cartesian product of rows `r, r+M/2` and
columns `c, c+N/2`. Each K step for four outputs needs two A and two B
loads and widenings instead of eight independent loads and widenings.
K order, arithmetic attributes and initial values are preserved. No MFMA,
split K or reassociation is introduced.

This trades parallelism for data reuse. The existing microtile reshapes
four outputs already owned by a work-item. Starting from a scalar recurrence
instead reduces the distributed point count by four. Three checks protect
schedules where that trade can hurt:

1. Prove a distributed, normalized rank-two or rank-three nest, one private
   f32 carry, matching initial value, exact loads, multiply, add and store,
   and three distinct, static identity-layout scratch allocations. The
   allocations must be shared, the entry uncalled and the body completely
   accounted for. Reject conflicting two-column and short-copy dispatch.
2. Require even M and N outside the existing column domain (`M < 8 || N < 16`),
   K ≥ 32 to retain ordered unroll eligibility, and a positive multiple of
   64 points `P = physical_batches * M * N / 4`. Skip functions with disjoint
   lifetimes of equal-typed local buffers, even when reuse is disabled.
   This uses the same conservative interval test as cooperative staging.
3. At launch require `G % 64 == 0 && P % G == 0` for the validated local
   product `G = x*y*z`. The emitter verifies both remainders, their common
   SSA value, the metadata and each dimension before dispatching from
   both host wrappers. Separate template instantiations isolate register
   allocation. An unsuitable launch uses a clone of the original scalar
   nest, still eligible for later passes. A static miss leaves IR unchanged.

These checks depend on the IR and launch geometry. There is no model,
layout name or benchmark shape lookup.

## Device evidence, 2026-12-15 and 2026-12-17

Frontend generation, IR checks, AdaptiveCpp 25.10.0 generic SSCP compilation
and offline lowering ran on dfcs `login10`. Slurm ran prepared executables
using one gfx906 DCU per job. The [audit](audit.json) maps job IDs to nodes.
Two-job sets use distinct nodes and changed starting order. The two layout
sweeps each used one job; the tall sweep finished on December 17.

| Suite | Jobs | Active pairs | Median duration decrease |
| --- | --- | ---: | ---: |
| Pilot | 23793174, 23793176 | 36 | 24.51% |
| Held shapes, transposes, physical batch, options | 23793209, 23793213 | 92 | 25.48% |
| Layouts, M×N×K = 4×64×32 | 23793240 | 44 | 21.97% |
| Layouts, 64×8×64 | 23868986 | 66 | 30.82% |
| Other passes on/off | 23793185, 23793190 | 80 | 21.00% |
| Longer repeats | 23793216, 23793219 | 32 | 24.47% |
| Unroll factors | 23793273, 23793278 | 60 | 27.40% |
| Total | | 410 | 24.92% |

A pair fixes job, program, launch and companion options. For each round
divide the median enabled duration by the median disabled duration. Take
the median across rounds per pair, then across pairs. The 410 reductions
ranged from 4.27% to 35.10%. Within the held suite, enabling the tile with
only distribution and register promotion improved 10/10 pairs (median
5.69%). No host dispatch, compilation, transfers or warmups enter the event
durations. Regular runs used 6 rounds of 80 timed events per variant;
long repeats used 12 of 128. Each timed round discarded 16 warmups per
variant and interleaved variants. IEEE stress launches only check correctness.

The two layout suites use all 44 identifiers from
[model_layout_semantics.py](../../../../python/test/sycl/model_layout_semantics.py):
22 f16 candidates and 22 f32 controls per shape. With one physical batch,
some 2D and 3D labels yield identical source. Each suite has 36 distinct
baseline SYCL hashes and 18 distinct tiled hashes. Tests cover NN/NT/TN/TT,
padding, reversed and broadcast strides, plus separate two-batch cases in
the held suite. Repeats and labels are not independent models.

Before timing each variant in every round, the driver fills the output
with a sentinel, runs the kernel and compares every position (including
padding and guard elements) against a scalar reference with a separately
rounded product in K order. It compares f32 bits except for NaN payloads,
where it checks classification. Tests include masked tails, unit and empty
bounds, signed zero, subnormals, infinities, NaNs and 3D work-groups.
The accepted runs account for 1,108 configurations, 313,277,536 output
checks and 989,184 timed events. An additional 240 diagnostic configurations
are kept separate.

## Interaction with existing passes

Four-way binaries run 0 = neither, 1 = existing only, 2 = thin tile only,
3 = both, holding the rest of the options fixed. Check that the existing
pass actually changes IR or allocation. The table gives its marginal
duration reduction from 1/0 and 3/2. The main table counts the complementary
comparisons 2/0 and 3/1.

| Existing pass | Pairs | Before | With thin tiles |
| --- | ---: | ---: | ---: |
| Initializer forwarding | 16 | 6.87% | 8.59% |
| Cooperative load staging | 8 | 74.99% | 79.03% |
| Small tile staging | 8 | 21.87% | 25.94% |
| Terminal store distribution | 8 | 19.45% | 21.44% |
| Ordered unroll ×2 | 10 | 3.60% | 0.72% |
| Ordered unroll ×4 | 26 | 5.80% | 1.98% |
| Ordered unroll ×8 | 10 | 7.16% | 2.17% |

All 86 comparisons improved in every round with the tile present.
Initializer forwarding improved 9/16 before tiling. Unrolling still helped
but its incremental benefit shrank at every tested factor. These passes
interact; the measurements do not establish additivity. Options which
did not match the same IR have no marginal performance claim.

Two negative results informed the final eligibility rules:

- Without a launch check (23793056, 23793058), all 16 comparisons at 256
  work-items slowed down, by 29.88% at the median and up to 45.98%.
  The conservative rule also declines partial waves, including 48 work-items
  where the pilot improved.
- With only the launch check, the two-dot `4×64×32 TT` full-grid 64-lane
  case showed a small repeatable reversal. Local reuse ratios went from
  0.9963–0.9975 without tiling to 1.0031–1.0037 with tiling across the
  initial and longer comparisons. The final lifetime gate preserves the
  original schedule for both reuse fixtures (23793266, 23793268).
  IR and SYCL are identical for 0/2 and 1/3; reuse still cuts LDS from
  10,752 to 6,400 bytes. The earlier reuse rows are diagnostic only.

Launch fallback (246 pairs) and static misses (216 pairs) each had zero
median change. One store control at 128 work-items showed ratios 1.11504
and 1.01396 in job 23793185, then 1.00294 and 1.00164 in 23793190. Longer
repeats (23793296, 23793302) gave 1.00058, 1.00000, 1.00346 and 0.99430.
All observations are included. Equal code does not imply identical timing.

## Structural and instruction checks

[contracts.py](contracts.py) adds 176 checks including static cutoffs,
illegal addresses and carries, idempotence, pass order, stale launch
metadata and malformed predicates. It separately checks eight cache keys
and the disabled default. The final compiler passed these and 3,505 prior
checks. For pilot, held, layouts and cross, the final compiler regenerated
all 88 programs. Source hashes (including MEMIR, SYCL, header and driver)
matched the launch-guard build for 86. The two changed programs are the
remeasured reuse cases above.

The two offline runs use LLVM dumped by the AdaptiveCpp JIT during
23793174 and 23793296. For eight fallback pairs, `llc -mcpu=gfx906 -O2`
emits identical instruction bodies including operands after comments are
removed. All 24 inspected kernels have zero private segment bytes and no
MFMA. The four active pairs use 77→93, 77→95, 76→95 and 80→93 VGPRs.
Static conversion counts grow from 8 to 16 per kernel body: a work-item
now accumulates four outputs. The saving is per output, not in static
code size. This is offline ISA evidence, not a hardware counter trace.

## Reproduce

From this directory with Python 3.10+ and GNU coreutils:

~~~sh
work=$(mktemp -d)
tar xzf dfcs-evidence.tar.gz -C "$work"
(cd "$work/dfcs" && sha256sum -c --quiet content.sha256)
python3 audit.py "$work/dfcs" > "$work/audit.json"
cmp audit.json "$work/audit.json"
~~~

The [archive](dfcs-evidence.tar.gz) contains text evidence and checksums,
not executables. The auditor expects the recorded job IDs. The root pilot
is the ungated v2, `guard/` is v3, and `final/` is v4. The three patches
under `history/` each apply separately to `59e38c5676a7fa0e4c13aec37561da10fe198bd2`.
That directory also records earlier harness revisions, the final harness
hashes and the layout identifiers. To compare the final checkout on Linux:

~~~sh
sha256sum -c "$work/dfcs/history/harness.sha256"
(cd "$(git rev-parse --show-toplevel)" && sha256sum -c "$work/dfcs/v4.sha256")
~~~

To generate a new run, set `repo` to an absolute checkout with the backend
built on login10 and `run` to a fresh absolute directory. Keep the sibling
validation harnesses. On login10:

~~~sh
base=/public/home/dtune/zzx/triton
source "$base/env.sh"
unset LD_PRELOAD
harness="$repo/docs/backend/sycl-validation/thin-tile"
export PYTHONPATH="$repo/python:$repo/python/test/sycl"
export TRITON_CACHE_DIR="$run/cache"
mkdir -p "$run"
"$base/bin/python-triton" "$harness/contracts.py" "$run/proofs"
for suite in pilot held layouts tall cross factors reuse; do
  bash "$harness/compile-dfcs.sh" "$repo" "$run" "$suite"
done
~~~

Only DCU execution uses Slurm. Example for the pilot:

~~~sh
sbatch --chdir="$run" --output="$run/%j.log" "$harness/measure-dfcs.sbatch" "$run" pilot 0 all
~~~

Use starting orders 0 and 1 on different nodes, except for `layouts` and
`tall` (0 only). Also run `cross` with subsets `repeat` and `fallback`.
For the pilot and cross fallback jobs with starting order 0, set `job` to
the completed job ID and lower the dumped IR **on login10**:

~~~sh
bash "$harness/offline-isa-dfcs.sh" "$run" "$job"
~~~
