#!/usr/bin/env bash
#SBATCH -p normal
#SBATCH -N 1
#SBATCH -n 1
#SBATCH -c 4
#SBATCH --gres=dcu:1
#SBATCH -t 00:12:00
#SBATCH -J sycl-short-copy
set -eo pipefail
ulimit -c 0
run=$1
suite=$2
flip=$3
subset=${4:-all}
if [[ ${5:-} == defer ]]; then
  # Keep a full measurement process below the asynchronous GC threshold.
  export ACPP_RT_GC_TRIGGER_BATCH_SIZE=8192
  echo "ACPP_RT_GC_TRIGGER_BATCH_SIZE=$ACPP_RT_GC_TRIGGER_BATCH_SIZE"
fi
source /public/home/dtune/zzx/triton/env.sh
unset LD_PRELOAD
export ACPP_VISIBILITY_MASK=hip ACPP_ADAPTIVITY_LEVEL=1
temp=$(mktemp -d /tmp/short-copy.XXXXXX)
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
echo "suite=$suite flip=$flip subset=$subset"
measure() {
  local label="$name-g$1-$2x$3x$4-$7"
  echo "$label"
  "$exe" "$@" "$flip" > "$out/$label.jsonl"
}
for exe in "$suite"/*/run; do
  name=$(basename "$(dirname "$exe")")
  if [[ $subset == large ]]; then
    [[ $name == 1x8x32-*-plain-full || $name == 1x16x32-*-plain-full ]] || continue
    for threads in 128 256; do
      measure 96 "$threads" 1 1 15 191 full
    done
    if [[ $flip == 0 && $name != 1x16x32-f32-* ]]; then
      mkdir "$temp/$name"
      ACPP_APPDB_DIR="$temp/$name" ACPP_S2_DUMP_IR_FINAL="$run/$out/$name.ll" \
        "$exe" 96 256 1 1 1 0 full "$flip" >/dev/null
    fi
    continue
  fi
  if [[ $subset == sparse ]]; then
    [[ $name == *-plain-full ]] || continue
    for threads in 32 33 48 64; do
      measure 96 "$threads" 1 1 15 191 empty
      measure 96 "$threads" 1 1 15 191 unit
    done
    continue
  fi
  if [[ $subset == boundary ]]; then
    [[ $name == *-plain-full ]] || continue
    measure 96 1 1 1 7 95 full
    measure 96 3 1 1 7 95 full
    measure 96 3 5 1 7 95 full
    measure 96 31 1 1 7 95 full
    measure 96 2 4 4 7 95 full
    measure 96 33 1 1 7 95 full
    measure 96 32 1 1 7 95 empty
    measure 96 32 1 1 7 95 unit
    measure 96 64 1 1 7 95 empty
    measure 96 64 1 1 7 95 unit
    measure 3 31 1 1 1 0 alias
    measure 3 2 4 4 1 0 alias
    continue
  fi
  measure 3 64 1 1 7 95 tail
  measure 96 48 1 1 7 95 full
  measure 96 64 1 1 7 95 full
  measure 96 128 1 1 7 95 full
  measure 96 256 1 1 7 95 full
  measure 3 1 1 1 1 0 full
  measure 3 3 5 1 1 0 unit
  measure 3 4 4 4 1 0 empty
  measure 3 4 4 4 1 0 alias
  measure 3 48 1 1 1 0 alias
  if [[ $name == 1x1x64-f16-dense-dense-plain-full ]]; then
    measure 1024 64 1 1 1 0 full
  fi
done
if [[ $suite == pilot && $flip == 0 && $subset != sparse ]]; then
  local_x=64
  if [[ $subset == boundary ]]; then local_x=1; fi
  export ACPP_APPDB_DIR=$temp/ir
  mkdir "$ACPP_APPDB_DIR"
  for exe in pilot/{1x1x64-f16-dense-dense-plain-full,1x4x32-f32-negative-trans-plain-full,1x4x32-f16-dense-overlap-collision-full}/run; do
    name=$(basename "$(dirname "$exe")")
    ACPP_S2_DUMP_IR_FINAL="$run/$out/$name.ll" "$exe" 3 "$local_x" 1 1 1 0 tail "$flip" >/dev/null
  done
fi
sha256sum "$out"/* > "$SLURM_JOB_ID-events.sha256"
