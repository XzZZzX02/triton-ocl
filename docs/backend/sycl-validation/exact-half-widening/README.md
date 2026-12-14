# Exact f16 to f32 widening in distributed copies

`sycl-exact-half-widening` is an opt-in MEMIR pass with its own cache option
(`exact_half_widening=True`). It runs after distribution, local memory reuse
and both final numeric guards. It only changes the emission of scalar
`arith.extf` from f16 to f32. The f16 storage ABI, loop schedule and memory
accesses stay the same.

The pass requires a copy-only function. The conversion must read directly
from a static shared f16 allocation and feed exactly one store through a
function argument's external view. The load, conversion and output store
must belong to the same distributed terminal phase. All writes to that
allocation must belong to earlier, distributed cooperative staging phases
in the same block. The pass checks the distribution depth and loop bounds;
an unrelated staging marker, a serial stage or an incomplete schedule cannot
qualify. Each run clears and recomputes its own markers. Arithmetic kernels,
explicit rounding and nonmatching conversions retain the original emission.

The helper assembles the binary32 sign, exponent and significand fields.
For binary16 subnormals, subtracting 0.5 from the constructed binary32 value
is exact, and the result is normal in binary32 unless it is zero. The helper
then restores the sign bit, including for zero, infinity and the signed
canonical NaN used by the baseline. Compare the integer field expansion in
[LLVM compiler-rt](https://github.com/llvm/llvm-project/blob/llvmorg-19.1.7/compiler-rt/lib/builtins/fp_extend_impl.inc)
and the separate subnormal construction in
[FP16](https://github.com/Maratyszcza/FP16/blob/master/include/fp16/fp16.h).
The new helper emits no MFMA and is omitted from the entire translation unit
if no conversion matches.

## dfcs validation

The host check matches all 65,536 binary16 encodings against both the baseline
and an independent reference, including signed zeros, subnormals, infinities
and canonical NaN bits. The 46 frontend contracts include stale annotations,
unrelated allocation, serial stage and output, wrong type and mixed
arithmetic. All 24 NN/NT/TN/TT dot controls, with scalar/1×4/2×2 schedules
and ordered unroll off/on, produce byte-identical MEMIR and SYCL with the
option off/on. The 1,148 existing floating-point, ordered unroll, staging,
terminal store, serial half copy and microtile checks also pass.

The two gfx906 nodes use the same prepared binaries and opposite initial
pair order. Five rounds alternate the variants on one queue; each timed
round uses the median of 63 device events per variant. The ratios below
are the medians of the five within-round ratios. Both variants are checked
bitwise before each round, including the gaps and trailing sentinels in
strided layouts. Non-broadcast full copies cover all binary16 encodings.
The matrix covers contiguous, strided, reverse, broadcast and transposed
inputs and outputs; 48, 64, 128 and 256 work items; 65,536 and 524,288
element full copies; and tail, one-element and empty masks.

| Job and node | Timed launches where widening matched | Median duration change | Range |
| --- | ---: | ---: | ---: |
| `23775372`, `f04r1n12` | 15 | −1.63% | −4.39% to −0.83% |
| `23775373`, `f11r2n06` | 15 | −2.04% | −4.42% to −0.006% |
| `23775374`, `f04r1n12` (extended) | 25 | −1.81% | −8.42% to +0.005% |
| `23775375`, `f11r2n06` (extended) | 25 | −1.64% | −8.39% to 0.00% |

Of 80 matched timed launches, 71 improve, eight tie exactly and one
(`transpose8x64`, 48 work items) differs by 1 ns in its median round
ratio. The pooled median change is −1.80%. Individual rounds vary:
25 of 400 ratios exceed one, including two outlying rounds in the
256-work-item broadcast case on one node. The 148 byte-identical controls
have a pooled median change of 0.00% and a range of −1.31% to +0.51%
with separately compiled symbols. The device runs contain 552 launch
configurations, 204,120 timed events and 431,375,120 value/guard comparisons.
These observations establish a tested applicability domain, not a speed
guarantee for every layout, device or launch.

Widening depends on both distribution passes. With either one disabled,
the widening variant is byte-identical to its baseline. Direct comparisons
for linear, transposed and strided copies show that enabling staging or
terminal distribution continues to improve every timed round with widening
available and with it disabled. Pooling the context medians:

| Distribution pass | Widening disabled | Widening available |
| --- | ---: | ---: |
| Cooperative load staging | −88.47% to −61.16% | −87.50% to −62.58% |
| Terminal store distribution | −90.93% to −72.75% | −89.20% to −67.55% |

Each column contains 24 paired launches per pass. Turning a distribution
pass on in the right column also makes widening eligible. This establishes
that the distribution passes retain their gains in these cases, and
that widening leaves the tested dot schedules unchanged.

Two labeled LLVM kernel pairs from job `23775372` show one
`__ocml_ldexp_f32` call eliminated per candidate. The offline gfx906
assembly reports 58→45 and 58→46 VGPRs for the linear and transpose
cases, respectively, with unchanged SGPR counts, zero scratch bytes and
no MFMA. Static counts do not identify the sole cause of the speedup.

## Why the scope is narrow

The all-conversion candidate preserved binary16 widening bits, but the
four-way unroll comparison in `23769240` regressed in 6 of 18 contexts.
The same unroll improved all 18 without that candidate. For the 1×4
`16×32×32 NN` dot at local 64, enabling unroll changed duration by
−1.88% without widening and +8.57% with it. An unconstrained native
`_Float16` variant failed host linking; the AdaptiveCpp device-only
experiment (`23769947`) passed the encoding check and used
`v_cvt_f32_f16`, but did not recover the lost unroll effect.
An earlier pilot (`23768794`) aborted with a heap diagnostic during
event recording and is excluded from the result.

A copy-only precursor removed that dot interaction but still regressed
on transpose without staging by 1.34% and 1.29% on two nodes
(`23770009`, `23770018`); the extended job (`23770019`) also found
losses on serial contiguous and strided copies and a 3.23% loss without
terminal store distribution. The current gate returns the old source
for those configurations. Cross-version replay ignores only emitted
line-number comments: all 38 previous baseline and 14 retained widening
variants match, and 24 formerly widened variants are withdrawn.

## Reproduction

On the dfcs login node, build and install `libtriton.so` and
`triton-sycl-translate` in the project checkout. Set `repo` to that checkout
and `run` to a fresh directory on the shared filesystem. Use the project
environment and the absolute path to its Python shim:

```sh
base=/public/home/dtune/zzx/triton
source "$base/env.sh"
unset LD_PRELOAD
export PYTHONPATH="$repo/python:$repo/python/test/sycl"
export TRITON_CACHE_DIR="$run/frontend-cache"
validation="$repo/docs/backend/sycl-validation"
mkdir -p "$run"/{exact-half-widening,matmul-microtile}
cp "$validation/exact-half-widening"/{prepare.py,compile-dfcs.sh,cast_driver.cpp,measure-dfcs.sbatch} "$run/exact-half-widening/"
cp "$validation/matmul-microtile/prepare.py" "$run/matmul-microtile/"
cd "$run"
sha256sum exact-half-widening/{prepare.py,compile-dfcs.sh,cast_driver.cpp,measure-dfcs.sbatch} \
  matmul-microtile/prepare.py > harness.sha256
bash "$validation/exact-half-widening/check-host.sh"
for suite in pilot extended; do
  "$base/bin/python-triton" exact-half-widening/prepare.py "$suite" --suite "$suite"
  bash exact-half-widening/compile-dfcs.sh "$run" "$suite"
done
```

Submit only the prepared device tests. Choose the suite and use 0 or 1
for the initial pair order; the optional final argument 1 writes labeled
JIT dumps for the linear and transposed kernels in the pilot. Extract
assembly on the login node after completion.

```sh
sbatch --chdir="$run" --output="$run/%j.log" \
  exact-half-widening/measure-dfcs.sbatch "$run" "$suite" 0 1
bash "$validation/exact-half-widening/offline-isa-dfcs.sh" "$run" "$pilot_job"
```

The [archive](dfcs-evidence.tar.gz) preserves the job logs, raw events,
checksum manifests, selected generated sources, JIT/ISA, and earlier
rejection data. It contains no executables. Extract it in an empty
directory and reproduce [audit.json](audit.json) with:

```sh
python3 "$validation/exact-half-widening/audit.py" dfcs \
  pilot:23775372:20:0 pilot:23775373:20:1 \
  extended:23775374:18:0 extended:23775375:18:1
```
