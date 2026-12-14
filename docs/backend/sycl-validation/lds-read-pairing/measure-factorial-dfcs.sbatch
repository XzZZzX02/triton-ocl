#!/usr/bin/env bash
#SBATCH -p normal
#SBATCH -N 1
#SBATCH -n 1
#SBATCH -c 4
#SBATCH --gres=dcu:1
#SBATCH -t 00:05:00
#SBATCH -J sycl-lds-factorial
set -eo pipefail
ulimit -c 0
run=$1
flip=$2
base=/public/home/dtune/zzx/triton
source "$base/env.sh"
unset LD_PRELOAD
export ACPP_VISIBILITY_MASK=hip ACPP_ADAPTIVITY_LEVEL=1
node_tmp=$(mktemp -d /tmp/sycl-lds-factorial.XXXXXX)
trap 'rm -rf -- "$node_tmp"' EXIT
export TMPDIR=$node_tmp/tmp ACPP_APPDB_DIR=$node_tmp/appdb
mkdir -p "$TMPDIR" "$ACPP_APPDB_DIR"
cd "$run"
sha256sum -c factorial/binaries.sha256
hostname
device=$(/public/home/dtune/zzx/acpp-build/hip_probe 2>&1)
printf '%s\n' "$device"
grep -q '^gfx906:' <<< "$device"
grep -Eq '(^|[[:space:]])COUNT=1([[:space:]]|$)' <<< "$device"
out=factorial/$SLURM_JOB_ID-events
mkdir "$out"
measure() {
    local exe=$1 grid=$2 threads=$3 rounds=$4 samples=$5 bounds=$6 data=$7
    local case
    case=$(basename "$(dirname "$exe")")
    "$exe" "$grid" "$threads" 1 1 "$rounds" "$samples" "$bounds" "$data" "$flip" \
      > "$out/$case-g$grid-$threads-$bounds-$data.jsonl"
}
for exe in factorial/cases/*/run; do
    measure "$exe" 3 64 6 80 tail finite
    measure "$exe" 96 64 6 80 full finite
    measure "$exe" 96 128 6 80 full finite
    measure "$exe" 3 64 1 0 tail ieee
done
sha256sum "$out"/* > "factorial/$SLURM_JOB_ID-events.sha256"
