# gfx906 LDS read pairing experiment

The LDS read pairing candidate is withdrawn. It reduced device duration in
all 238 timed configurations where it matched, but repeatedly erased or
reversed the benefit of accumulator initializer forwarding. The production
pipeline is restored to the
[`ac24816c` baseline](https://github.com/XzZZzX02/triton-ocl/commit/ac24816caba8be2a28b12121aa64d17c04d74319).
[experiment.patch](experiment.patch) preserves the candidate for replay.

## Transformation and correctness

The opt-in `sycl-lds-read-pairing` MEMIR pass ran after local memory reuse
and the numeric guards. It replaced two scalar half reads from one LDS row
with a two-lane vector load and two extracts. The two reads had to address
consecutive K lanes starting at an even index in a full, statically bounded
ordered unroll. The allocation had to be a static, identity-layout shared
allocation proven read-only in the distributed compute phase. Bounds checks
covered the row and both K lanes. External views, writes in the phase,
barriers and nested control flow prevented the rewrite. Each extracted half
still fed its original conversion; the floating-point operations, carry
order and storage size were unchanged. The option participated in the cache
key. The matcher used these IR conditions across layouts.

[CLBlast](https://arxiv.org/abs/1705.05249) uses vector width and local
memory tiling as tunable GEMM parameters. LLVM's
[AMDGPU load/store optimizer](https://github.com/llvm/llvm-project/blob/llvmorg-19.1.7/llvm/lib/Target/AMDGPU/SILoadStoreOptimizer.cpp)
combines compatible LDS operations after lowering to machine instructions.
Here the proof uses the higher-level row and loop bounds to form one
32-bit read from two adjacent halves. The scalar/vector tiling and all
floating-point arithmetic remain on the gfx906 non-MFMA path.

All 55 new IR contracts and 1,579 prior contracts passed on `login10`.
The new tests cover factors 2/4/8, scalar/1×4/2×2 tiling, static batches,
idempotence, out-of-bounds and aliasing negatives, and source equality when
the pass cannot match. The device suites cover NN/NT/TN/TT, physical
batches, padded and negative strides, broadcast, masks, and two-dot reuse.
Each round checks outputs and guard values against a reference, comparing
bits except that expected NaNs match by classification. Timing includes
local products of 48, 64, 128 and 256; correctness includes 3D, tail,
single-element and empty launches. The layouts are representative.

For job `23779424`, offline `llc -mcpu=gfx906` on `login10` reduced static
LDS read counts from 17 to 13 and 21 to 19 for the `16×32×32 NN` 2×2 and
1×4 tiles, from 19 to 15 for the `32×64×64 TT` 2×2 tile, and from 24 to
22 for the `8×16×32 NN` untiled case. `ds_read_b32` replaced pairs of
`ds_read_u16`. VGPR and SGPR counts were identical within each pair;
scratch and MFMA counts were zero. These counts establish the instruction
change and do not predict the interaction with forwarding.

## Device timing and interaction

Each pair runs on one queue with alternating launch order. The statistic
per configuration is the median of five ratios, each formed from two
within-round medians of 63 device events. Across all four timing jobs,
every round improved in each of the 238 configurations that paired
reads. Equal-source controls are reported separately in [audit.json](audit.json).

| dfcs job and node | Suite | Active timed configurations | Median duration change | Range |
| --- | --- | ---: | ---: | ---: |
| `23779423` / `f04r1n12` | Pilot | 36 | −3.36% | −4.77% to −1.47% |
| `23779424` / `f11r2n06` | Pilot | 36 | −3.36% | −4.77% to −1.48% |
| `23780652` / `f13r4n00` | Extended | 115 | −4.60% | −6.97% to −0.59% |
| `23780683` / `f04r1n12` | Layouts | 51 | −4.20% | −5.53% to −1.20% |
| Pooled | | 238 | −4.34% | −6.97% to −0.59% |

Direct ablations in `23781789` and `23781790` show that microtiling,
ordered unroll, cooperative staging and terminal store distribution still
reduce duration in every tested round at both pairing settings. Unroll
also makes the candidate eligible. Real LDS allocation reuse continues to
reduce allocated storage; its timing differences are small. The separate
initializer forwarding pairs show a change in effect, so the follow-up
compiled all four `forwarding × pairing` combinations into the same binary
per case. The driver interleaves them on the same queue, with six rounds
and 80 events per variant per timed round. The two main jobs use opposite
initial orders.

The table measures the marginal duration change from turning **initializer
forwarding** on at each pairing setting (negative means faster).

| dfcs job | Read variant and context (96 groups, full bounds) | Pairing off | Pairing on |
| --- | --- | ---: | ---: |
| `23783377` / `f04r1n12` | Original, `32×64×64 TT`, local 128 | −0.19% | +1.73% |
| `23783378` / `f13r4n00` | Original, `32×64×64 TT`, local 128 | −0.31% | +1.66% |
| `23783439` / `f04r1n12` | Exact widening of packed lanes, `16×32×64 NN`, local 128 | −2.96% | −0.23% |
| `23783664` / `f04r1n12` | Grouped packed reads, `16×32×64 NN`, local 64 | +0.06% | +1.72% |

The original combined schedule can be faster than the all-off schedule
while making forwarding counterproductive. The two follow-ups each
changed only one part of the candidate: the widening immediately after
a packed extract, or the placement of independent packed reads within an
even K slice. They still reduce forwarding's benefit or increase its
cost. Neither the memory proof nor these follow-ups provide an IR
condition that predicts when pairing preserves the existing pass's gain.
The three variants were rejected without adding shape or layout exceptions.

The audit covers 752 launch configurations, 448,200 timed events and
315,054,784 output and guard comparisons across ten completed jobs. The
JIT LLVM capture for the initializer ISA probe (`23782675`) is preserved
separately and excluded from those totals.

## Reproduction and restoration

The [archive](dfcs-evidence.tar.gz) contains raw events, Slurm accounting,
compiler and source hashes, selected MEMIR/SYCL, the four-way driver inputs,
JIT LLVM, offline ISA and build proofs. It contains no executables. From
an empty directory, extract and audit the data with Python 3.10 or newer.
Set `harness` to this directory in the repository before changing directory.

```sh
tar -xzf "$harness/dfcs-evidence.tar.gz"
shasum -a 256 -c SHA256SUMS
python3 "$harness/audit.py" dfcs > audit.json
cmp audit.json "$harness/audit.json"
```

For a fresh build, point `repo` at a separate source checkout of
`ac24816c` and `run` at a new shared dfcs directory. Apply the experimental
patch to that checkout and rebuild `libtriton.so` and
`triton-sycl-translate`. On `login10`, prepare the suites in order; the
interaction and factorial suites consume files from the earlier suites.

```sh
git -C "$repo" apply "$harness/experiment.patch"
# Build and install both compiler targets with the dfcs project environment.
for suite in pilot extended layouts interactions factorial; do
  bash "$harness/compile-dfcs.sh" "$repo" "$run" "$suite"
done

base=/public/home/dtune/zzx/triton
source "$base/env.sh"
unset LD_PRELOAD
export PYTHONPATH="$repo/python:$repo/python/test/sycl"
export TRITON_CACHE_DIR="$run/frontend-cache"
"$base/bin/python-triton" "$harness/contracts.py" "$run/contracts"
"$base/bin/python-triton" "$harness/replay.py" "$run"
```

The replay build registers the Vector dialect in the Python context so
the packed MEMIR can be reparsed. The recorded run replayed 220 saved
variants and recovered every original SYCL hash. The archive keeps a
selection of those files; the complete replay takes the generated suites
as input. The two follow-up generators can run directly on the archived
four-way inputs. Set `evidence` to the extracted `dfcs` directory:

```sh
python3 "$evidence/exact-probe/probe.py" "$evidence/factorial" exact-cases \
  "$evidence/exact-probe/helper.txt"
python3 "$evidence/grouped-probe/probe.py" "$evidence/factorial" grouped-cases
diff -r exact-cases "$evidence/exact-probe/cases"
diff -r grouped-cases "$evidence/grouped-probe/cases"
```

Submit only the prepared device runs to Slurm, with `flip` set to 0 or 1
for the initial order. Compile the harnesses, run the IR checks and lower
captured LLVM to offline ISA on `login10`.

```sh
sbatch --chdir="$run" --output="$run/%j.log" \
  "$harness/measure-dfcs.sbatch" "$run" "$suite" "$flip"
sbatch --chdir="$run" --output="$run/factorial/%j.log" \
  "$harness/measure-factorial-dfcs.sbatch" "$run" "$flip"
```

After restoring the production sources, `login10` verified the six
baseline source hashes, removed the candidate source from the checkout
and rebuilt both compiler targets. `dfcs/restore-base/proof.json` records
145 matching saved zero-pair variants and three matching fresh frontend
compilations without the experimental option.
