#!/usr/bin/env bash
#SBATCH -p normal
#SBATCH -N 1
#SBATCH -n 1
#SBATCH -c 4
#SBATCH --gres=dcu:1
#SBATCH -t 00:12:00
#SBATCH -J sycl-tile-stage
set -eo pipefail
ulimit -c 0
run=$1
suite=$2
flip=$3
source /public/home/dtune/zzx/triton/env.sh
unset LD_PRELOAD
export ACPP_VISIBILITY_MASK=hip ACPP_ADAPTIVITY_LEVEL=1
temp=$(mktemp -d /tmp/tile-stage.XXXXXX)
trap 'rm -rf -- "$temp"' EXIT
export TMPDIR=$temp/tmp ACPP_APPDB_DIR=$temp/appdb
mkdir "$TMPDIR" "$ACPP_APPDB_DIR"
cd "$run"
sha256sum -c "$suite/binaries.sha256"
hostname
device=$(/public/home/dtune/zzx/acpp-build/hip_probe 2>&1)
printf '%s\n' "$device"
grep -q '^gfx906:' <<< "$device"
grep -Eq '(^|[[:space:]])COUNT=1([[:space:]]|$)' <<< "$device"
out=$SLURM_JOB_ID-events
mkdir "$out"
echo "suite=$suite flip=$flip"
measure() {
  local grid=$1 x=$2 y=$3 z=$4 rounds=$5 samples=$6 bounds=$7 data=$8
  local label="$name-g$grid-${x}x${y}x${z}-$bounds-$data"
  echo "$label"
  "$exe" "$@" "$flip" > "$out/$label.jsonl"
}
for exe in "$suite"/*/run; do
  name=$(basename "$(dirname "$exe")")
  if [[ $suite == interactions || $suite == mixed || $suite == cross || $suite == confirm || $suite == residual ]]; then
    measure 3 64 1 1 6 80 tail finite
    measure 96 64 1 1 6 80 full finite
    measure 96 128 1 1 6 80 full finite
    measure 3 4 4 4 1 0 tail ieee
    continue
  fi
  measure 3 64 1 1 5 63 tail finite
  measure 96 64 1 1 5 63 full finite
  measure 96 128 1 1 5 63 full finite
  measure 3 4 4 4 1 0 tail ieee
  if [[ $suite == extended || $suite == heldout || $suite == fresh ]]; then
    measure 96 48 1 1 5 63 full finite
    measure 96 256 1 1 5 63 full finite
  fi
  if [[ $suite == pilot || $name == *batched || $name == *reuse ]]; then
    measure 3 3 5 1 1 0 unit ieee
    measure 3 64 1 1 1 0 empty ieee
    measure 3 1 1 1 1 0 full ieee
  fi
done
if [[ $suite == pilot && $flip == 0 ]]; then
  export ACPP_APPDB_DIR=$temp/ir
  mkdir "$ACPP_APPDB_DIR"
  for exe in pilot/{8x32x16-NN-f16-full,8x32x16-TT-f16-full,8x8x8-NN-f32-full}/run; do
    name=$(basename "$(dirname "$exe")")
    ACPP_S2_DUMP_IR_FINAL="$run/$out/$name.ll" "$exe" 3 64 1 1 1 0 tail finite "$flip" >/dev/null
  done
fi
sha256sum "$out"/* > "$SLURM_JOB_ID-events.sha256"
