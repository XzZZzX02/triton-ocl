#!/bin/bash
#SBATCH -p normal
#SBATCH -N 1
#SBATCH -n 1
#SBATCH -c 4
#SBATCH --gres=dcu:1
#SBATCH -t 00:05:00
#SBATCH -J sycl-copy2d
set -eo pipefail
ulimit -c 0
cd "$1"
source /public/home/dtune/zzx/triton/env.sh
unset LD_PRELOAD
export ACPP_VISIBILITY_MASK=hip
node_tmp=$(mktemp -d /tmp/sycl-copy2d.XXXXXX)
trap 'rm -rf -- "$node_tmp"' EXIT
export TMPDIR=$node_tmp/tmp ACPP_APPDB_DIR=$node_tmp/appdb
mkdir -p "$TMPDIR" "$ACPP_APPDB_DIR"
sha256sum -c copy/binaries.sha256
hostname
device=$(/public/home/dtune/zzx/acpp-build/hip_probe 2>&1)
printf '%s\n' "$device"
grep -q '^gfx906:' <<< "$device"
grep -Eq '(^|[[:space:]])COUNT=1([[:space:]]|$)' <<< "$device"
for dtype in f32 f16; do
  "copy/$dtype/run" | tee "$SLURM_JOB_ID-$dtype.txt"
done
