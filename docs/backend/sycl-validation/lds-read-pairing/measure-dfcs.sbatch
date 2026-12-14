#!/bin/bash
#SBATCH -p normal
#SBATCH -N 1
#SBATCH -n 1
#SBATCH -c 4
#SBATCH --gres=dcu:1
#SBATCH -t 00:10:00
#SBATCH -J sycl-lds-pair
set -eo pipefail
ulimit -c 0
run=$1
suite=$2
flip=${3:-0}
base=/public/home/dtune/zzx/triton
source "$base/env.sh"
unset LD_PRELOAD
export ACPP_VISIBILITY_MASK=hip ACPP_ADAPTIVITY_LEVEL=${ACPP_ADAPTIVITY_LEVEL:-1}
node_tmp=$(mktemp -d /tmp/sycl-lds-pair.XXXXXX)
trap 'rm -rf -- "$node_tmp"' EXIT
export TMPDIR=$node_tmp/tmp ACPP_APPDB_DIR=$node_tmp/appdb
mkdir -p "$TMPDIR" "$ACPP_APPDB_DIR"
cd "$run"
sha256sum -c "$suite/binaries.sha256"
hostname
device=$(/public/home/dtune/zzx/acpp-build/hip_probe 2>&1)
printf '%s\n' "$device"
grep -q '^gfx906:' <<< "$device"
grep -Eq '(^|[[:space:]])COUNT=1([[:space:]]|$)' <<< "$device"
out=$SLURM_JOB_ID-events
mkdir "$out"
measure() {
  local exe=$1 grid=$2 x=$3 y=$4 z=$5 rounds=$6 samples=$7 bounds=$8 data=$9
  local name dest
  name=$(basename "$(dirname "$exe")")
  dest="$out/$name-g$grid-${x}x${y}x${z}-$bounds-$data.jsonl"
  printf '%s\n' "$dest"
  "$exe" "$grid" "$x" "$y" "$z" "$rounds" "$samples" "$bounds" "$data" "$flip" > "$dest"
}
for exe in "$suite"/*/run; do
  measure "$exe" 3 64 1 1 5 63 tail finite
  measure "$exe" 96 64 1 1 5 63 full finite
  measure "$exe" 96 128 1 1 5 63 full finite
  measure "$exe" 3 4 4 4 1 0 tail ieee
  if [[ $suite == extended ]]; then
    measure "$exe" 96 48 1 1 5 63 full finite
    measure "$exe" 96 256 1 1 5 63 full finite
  fi
done
if [[ $suite == pilot ]]; then
  export ACPP_APPDB_DIR=$node_tmp/appdb-jit
  mkdir "$ACPP_APPDB_DIR"
  for exe in "$suite"/{16x32x32-NN-f16-micro,16x32x32-NN-f16-tile,32x64x64-TT-f16-micro,8x16x32-NN-f16-untiled}/run; do
    name=$(basename "$(dirname "$exe")")
    ACPP_S2_DUMP_IR_FINAL="$run/$out/$name.ll"       "$exe" 3 64 1 1 1 0 tail finite "$flip" >/dev/null
    measure "$exe" 3 3 5 1 1 0 unit ieee
    measure "$exe" 3 64 1 1 1 0 empty ieee
  done
fi
sha256sum "$out"/* > "$SLURM_JOB_ID-events.sha256"
