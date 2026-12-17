# SYCL Semantic and Optimization Work

Objective started 2026-10-27. The floating-point target is IEEE behavior for
the types and operations supported by this backend. Do not expand an exhaustive
dtype-conversion matrix. gfx906 has no MFMA path in this backend; matrix
optimization is dedicated scalar/vector register tiling.

## Acceptance Criteria

1. Preserve IEEE-visible results for supported inputs: signed zero, infinities,
   NaNs by classification where payloads are unspecified, subnormals, overflow,
   and rounding. Do not introduce implicit fast math or reassociation.
2. Keep fixed tests for reduction operations and axes, boundary masks, dynamic
   shapes, pointer/layout families, grid sizes, local ranges, negative paths,
   and regressions. Current model-like layout suite covers 44 strided, batched,
   transposed, padded, reversed, and broadcast cases; it is representative, not
   a claim of exhaustive coverage of every external model.
3. Implement optimizer decisions as named, independently configurable pipeline
   passes with cache-keyed options, a legality fallback, and evidence-based
   profitability rules. Do not match workload names or benchmark shape lists.
4. For gfx906, measure scalar/vector tiling across layouts, aspect ratios and
   reduction lengths. Do not add an MFMA lowering. Keep a transform disabled or
   guarded when its measured class is unstable or regresses.
5. For each pass, record correctness, robustness, generated-code cost, device
   timing, useful ablations, and interactions with passes that actually match
   the workload. Commit the completed pass and its reproducible evidence before
   moving to the next independent optimization.
6. Use primary compiler-project or paper sources to motivate new candidates;
   remeasure them on gfx906 rather than transferring another target's schedule.
7. On dfcs, build and check IR and offline ISA on `login10`. Submit Slurm
   jobs only for tests and benchmarks that execute on a DCU.

## Current Evidence

- Existing stages include work distribution, group reduction, local-memory
  reuse, elementwise fusion, register accumulator promotion, four-output
  register tiling, and ordered reduction unrolling.
- Vector copies and group reduction are opt-in after limited or negative
  profitability evidence. Reduction unrolling is opt-in. Tiling is opt-in and
  requires two f16 inputs widened to f32 accumulation; f32 requests fall back
  to the original source.
- The 2026-10-29 gfx906 study found f16 tiling gains across initial, held-out,
  and final device matrices. A short tiled reduction combined poorly with
  factor-four unrolling, so the unroll pass skips tiled static trip counts
  below 32. The raw measurements and contracts are in
  `sycl-validation/next/`.
- The full optimization objective remains active. Existing correctness and
  interaction evidence does not establish non-regression for all models or
  every combination of passes.
- Integer LICM was rejected after device timing and removed from production;
  f282d464 records the measured source and negative experiment.
- The accumulator initializer forwarding pass has complete-domain legality,
  an explicit 128-element minimum work gate, bitwise IEEE tests, measured
  tiling/unroll combinations, and paired boundary/fallback experiments. It
  remains opt-in; see sycl-accumulator-init-report.md.
- The 2026-11-06 two-column iteration is accepted as an opt-in extension to
  the existing tiling pass, with the mandatory late
  `sycl-two-column-launch-guard` pass. It preserves four-column decisions and
  selects the narrower schedule only for actual local-product=64; other local
  ranges use a separately compiled untiled alternative. The final 37-job
  gfx906 audit covers 2,555 structural checks, 44 representative layouts,
  902 runtime records and 26,970 device-event samples. All 177 paired rounds
  in 59 active contexts improve. Fallback LLVM equality and the measured
  SSA-enabling exception are reported separately, including small timing
  losses on equal-code controls; see sycl-two-column-tiling-report.md.
- The opt-in `sycl-matmul-microtile` pass reshapes a proven four-output
  `1×4` tile to `2×2`, reducing loads and widenings per K step while
  preserving ordered carries and parallel work. All 286 active timed
  configurations improved across four completed dfcs jobs. Two further
  jobs verify active interaction with staging, terminal stores, unroll,
  initializer forwarding and real LDS reuse. See the [pass evidence](
  sycl-validation/matmul-microtile/README.md) for the measured scope and
  the unchanged fallbacks.
- Exact half widening is an opt-in MEMIR pass for copy-only kernels that
  read a cooperatively staged f16 allocation and write f32 through a
  distributed terminal phase. Two dfcs nodes give a 1.80% pooled median
  reduction over 80 active timed launches. Earlier broad gates regressed
  in serial copies and interacted with ordered unroll. The narrowed pass
  leaves all 24 dot controls byte-identical. See the [paired evidence](
  sycl-validation/exact-half-widening/README.md).
- The gfx906 LDS read pairing trial is withdrawn. Its 238 active timed
  configurations improve in every round, with a pooled median duration
  reduction of 4.34%. A four-way test on two dfcs nodes shows that pairing
  reverses the benefit of accumulator initializer forwarding in an active
  context. Exact widening of packed lanes and grouping the loads still
  interfere with forwarding. See the [rejection evidence](
  sycl-validation/lds-read-pairing/README.md) for the patch, device results
  and restored baseline proof.

- The opt-in `sycl-small-tile-staging` pass distributes masked copies of
  one small matrix operand after proving constant register seeds and a
  complete asymmetric product. Across 586 active paired configurations,
  every round improved and median duration fell 30.39%. Five existing
  passes retained their benefit in 120 four-way configurations. The
  current frontend relies on initializer forwarding to supply the seed.
  The [measurements](sycl-validation/small-tile-staging/README.md) include
  the earlier reversals, 84 conditional comparisons and an unreproduced
  host allocator failure on a fallback. A follow-up residual test identified
  an interaction with real LDS reuse. Staging now skips equal-typed local
  buffers with disjoint lifetimes. The guard preserves all 522 earlier
  variants and the original reuse decisions on the additional workloads.
- The opt-in `sycl-small-tile-store` pass distributes a masked f32
  writeback of 128–255 elements after a constant-seeded, widened f16
  reduction with at least 64 updates and no preceding serial external
  reads. All 326 active timed pairs had lower median duration (9.79%
  median reduction), with one case effectively tied on longer repeats.
  Ordered unroll and two-column tiling retained their benefits in 112
  active comparisons. Input staging and initializer forwarding are
  prerequisites on the tested frontend. The [report](
  sycl-validation/small-tile-store/README.md) includes the 44 layouts,
  failed broader rules, controls and independent replay instructions.
- The opt-in `sycl-short-copy-distribution` pass assigns both stages of
  proven masked f16/f32 copies of 64–255 elements to a work-group of at
  least 32 work-items. Smaller groups retain the original kernel. All 400
  active regular timings improved (57.32% median reduction); 759 of 760
  active pairs improved including launch boundaries and sparse repeats.
  Matrix IR and SYCL were unchanged across 44 layouts and three shapes.
  The [report](sycl-validation/short-copy/README.md) includes alias checks,
  negative results, independent controls and two excluded runtime aborts.
- The opt-in `sycl-strided-copy-distribution` pass extends this domain
  to runtime output strides. It proves injectivity with an overflow-safe
  span and GCD test at launch. Unknown layouts and small groups keep the
  serial kernel. Across 800 active dfcs pairs, 789 improved, four tied and
  seven slowed (44.09% median duration reduction). Repeated measurements
  favored the pass for all 336 distinct active launch labels. The three
  fallback classes had median ratio 1.00. Four-way replay preserved all
  40 static matches, and 132 matrix pairs kept identical MEMIR and SYCL.
  The [report](sycl-validation/stride-copy/README.md) records the 97,740
  host checks, timing outliers and order-balanced repeats.
- The opt-in `sycl-matmul-thin-tile` pass forms 2×2 register tiles from
  distributed scalar f16 dots with f32 accumulators outside the column
  tiler's domain. It checks whole waves and equal work per lane at launch
  and skips functions with potential local buffer reuse. All 410 active
  dfcs pairs improved (24.92% median duration reduction). The 246 launch
  fallbacks and 216 static misses each had zero median change. Existing
  optimizations retained positive marginal gains in 86 joint comparisons,
  though ordered unrolling gained less. The [report](
  sycl-validation/thin-tile/README.md) covers two 44-layout sweeps, the
  rejected schedules, 3,681 checks and reproducible device evidence.

## Next Work

Audit remaining memory, mask, pointer, and dynamic-shape limits against actual
compiler IR and representative Triton programs. Then choose one research-backed
pass at a time, with legality and profitability tested separately. For each
candidate, compare baseline, pass-alone, useful combinations, order variants,
and all-on schedules; preserve source hashes and failed experiments. Avoid
claiming pass independence when the transformations do not both match the
tested program.

The 2026-11-08 LDS bank-padding candidate is rejected and withdrawn from the
production build/pipeline. Its three gfx906 jobs completed correctly, but no
stable general benefit emerged and the small full-stack/local=128 context
regressed in all three rounds. Exact sources, 216 device configurations, 6,696
event samples, CPU/structural evidence and the storage-coloring revision are
preserved in sycl-validation/lds-bank-padding/. See sycl-lds-bank-padding-report.md.

The expanded rank-three f32 CPU check also exposed implicit downstream FMA
contraction on the disabled baseline. The mandatory sycl-fp-contract-guard
repair now passes 409 new plus 2,555 preceding structural checks and seven
completed gfx906 jobs, including real NN/NT/TN/TT frontend dots. Exact-product
type/range proofs retain all 44 measured f16 layout-schedule hashes. Native f64
separate rounding costs about 34.81% versus its incorrect fused baseline; that
correctness cost is disclosed, not presented as a performance gain.
See sycl-fp-contract-report.md. Future performance comparisons must use the
corrected arithmetic as the baseline.
Further LDS layout work requires an instruction-aware model and its own
correctness/profitability cycle, rather than transferring the rejected rule.

Work-group uniform phase specialization was withdrawn after a two-node dfcs
experiment. The second job did not reproduce the 19–25% pilot gain, and an
active retest case regressed in all five rounds. See
[uniform-phase evidence](sycl-validation/uniform-phase/README.md) for exact
sources, JIT LLVM and all 73,320 device events.

The 8x16x16 f16 tiling regression is handled by the output-parallelism gate:
require at least 64 distributed output points after the four-column tile.
The follow-up reruns small and active layouts plus initializer/unroll
combinations; see sycl-tiling-wave-report.md. Broader model coverage and
additional pass interactions remain open.
