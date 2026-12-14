# Work-group uniform loop specialization

Decision: withdraw the candidate. The second-node retest did not reproduce
the large gain, and the measured schedule properties do not identify a stable
profitable class. There is no production pass, compiler option or binding.

The November 27, 2026 dfcs experiment evaluates the opt-in candidate based on
`69737c18` with AdaptiveCpp 25.10.0, the generic SSCP target and one allocated
gfx906 device per job. Triton and AdaptiveCpp host compilation ran on the login
node for the archived executables. Slurm ran those executables on the DCU and
the AdaptiveCpp runtime compiled their device code as part of execution.

`experiment.patch` contains the exact candidate and frontend probes. The
`dfcs/` records include the compiler and executable hashes, the frontend
source decisions, the original device events and the scripts used to build
the paired executables. The harness checks that both variants produce the
expected values and preserve tail sentinels before each timed round. It then
alternates which variant runs first on the same queue and device buffers.
For the masked-copy boundary checks it compares float bits, with NaNs checked
by classification. Timing uses the recorded SYCL kernel events.

Job `23400774` completed with 216 correct records, 12,360 device events and
102,254,184 value comparisons on `f12r1n04`. Specialization matched the
distributed masked-load stage at tile sizes 512 and 1024. The two versions
retained the terminal-store schedule and the same shared-memory allocation.
Disabling staging removed the opportunity. The select and varying-predicate
controls emitted identical SYCL source with the candidate enabled or
disabled. Neither of those controls establishes active pass composition.

The tile-512, local-128, 16,381-element case improved in all six pilot flag and
round pairs, by 19.13% to 24.75%. Larger instances of that same schedule and
the adjacent work-group sizes showed mostly small or inconsistent changes.
Identical-source controls also showed timing variation from separately
compiled kernels. The pilot alone does not justify a tile or launch rule.

Retest `23400815` completed on `f12r3n05`. The archive now contains all 24 event
files, six JIT dumps and the job log, checked against dfcs SHA-256 hashes. It
contains 480 correct records, 60,960 device events and 95,025,920 value
comparisons. In the exact pilot case the flag-0 and flag-1 median changes are
-1.25% and -1.07% at adaptivity level 0 and both -0.01% at level 1. Across the
masked-copy retest the medians range from -1.30% to +1.44%, including a case
with a positive change in all five rounds. The `4×32` local range also has no
large gain. Neighboring lengths and tile sizes with the same four iterations
per work item do not establish a profitable rule.

Each AMDGPU JIT dump contains one `profile_original` and one
`profile_specialized` kernel. The two local-64 dumps additionally contain a
USM fill kernel. The candidate does not reduce the number of conditional
branch sites in these final LLVM functions. Its additional static barrier
site is in duplicated control flow; the site count does not measure dynamic
barriers, generated instructions, or hardware stalls.

Both jobs finished with exit 0:0. Together they provide 696 records, 73,320
events and 197,280,104 value comparisons. The experiment also passed 70
frontend contracts. Staging and terminal-store distribution actually match,
but no active storage reuse was established in this workload. There is no
claim of pass independence or general non-regression.

From this directory:

```sh
python3 dfcs/summarize.py dfcs | diff -u dfcs/summary.json -
```

Negative changes mean lower device-event duration with the candidate enabled.
The summary takes the median per variant in each round, then the median of
the paired percentage changes over the rounds for a given flag and launch.
