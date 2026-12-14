#!/bin/bash
#SBATCH -p normal
#SBATCH -N 1
#SBATCH -n 1
#SBATCH -c 4
#SBATCH --gres=dcu:1
#SBATCH -t 00:10:00
#SBATCH -J sycl-microtile
set -eo pipefail
ulimit -c 0
run=$1
suite=$2
flip=${3:-0}
base=/public/home/dtune/zzx/triton
source "$base/env.sh"
unset LD_PRELOAD
export ACPP_VISIBILITY_MASK=hip ACPP_ADAPTIVITY_LEVEL=${ACPP_ADAPTIVITY_LEVEL:-1}
node_tmp=$(mktemp -d /tmp/sycl-microtile.XXXXXX)
trap 'rm -rf -- "$node_tmp"' EXIT
export TMPDIR=$node_tmp/tmp ACPP_APPDB_DIR=$node_tmp/appdb
mkdir -p "$TMPDIR" "$ACPP_APPDB_DIR"
cd "$run"
sha256sum -c "$suite/binaries.sha256"
hostname
if ! device=$(/public/home/dtune/zzx/acpp-build/hip_probe 2>&1); then
  printf '%s\n' "$device" >&2
  exit 1
fi
printf '%s\n' "$device"
grep -q '^gfx906:' <<< "$device"
grep -Eq '(^|[[:space:]])COUNT=1([[:space:]]|$)' <<< "$device"
out=$SLURM_JOB_ID-events
mkdir "$out"
measure() {
  local exe=$1 grid=$2 x=$3 y=$4 z=$5 rounds=$6 samples=$7 bounds=$8 data=$9
  local name
  name=$(basename "$(dirname "$exe")")
  local dest="$out/$name-g$grid-$x"x"$y"x"$z-$bounds-$data.jsonl"
  printf '%s\n' "$dest"
  "$exe" "$grid" "$x" "$y" "$z" "$rounds" "$samples" "$bounds" "$data" "$flip" > "$dest"
}
for exe in "$suite"/*/run; do
  measure "$exe" 3 64 1 1 5 63 tail finite
  if [[ $suite == interactions ]]; then
    measure "$exe" 96 64 1 1 5 63 full finite
    measure "$exe" 96 128 1 1 5 63 full finite
    continue
  fi
  if [[ $suite == layouts ]]; then
    # The first paired launch covers every physical layout. Exercise physical
    # batches and the two-dot reuse fixture at other local ranges as well.
    measure "$exe" 3 4 4 4 1 0 tail ieee
    if [[ $exe != */layout_* ]]; then
      measure "$exe" 96 64 1 1 5 63 full finite
      measure "$exe" 96 128 1 1 5 63 full finite
      measure "$exe" 3 3 5 1 1 0 unit ieee
      measure "$exe" 3 64 1 1 1 0 empty ieee
    fi
    continue
  fi
  measure "$exe" 256 64 1 1 5 63 full finite
  measure "$exe" 256 128 1 1 5 63 full finite
  if [[ $suite == extended ]]; then
    measure "$exe" 256 48 1 1 5 63 full finite
    measure "$exe" 256 256 1 1 5 63 full finite
  fi
done
if [[ $suite == pilot ]]; then
  for exe in pilot/{16x16x32-NN-f16-full,32x64x64-TT-f16-full,8x16x32-TT-f16-narrow,16x32x32-NN-f32-full}/run; do
    measure "$exe" 3 4 4 4 1 0 tail ieee
    measure "$exe" 3 3 5 1 1 0 unit ieee
    measure "$exe" 3 64 1 1 1 0 empty ieee
    measure "$exe" 3 1 1 1 1 0 full ieee
  done
  export ACPP_APPDB_DIR=$node_tmp/appdb-jit
  mkdir "$ACPP_APPDB_DIR"
  for exe in pilot/{16x16x32-NN-f16-full,32x64x64-TT-f16-full}/run; do
    name=$(basename "$(dirname "$exe")")
    ACPP_S2_DUMP_IR_FINAL="$run/$out/$name.ll" \
      "$exe" 3 64 1 1 1 0 tail finite "$flip" >/dev/null
  done
fi
