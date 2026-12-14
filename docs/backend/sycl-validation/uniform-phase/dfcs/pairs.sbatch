#!/bin/bash
#SBATCH -p normal
#SBATCH -N 1
#SBATCH -n 1
#SBATCH -c 4
#SBATCH --gres=dcu:1
#SBATCH -t 00:15:00
#SBATCH -J sycl-uniform-pairs
set -eo pipefail
run=$1
base=/public/home/dtune/zzx/triton
source "$base/env.sh"
unset LD_PRELOAD
export ACPP_VISIBILITY_MASK=hip
node_tmp=$(mktemp -d /tmp/sycl-uniform-pairs.XXXXXX)
trap 'rm -rf -- "$node_tmp"' EXIT
export TMPDIR=$node_tmp/tmp ACPP_APPDB_DIR=$node_tmp/appdb
mkdir -p "$TMPDIR" "$ACPP_APPDB_DIR"
cd "$run"
sha256sum --check pair-binaries.sha256
hostname
/public/home/dtune/zzx/acpp-build/hip_probe
test ! -e "$SLURM_JOB_ID-events"
mkdir "$SLURM_JOB_ID-events"
measure() {
  local tile=$1 kind=$2 n=$3 x=$4 y=$5 rounds=$6 repeats=$7 special=$8
  local path="$SLURM_JOB_ID-events/$kind-$tile-$n-${x}x$y-ieee$special"
  printf '%s\n' "$path"
  "tile-$tile/pairs/$kind-full/test" "$kind" "$tile" "$n" "$x" "$y" \
    "$rounds" "$repeats" "$special" > "$path.jsonl"
}
for tile in 512 1024; do
  for kind in masked select varying; do
    measure "$tile" "$kind" 16381 64 1 3 63 0
    measure "$tile" "$kind" 1048559 64 1 3 63 0
  done
  measure "$tile" masked 16381 128 1 3 63 0
  measure "$tile" masked 1048559 128 1 3 63 0
  measure "$tile" masked 0 1 1 1 11 1
  measure "$tile" masked $((tile - 3)) 3 5 1 11 1
  measure "$tile" masked $((2 * tile + 3)) 8 8 1 11 1
done
