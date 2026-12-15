#!/usr/bin/env bash
#SBATCH -p normal
#SBATCH -N 1
#SBATCH -n 1
#SBATCH -c 4
#SBATCH --gres=dcu:1
#SBATCH -t 00:12:00
#SBATCH -J sycl-stride-copy
set -eo pipefail
ulimit -c 0
run=$1
suite=$2
flip=$3
subset=${4:-all}
source /public/home/dtune/zzx/triton/env.sh
unset LD_PRELOAD
export ACPP_VISIBILITY_MASK=hip ACPP_ADAPTIVITY_LEVEL=1 ACPP_RT_GC_TRIGGER_BATCH_SIZE=8192
temp=$(mktemp -d /tmp/stride-copy.XXXXXX)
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
echo "suite=$suite flip=$flip gc=$ACPP_RT_GC_TRIGGER_BATCH_SIZE subset=$subset"
measure() {
  local label="$name-g$1-$2x$3x$4-$7-$8"
  echo "$label"
  "$exe" "$1" "$2" "$3" "$4" "$5" "$6" "$7" "$flip" "$8" > "$out/$label.jsonl"
}
for exe in "$suite"/*/run; do
  name=$(basename "$(dirname "$exe")")
  if [[ $subset == balanced ]]; then
    measure 96 256 1 1 16 192 empty pad
    measure 96 1024 1 1 16 192 full dense
    measure 96 1024 1 1 16 192 empty pad
    measure 96 31 1 1 16 192 full dense
    measure 96 64 1 1 16 192 unit zero
    if [[ $name != 1x1x* ]]; then
      measure 96 64 1 1 16 192 unit overlap
    fi
    continue
  fi
  if [[ $subset == limits ]]; then
    for threads in 32 256 512 1024; do
      measure 96 "$threads" 1 1 15 191 empty pad
      measure 96 "$threads" 1 1 15 191 full dense
    done
    measure 1 64 1 1 15 191 tail dense
    continue
  fi
  measure 3 64 1 1 7 95 tail dense
  measure 96 2 4 4 7 95 full pad
  measure 96 64 1 1 7 95 full dense
  measure 96 256 1 1 7 95 empty pad
  measure 96 31 1 1 15 191 full dense
  measure 96 64 1 1 7 95 unit zero
  measure 3 1 1 1 1 0 full dense
  measure 3 4 4 4 1 0 alias pad
  if [[ $name != 1x1x* ]]; then
    measure 96 64 1 1 7 95 unit overlap
  fi
  if [[ $name != *-row-* ]]; then
    measure 96 48 1 1 7 95 full reverse
    measure 96 128 1 1 7 95 full skip
    measure 3 3 5 1 1 0 alias reverse
    measure 3 64 1 1 1 0 alias reverse
    if [[ $name != 1x1x* ]]; then
      measure 96 64 1 1 7 95 full transpose
      measure 96 64 1 1 7 95 full interleave
      measure 3 64 1 1 1 0 alias transpose
    fi
  fi
done
if [[ $suite == pilot && $flip == 0 && $subset == all ]]; then
  capture() {
    local dir="$temp/$1-$2"
    mkdir "$dir"
    ACPP_APPDB_DIR="$dir" ACPP_S2_DUMP_IR_FINAL="$run/$out/$1-$2.ll" \
      "pilot/$1/run" 3 "${4:-64}" 1 1 1 0 "$3" 0 "$2" >/dev/null
  }
  capture 1x4x32-f16-dense-row-full pad tail
  capture 2x8x8-f32-dense-all-full transpose full
  capture 2x8x8-f32-dense-all-full interleave full
  capture 1x4x32-f16-dense-all-full dense full 31
  capture 1x4x32-f32-dense-all-full dense full 31
  capture 2x8x8-f32-dense-all-full overlap unit
fi
if [[ $suite == held && $flip == 0 && $subset == balanced ]]; then
  for name in 1x8x16-f16-trans-holes-full 4x4x8-f32-reverse-holes-full; do
    for layout in zero overlap dense; do
      dir="$temp/$name-$layout"
      mkdir "$dir"
      n=64
      mode=unit
      if [[ $layout == dense ]]; then n=31; mode=full; fi
      ACPP_APPDB_DIR="$dir" ACPP_S2_DUMP_IR_FINAL="$run/$out/$name-$layout.ll" \
        "$suite/$name/run" 96 "$n" 1 1 1 0 "$mode" 0 "$layout" >/dev/null
    done
  done
fi
sha256sum "$out"/* > "$SLURM_JOB_ID-events.sha256"
