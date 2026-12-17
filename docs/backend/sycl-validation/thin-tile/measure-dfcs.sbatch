#!/usr/bin/env bash
#SBATCH -p normal
#SBATCH -N 1
#SBATCH -n 1
#SBATCH -c 4
#SBATCH --gres=dcu:1
#SBATCH -t 00:12:00
#SBATCH -J sycl-thin-tile
set -eo pipefail
ulimit -c 0
run=$1
suite=$2
flip=$3
subset=${4:-all}
source /public/home/dtune/zzx/triton/env.sh
unset LD_PRELOAD
export ACPP_VISIBILITY_MASK=hip ACPP_ADAPTIVITY_LEVEL=1 ACPP_RT_GC_TRIGGER_BATCH_SIZE=8192
temp=$(mktemp -d /tmp/thin-tile.XXXXXX)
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
echo "subset=$subset"
measure() {
  local grid=$1 x=$2 y=$3 z=$4 rounds=$5 samples=$6 bounds=$7 data=$8
  local label="$name-g$grid-${x}x${y}x${z}-$bounds-$data"
  echo "$label"
  "$exe" "$@" "$flip" > "$out/$label.jsonl"
}
for exe in "$suite"/*/run; do
  name=$(basename "$(dirname "$exe")")
  if [[ $subset == fallback ]]; then
    if [[ $name != *-reuse ]]; then
      measure 96 128 1 1 12 128 full finite
      if [[ $name == *-store && $flip == 0 ]]; then
        mkdir "$temp/$name"
        ACPP_APPDB_DIR="$temp/$name" ACPP_S2_DUMP_IR_FINAL="$run/$out/$name.ll" \
          "$exe" 96 128 1 1 1 0 full finite "$flip" >/dev/null
      fi
    fi
    continue
  fi
  if [[ $subset == repeat ]]; then
    if [[ $name == *-reuse || $name == *-init || $name == *-unroll ]]; then
      measure 3 64 1 1 12 128 tail finite
      measure 96 64 1 1 12 128 full finite
    fi
    continue
  fi
  measure 3 64 1 1 6 80 tail finite
  measure 96 64 1 1 6 80 full finite
  measure 96 128 1 1 6 80 full finite
  measure 3 4 4 4 1 0 tail ieee
  if [[ $suite == pilot || $suite == held ]]; then
    measure 96 48 1 1 6 80 full finite
    measure 96 256 1 1 6 80 full finite
    measure 3 3 5 1 1 0 unit ieee
    measure 3 64 1 1 1 0 empty ieee
    measure 3 1 1 1 1 0 full ieee
  fi
done
if [[ $suite == pilot && $flip == 0 ]]; then
  for name in 4x64x32-NN-f16-dot 32x8x32-NN-f16-dot 64x4x64-TT-f16-dot 4x128x64-TT-f16-dot; do
    mkdir "$temp/$name" "$temp/$name-serial"
    ACPP_APPDB_DIR="$temp/$name-serial" ACPP_S2_DUMP_IR_FINAL="$run/$out/$name-serial.ll" \
      "$suite/$name/run" 3 256 1 1 1 0 tail finite "$flip" >/dev/null
    ACPP_APPDB_DIR="$temp/$name" ACPP_S2_DUMP_IR_FINAL="$run/$out/$name.ll" \
      "$suite/$name/run" 3 64 1 1 1 0 tail finite "$flip" >/dev/null
  done
fi
sha256sum "$out"/* > "$SLURM_JOB_ID-events.sha256"
