# Runtime stride checks for short masked copies on gfx906

Enable `strided_copy_distribution=True` with `distribute_work=True`.
This opt-in MEMIR pass follows `sycl-short-copy-distribution`. Either
scheduler can run alone. The static one enumerates offsets at compile
time; the new one requires at least one nontrivial axis with a stride
supplied at launch. The two switches participate separately in the cache
key. No matrix tiling decision or MFMA instruction is introduced.

## When the launch can be parallel

The [paired-copy proof](../short-copy/README.md) still requires a direct
entry with exactly two phases: a complete masked snapshot in shared memory,
then a masked store of the corresponding element. The barrier fences global
and local memory for in-place copies within the group. Groups remain
independent. Both phases commit together, and f16 stores preserve storage
bits. The pass rechecks existing requests when either scheduler or work
distribution runs again.

Only 64–255 f16/f32 elements in one to three static axes qualify. A bounded
walk recovers sums and differences of distinct induction variables scaled
by constants or scalar arguments. A repeated variable, nonlinear product,
unknown coefficient, unsupported cast, scatter, extra write or unproved
snapshot disqualifies the transformation. Extent-one axes do not affect
address differences. Both entry points select the original serial kernel
below 32 work-items or if the following sufficient proof fails.

* Reduce each stride to the smaller magnitude of its two signs modulo
  2^w, including negative minima. The width w is bounded by the narrowest
  integer operation and by element-to-byte scaling (63 bits for f16,
  62 for f32). A collision in the actual addresses would imply one in
  this smaller ring. Uniform offsets cancel.
* Sort by magnitude. With previous span S, stride s and extent n, reject
  zero or a product that would make S + s(n−1) reach 2^w. This check
  precedes multiplication. No nonzero difference can wrap to zero.
* When s > S the new axis cannot cancel an earlier displacement. Otherwise
  the earlier displacement is a multiple of the previous strides' GCD g.
  The smallest possible cancelling step count is g/gcd(g,s). Reject if
  that count fits both n−1 and floor(S/s). This is conservative for three
  axes. All iterations are checked regardless of runtime mask values.

The host selects separate device specializations. The design draws on
LLVM's [runtime pointer checks](https://llvm.org/docs/Vectorizers.html#runtime-checks-of-pointers),
[loop versioning](https://llvm.org/doxygen/LoopVersioning_8cpp_source.html)
and [dependence analysis](https://llvm.org/doxygen/DependenceAnalysis_8cpp_source.html)
(Goff, Kennedy and Tseng, *Practical Dependence Testing*, PLDI 1991).
Here the test proves distinct output offsets within one tile, not disjoint
input and output pointers. The thresholds come from dfcs measurements.

## dfcs device measurements, 2026-12-15

Each pair is one job, program and launch. For each round divide the median
on-device event duration with the pass by the median without it. Take the
median across rounds per pair, then across pairs. A positive reduction
means less device time. The jobs used AdaptiveCpp 25.10.0, generic SSCP,
one gfx906 DCU per job, opposite starting orders per sweep, an isolated
AppDB and a GC batch size of 8192. These durations exclude compilation,
the host predicate, submission and copies to/from the host.

| Active launches | Jobs | Faster / tied / slower | Median reduction |
| --- | --- | ---: | ---: |
| Regular | 23792932, 23792934, 23792943, 23792947 | 315 / 2 / 3 | 45.45% |
| Larger sweep and grid of one | 23792950, 23792952, 23792957, 23792958 | 393 / 1 / 2 | 43.63% |
| Even-order repeat | 23792981, 23792983 | 81 / 1 / 2 | 32.74% |
| All, including repeats | | 789 / 4 / 7 | 44.09% |

Regular timings used 7 rounds × 95 events per arm, except 31 work-items
and the larger sweep used 15 × 191. The even-order repeat used 16 × 192
for all 20 held-out programs at 256 and 1024 work-items and on fallback
controls. Each round alternated the arm executed first between adjacent
pairs of events. Generated device code was unchanged by instrumentation:
the test header records only the predicate result on the host.

All 336 distinct active labels improved by their median across jobs.
The labels distinguish option stacks; they are not independent models.
Of 9,524 paired rounds, 210 did not improve. The worst pair (+2.54%) was
an empty 8×8 f16 copy at 256 work-items on f04r1n12, with the same result
in two option stacks. Both sped up on the same node in the longer sweep
(2.48% and 1.67%) and the even repeat (19.13% each). At 1024 work-items,
a full f32 2×4×8 case lost 1.47% once; its other three runs improved.
An empty f32 4×4×8 case lost 1.49% and 2.00% in two runs and gained
44.00% and 44.19% in the other two. There is no per-launch guarantee.
See [audit.json](audit.json) for every tie or loss and the corresponding
other jobs. All 32 active interleaved pairs improved (45.77% median).

The three control classes have median ratio 1.0000: 280 compile-time
misses, 72 small groups and 132 potential address collisions. Individual
controls vary. The largest outlier, the f32 transposed 8×16 input with
zero output strides, gave 1.6009 and 0.6513 with opposite first orders.
In the first run its first four round medians alternate about 30/52 and
53/30 microseconds. The even repeat gave 1.0047 and 0.9931. These
observations motivate the balanced check; they do not establish a cause.
The worst balanced collision control was 3.68% slower. All controls
outside ±2% and their repeats remain in the audit.

Across the ten jobs the driver checked 1,536 launch configurations,
1,166,413,448 output elements including guards, and 5,269,312 timed
events. It checks the actual branch and compares bits after resetting the
buffers before each timed round. The 196 in-place configurations (116
parallel) and single-work-item checks are correctness-only. Colliding
layouts use a one-write mask to test conservative fallback without racing.
Inputs include broadcasts, reversed and transposed loads; outputs include
padded, skipped, negative, transposed and interleaved strides. Tests cover
independent tails, holes, empty masks and 3D work-groups.

## Proofs, composition and ISA

* 186 new and 3,270 previous structural checks passed on login10. The
  new harness also exercises stale plans, pass order, idempotence and
  eight cache keys. Under UBSan, both generated launch predicates agreed
  and the extracted C++ guard accepted **zero** of 41,958 colliding
  assignments in a 97,740-case modular enumeration. Of 55,782 injective
  assignments, the span-only rule admitted 13,713 and the final rule
  admitted 20,010. Unrecognized safe layouts stay serial.
* Four option combinations on 52 prior Triton copies gave 40 static-only
  matches, two dynamic-only matches and ten misses. Both earlier SYCL
  hashes for each program match the archive at ac93979e. Enabling both
  schedulers preserves the matching one. Two additional negative-input
  programs (f16 and f32) emit identical pairs alone and with the full
  stack. The 32 regular pass-alone pairs had a 37.85% median reduction.
* For 44 representative matrix layouts at three shapes, both MEMIR and
  SYCL are identical when toggling this pass. All 132 SYCL hashes match
  ac93979e; the check does not compare source paths across MEMIR builds.
  Eight existing scheduling markers fire in the matrix suite. These are
  unchanged-code controls, not evidence that two simultaneously active
  transforms retain their speedups on arbitrary models.
* On login10, LLVM 17 llc regenerated gfx906 ISA from captured JIT LLVM
  for 12 pairs (23792932 and 23792981). The active f16 padded row pair
  reduces conditional branch sites from 18 to 4; f32 transpose and
  interleave each go from 38 to 4. VGPR counts go from 47 to 46 in
  all three. Nine small-group or overlapping-address fallback pairs have
  identical instructions and operands after removing comments. All 24
  samples have zero private segment bytes and no MFMA. This is offline
  codegen from recorded modules, not hardware instruction counts.

## Reproduction

From here with Python 3.10+ and GNU coreutils:

~~~sh
work=$(mktemp -d)
tar xzf dfcs-evidence.tar.gz -C "$work"
(cd "$work/dfcs" && sha256sum -c --quiet content.sha256)
python3 audit.py "$work/dfcs" > "$work/audit.json"
cmp audit.json "$work/audit.json"
~~~

The auditor uses the recorded job IDs. Results under dfcs/release are the
final version. Its prior.json contains the three short-copy manifests'
case/hash pairs and matrix case/shape/disabled SYCL hashes from the
[previous archive](../short-copy/dfcs-evidence.tar.gz), under dfcs/guard.
The two production patches in dfcs/history are relative to ac93979e;
copy the common StridedCopy.h to third_party/sycl/include/Utils/ as well.
The earlier span-only pilot (23792883, 23792887) stayed serial for
interleaved outputs. Its first held jobs (23792894, 23792896) aborted
in the host reference: the test strides exceeded the pitch for 16×4.
The corrected driver uses the shorter axis and validates every address
and non-conflicting destination before launch. Earlier jobs and partial
logs are retained separately and excluded from the timing table.

To regenerate on dfcs set repo and run to absolute checkout and fresh
experiment paths. Build the backend on login10 and keep the sibling
validation directories. Generate sources and binaries on login10:

~~~sh
base=/public/home/dtune/zzx/triton
source "$base/env.sh"
unset LD_PRELOAD
harness="$repo/docs/backend/sycl-validation/stride-copy"
export PYTHONPATH="$repo/python:$repo/python/test/sycl:$harness/../matmul-microtile:$harness/../small-tile-staging"
export TRITON_CACHE_DIR="$run/cache"
mkdir -p "$run"
"$base/bin/python-triton" "$harness/proofs.py" "$run/contracts"
"$base/bin/python-triton" "$harness/dot_controls.py" "$run/dots.json"
"$base/bin/python-triton" "$harness/replay.py" "$run/replay.json"
for suite in pilot held; do
  bash "$harness/compile-dfcs.sh" "$repo" "$run" "$suite"
done
python3 "$harness/oracle.py" "$run"
~~~

Submit only the DCU measurements. For each suite run subsets all and
limits with flip 0 and 1 on distinct nodes. Also run balanced for held.
Example:

~~~sh
sbatch --chdir="$run" --output="$run/%j.log" "$harness/measure-dfcs.sbatch" "$run" pilot 0 all
~~~

After pilot 0 all and held 0 balanced finish, set job to each corresponding
job ID and run on login10:

~~~sh
bash "$harness/offline-isa-dfcs.sh" "$run" "$job"
~~~
