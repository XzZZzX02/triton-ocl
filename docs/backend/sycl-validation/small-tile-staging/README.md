# Cooperative staging for a small matrix input on gfx906

`sycl-small-tile-staging` distributes a previously serial masked copy to
local memory. Enable `small_tile_staging=True` in the SYCL options. The
default is off and the option participates in the cache key. With current
Triton dots, use `distribute_work=True`, `register_accumulator=True` and
`accumulator_init_forwarding=True`. Standalone register tiling can also
produce a suitable reduction.

[Chen et al., TVM, OSDI 2018](https://arxiv.org/pdf/1802.04799), pp. 5–6,
Figure 7, motivates sharing a tile fetched by cooperating threads. The
paper's device and measurements differ from this experiment. We derived
the following schedule from SYCL IR and tested it on dfcs gfx906 DCUs.

## Selection and safety

The pass runs after register tiling and initializer forwarding, before
microtiling and ordered unrolling. It recognizes a single distributed
matrix product with one or four f32 carries, plus an optional batch axis.
Each lane must start with a constant, update the correct carry and store
to its own output. A separate output fill or readback prevents staging.
The check looks at SSA values, index maps, extents and users. An
initializer marker alone cannot authorize it.

One input must have 64–255 elements, enough to fill a gfx906 wave and below
the existing cooperative staging threshold. Both the other input and the
output must have at least 256 elements, enough for a wave of four-output
tiles. Batch dimensions count inside a work-group. Grid dimensions do not.
Inputs can be in either order of size and can pass through a local
permutation. The proof requires a complete static copy, a single masked
f16 or f32 external load with constant fallback, a fresh local allocation,
unique normalized stores and group-uniform captures. It rejects prior
external writes, unsafe attributes, aliases and extra memory effects.

The pass changes only the proven copy's store dialect and distribution
attributes. The emitter retains the predicate, address arithmetic and
phase synchronization. A second global distribution pass would clear
existing work ownership on promoted reductions. The new pass leaves those
loops alone. It introduces no MFMA path or change to floating-point order.

## Measurements

On 2026-12-15, 586 active paired launch configurations improved in every
round. The median duration reduction was **30.39%**, with per-configuration
medians ranging from 5.18% to 54.77%. Each number compares device events
on one queue. Take each variant's median in a round, divide the enabled
time by the disabled time, then take the median across rounds. Count each
node and launch separately. This measures individual kernels.

| Suite | Completed jobs | Active timed pairs | Median reduction by job |
| --- | --- | ---: | --- |
| Pilot | 23787680, 23788902 | 24 | 39.01%, 39.04% |
| Extended | 23788905 | 20 | 26.23% |
| 44 representative layouts | 23789303 | 132 | 40.78% |
| Additional shapes, physical batches and disabled large staging | 23791322, 23791325 | 250 | 27.62%, 27.76% |
| Final tests including standalone tiling and f32 | 23791596, 23791582 | 160 | 23.50%, 23.49% |

The 112 equal-source controls had a median change of zero, with individual
medians between −1.40% and +1.47%. Another 160 pairs represent withdrawn
opportunities and are excluded. The layout set includes NN, NT, TN, TT,
padding, reversed strides and broadcasts. Sizes outside the measured
domain and arbitrary external models remain unverified.

Paired timing uses five rounds of 63 events per variant. Four-way timing
uses six rounds of 80 events per variant. The driver interleaves calls
and checks a fresh output against an ordered host reference in every
round. It checks padding and guard cells, compares non-NaNs bitwise and
compares NaNs by classification. Tests include tail and full bounds,
IEEE data, multidimensional groups, and selected empty, unit and single
work-item launches. Across all 16 completed benchmark jobs, including withdrawn
variants and controls, the audit checks 1,658 launch configurations,
1,254,780 timed events and 475,418,652 output comparisons.

Offline gfx906 lowering of the pilot device IR reduced static global load
instructions from 17 to 2 for NN f16 and 9 to 2 for TT f16. Both retained
73 VGPRs and used zero scratch, with no MFMA. The 8×8×8 f32 ISA sample
belongs to the withdrawn broad rule.

## Interaction checks

The driver interleaves four variants on one queue. For each axis, variant
0 disables both passes, 1 enables the existing pass, 2 enables small
staging, and 3 enables both. The table gives median reductions from
enabling the existing pass in each context. Both transformations actually
match. All four marginal comparisons improved in every round across the
120 configurations below.

| Existing pass | Configurations | Small staging off | Small staging on |
| --- | ---: | ---: | ---: |
| Large cooperative staging | 12 | 57.70% | 69.70% |
| Four-column register tiling | 12 | 15.10% | 21.13% |
| Two-dimensional microtile | 24 | 3.53% | 5.72% |
| Ordered unroll | 36 | 3.97% | 5.53% |
| Terminal store distribution | 36 | 28.57% | 38.16% |

Initialization is a **dependency**. In the broad prototype, staging
interfered with local reuse in double dots and with initializer forwarding
on small outputs. Requiring asymmetric inputs and ample output work still
left reversals. For example, on 64×8×16 NN at 96 groups of 64, enabling
forwarding changed from −0.18% to +0.24% duration on both nodes. Jobs
23789358/23789362, 23790451/23790509 and 23791478/23791482 retain the
earlier measurements. The audit excludes changed four-way comparisons.

Jobs 23791561 and 23791562 reran the ten affected shape/layout contexts
and added four new ones. Without a constant seed, 0 and 2 now produce
identical MEMIR and SYCL. Across 84 timed configurations, staging on top
of forwarding (3/1) improved every round, median 21.72%. The combination
compared with both off (3/2) improved every round, median 21.44%.
This comparison includes both changes. It cannot isolate the cost of
forwarding with staging active. Equal-source controls (2/0) varied from
−1.99% to +1.55% with median zero. The double-dot and two-column cases
are fallbacks. No retained pair actually reduces LDS allocation through
reuse, so these results do not establish independence with active storage
reuse or arbitrary other combinations.

Job 23791578 aborted in a host allocator call from the AdaptiveCpp DAG
builder. It was executing a fallback with initializer forwarding off,
96 groups of 256, where both sources are identical. Its partial results
are excluded. Job 23791596 reran the same binaries on the same node
successfully. Job 23791600 also passed 12 standalone repetitions with
alternating order and separate application databases. The original error
remains unexplained. The archive retains the log and partial events.

## Protecting real LDS reuse in single-dot kernels

A single dot can also recycle a local buffer. The additional
[residual kernel](residual.py) reads a residual after finishing the dot,
then subtracts the product. Its residual has the same type as the larger
operand. The two uses lie in disjoint phases, so the allocator saves 1,024
or 4,096 bytes per work-group. Four shapes in both NN and TT exercise
both operand orientations.

Jobs 23791743 and 23791744 tested the first committed version. All 48
timed configurations benefited from small staging, but the timing effect
of the existing reuse pass changed. On 8×128×8 TT at 96 groups of 64,
reuse saved 2.32% and 1.95% on the two nodes without staging. With staging
its effect was approximately zero on both nodes. A timing benefit from
reuse could no longer be counted on despite the same LDS savings.

The follow-up checks the first and last phase using each static local
allocation. For equal types, any disjoint pair leaves staging disabled
regardless of the reuse option. Intervals meeting in a shared phase
overlap. This conservative policy can forgo a staging win, including
when reuse is disabled. It avoids relying on a model, a specific
epilogue or an allocator marker.

Jobs 23791774 and 23791779 reran the same workload after this change.
All 32 variants match their original unstaged MEMIR and SYCL byte for
byte, including the storage savings with reuse on. The 48 timed
comparisons with reuse enabled had a median change of 0.00%. The same
equal-source 8×32×8 TT control at 96 groups of 128 varied from −8.35%
to +12.46% across nodes. These separately named kernels give no reliable
estimate of a small timing difference. The fallback guarantee is based
on generated code identity. The four additional jobs checked 128 launch
configurations and 184,320 events in total.

A clean compiler cache reproduced the 522 MEMIR and SYCL variants of
all nine prior suites, with all 1,314 recorded hashes matching.
All 51 updated IR contracts and 1,579 old regressions passed. The
[supplement](residual-evidence.tar.gz) includes the original generator,
the residual runs, the guarded build and the replay hashes. See
[audit_residual.json](audit_residual.json) for per-configuration results.

## Checking the equal-source timing outlier

Jobs 23791806 and 23791807 reran the 8×32×8 TT control on the same
two nodes. Each job measured both initial orders, with 12 rounds of 256
events per variant and order. With reuse enabled the four staging
comparisons changed by +0.49%, 0.00%, −3.96% and 0.00%. The large,
opposite changes from the first run did not recur.

On `login10`, [equal_isa.py](equal_isa.py) lowered each kernel's
device LLVM dump with `llc -mcpu=gfx906` and compared hashes of the
3,368-byte object code sections. With reuse fixed, both staging choices
produced identical instruction bytes across both nodes. Changing reuse
changed the hash. This is evidence about offline lowering of the captured
LLVM. The source of the timing fluctuations is unresolved.

## Reproduction

The [archive](dfcs-evidence.tar.gz) contains text artifacts only. The
top level records the broad trial, `final/` the intermediate gate and
`checked/` the gate at `012826ff`. The two earlier patches against `793d2cd2`
and their generators live under `history/`. Each gate used its own
compiler cache. The initial committed build passed 47 new IR checks and 1,579 existing
checks. It regenerated all 412 previously compiled variants. MEMIR and
SYCL hashes match 206 disabled sources, 119 retained optimized sources,
and 87 fallbacks to the corresponding disabled source. Historical speedups
only count for identical complete comparisons, including the paired header.
The last two suites compiled and ran that gate directly.

Run the following in an empty directory using Python 3.10 or newer with
`harness` pointing to this directory.

```bash
tar -xzf "$harness/dfcs-evidence.tar.gz"
python3 "$harness/audit.py" dfcs > audit.json
cmp audit.json "$harness/audit.json"
tar -xzf "$harness/residual-evidence.tar.gz"
python3 "$harness/audit_residual.py" dfcs residual-results > audit_residual.json
cmp audit_residual.json "$harness/audit_residual.json"
tar -xzf "$harness/equal-evidence.tar.gz"
python3 "$harness/audit_equal.py" equal
```

To reproduce the ISA checks, run
`"$base/bin/python-triton" "$harness/equal_isa.py" 23791806 23791807`
inside the extracted `equal` directory on the login host with the project
environment loaded. The [archive](equal-evidence.tar.gz) includes the
original LLVM and timing events.

On dfcs `login10`, use the project environment with a rebuilt libtriton
and SYCL translator. Set `repo` to the checkout and `run` to a new absolute
scratch directory. The generator imports the adjacent microtile and LDS
pairing harnesses. The nine initial suites are listed in [audit.py](audit.py). Use
`suite=residual` for the extra reuse experiment.

```bash
base=/public/home/dtune/zzx/triton
source "$base/env.sh"
unset LD_PRELOAD
harness="$repo/docs/backend/sycl-validation/small-tile-staging"
mkdir -p "$run"
export TRITON_CACHE_DIR="$run/cache"
export PYTHONPATH="$repo/python:$repo/python/test/sycl"
"$base/bin/python-triton" "$harness/contracts.py" "$run/contracts"
suite=confirm
bash "$harness/compile-dfcs.sh" "$repo" "$run" "$suite"
```

Only device execution uses Slurm. Repeat with flip 1 on another node.
The pilot with flip 0 also collects JIT LLVM. Run
`bash "$harness/offline-isa-dfcs.sh" "$run" "$job"` on the login node
after that job completes. The archived f32 pilot is withdrawn, so the
shipping build should produce identical code for its two variants.

```bash
sbatch --chdir="$run" --output="$run/%j.log" \
  "$harness/measure-dfcs.sbatch" "$run" "$suite" 0
```
