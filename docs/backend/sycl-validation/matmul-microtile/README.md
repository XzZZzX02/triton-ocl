# Two-dimensional scalar register microtile

`sycl-matmul-microtile` is an opt-in pass (`matmul_microtile=True`, with
`matmul_register_tiling=True`). It changes a proven `1×4` tile to `2×2`
after accumulator initializer forwarding and before ordered unrolling and
LDS reuse. [CLBlast](https://arxiv.org/abs/1705.05249) reuses both operands
in a two-dimensional work-item tile; see its [work-item tile dimensions and
local loads](https://github.com/CNugteren/CLBlast/blob/e040b54eb94db94d22131658d96ccbe0711ec5aa/src/kernels/level3/xgemm_part1.opencl).
This pass keeps the existing scalar arithmetic on gfx906.

The IR proof requires a perfect, statically bounded distributed nest with
identity-layout scratch allocations for both f16 operands and the f32
accumulator. Each carried result must use exactly its own initial value and
matching `A[row,k] * B[k,col]` product, then store to its original cell.
The second row and column of the new tile are offset by half of their
respective extents, which covers the same cells once with the same number of
work-item tiles. The pass keeps four accumulators, each accumulator's K order,
the distributed point count and the allocated LDS bytes. Each K step goes
from five loads and five widening conversions to four of each. The match
uses dependence and address structure rather than model names or a list of
benchmark shapes. Odd row counts, insufficient parallel work, f32 inputs,
two-column tiles and other unproven loops fall back to the original IR.

The 49 IR checks cover rank two and rank three, init forwarding, accumulator
promotion, short and odd K, unequal dimensions, launch fallback, idempotence,
bad distribution depth, incorrect address offsets and an incorrect carry
product. The f32 and two-column controls generate byte-identical SYCL with
the pass enabled and disabled. The two-column control retains its launch
guard. Two offline `llc -mcpu=gfx906` pairs from labeled JIT LLVM show
20→16 and 22→18 static half-precision LDS reads, 96→92 and 111→110 VGPRs,
and no scratch spills. These are static instruction counts.

## dfcs measurements

Triton, the IR checks, AdaptiveCpp 25.10.0 host compilation with `generic`
SSCP, and offline ISA lowering ran on `login10`. Slurm ran the prepared
binaries on one gfx906 DCU per job. The harness checks both versions against
an ordered scalar reference before every round, including sentinel output
positions. It compares f32 bits and checks NaNs by classification. Timing
uses the same queue and buffers, alternates the first variant, and takes the
median of 63 device events per variant per round. Reported ratios are medians
of the five within-round median ratios.

| Job | Scope | Active timed launches | Median duration decrease across active launches |
| --- | --- | ---: | ---: |
| `23760340`, `f04r1n12` | 16-case pilot | 42 | 9.86% (3.07–13.96%) |
| `23762242`, `f11r2n06` | Same binaries, alternate node | 42 | 9.94% (2.80–13.83%) |
| `23762268`, `f04r1n12` | 34 shape/layout/option combinations | 170 | 9.75% (1.47–17.02%) |
| `23766347`, `g14r3n13` | 44 model-style layouts, 2 physical batch cases, 2 two-dot configurations | 34 | 7.64% (1.52–11.65%) |

Every one of the 286 active timed launches improved in all five rounds.
The fixtures include NN/NT/TN/TT, padding, negative and zero strides, input
broadcast, physical batch dimensions, masked tails, empty/unit bounds, IEEE
special inputs and multidimensional local ranges. The extended speed study
includes local products 48, 64, 128 and 256. The 34 timed equal-source
controls have near-zero median differences (absolute difference ≤0.42%);
separately compiled symbols and individual rounds can still time differently.
These are representative layouts, not coverage of all external models.

Direct paired ablations `23766531` and `23766544` run each existing pass
off/on at both microtiles on different nodes with opposite initial pair
order. Markers and checksums establish that the passes and the intended
microtiles actually differ. Each non-reuse row spans two shapes, NN/TT and
three launches per node; the double-dot reuse case spans three launches per
node. The table pools the observed context medians from the two jobs.

| Existing pass | `1×4` duration change | `2×2` duration change |
| --- | ---: | ---: |
| Cooperative load staging | −80.59% to −59.95% | −82.05% to −63.72% |
| Terminal store distribution | −38.81% to −17.27% | −40.63% to −20.97% |
| Ordered reduction unroll | −2.85% to −1.19% | −10.39% to −1.27% |
| Accumulator initializer forwarding | −0.59% to +0.77% | −0.66% to +0.43% |
| LDS reuse | 0.00% to +0.76% | −1.07% to −0.06% |

Staging, terminal stores and unroll improve every round in both schedules;
their gain need not have the same magnitude. Initializer forwarding remains
applicable but has mixed, sub-percent timing in this full-stack comparison.
LDS reuse reduces 6,144 to 4,096 bytes (two reused slots) for both schedules.
Its small timing effect is more favorable after retiling in this fixture;
it is not a general speedup claim for reuse. Register promotion and the
standalone tiling path both retain the microtile's gain in the extended
study. Work distribution and four-column tiling supply the opportunity;
two-column tiling and the nonmatching passes do not constitute active
interaction tests.

Across the six completed jobs: 614 launch configurations, 331,380 device
events and 739,201,508 value/guard comparisons. The earlier `23761203`
aborted during teardown of an unchanged two-column control with a heap
diagnostic; it does not establish a cause. `23764227` used the old emitter
and failed the two-dot case. The [local copy fix](../local-copy-2d/README.md)
replayed 196 sources and changed only the four two-dot variants that needed
the missing copy. The acceptance layout and reuse results use the fixed
emitter. Neither failed job is included in the totals.

## Reproduction

From the dfcs login node, source the project environment. Build `libtriton.so`
and `triton-sycl-translate` in the existing checkout, and use a fresh directory
for each suite. The `repo` below is the checkout path; `harness` is this
directory in the checkout. These steps compile and check IR without Slurm:

```sh
source /public/home/dtune/zzx/triton/env.sh
unset LD_PRELOAD
harness=$repo/docs/backend/sycl-validation/matmul-microtile
export PYTHONPATH=$repo/python:$repo/python/test/sycl
python-triton "$harness/contracts.py" "$run/ir-contracts"
for suite in pilot extended layouts interactions; do
  mkdir -p "$run/$suite"
  cp "$harness"/{prepare.py,prepare_layouts.py,prepare_interactions.py,paired_driver.cpp} "$run/$suite/"
  (cd "$repo" && sha256sum python/triton/_C/{libtriton.so,triton-sycl-translate}) \
    > "$run/$suite/build.sha256"
  bash "$harness/prepare-dfcs.sh" "$repo" "$run/$suite" "$suite" \
    "$run/extended/extended" "$run/layouts/layouts"
done
```

For device measurements, submit the prepared suite (set `suite` and use `0`
or `1` as the initial pair order):

```sh
sbatch --chdir="$run/$suite" --output="$run/$suite/%j.log" \
  "$harness/measure-dfcs.sbatch" "$run/$suite" "$suite" 0
```

[`dfcs-evidence.tar.gz`](dfcs-evidence.tar.gz) contains the compiler,
source and binary hash manifests, accounting, raw event files, selected
generated sources, JIT LLVM, offline ISA and logs. It contains no executables.
To recalculate [`audit.json`](audit.json) from the archive in an empty
directory, extract it and run:

```sh
python3 "$harness/audit.py" dfcs \
  pilot:23760340 pilot:23762242 extended:23762268 layouts:23766347 \
  interactions:23766531 interactions:23766544 | diff -u "$harness/audit.json" -
```
