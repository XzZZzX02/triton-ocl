#!/usr/bin/env bash
#SBATCH -p normal
#SBATCH -N 1
#SBATCH -n 1
#SBATCH -c 4
#SBATCH --gres=dcu:1
#SBATCH -t 00:12:00
#SBATCH -J sycl-tile-store
set -eo pipefail
ulimit -c 0
run=$1
suite=$2
flip=$3
subset=${4:-all}
source /public/home/dtune/zzx/triton/env.sh
unset LD_PRELOAD
export ACPP_VISIBILITY_MASK=hip ACPP_ADAPTIVITY_LEVEL=1
temp=$(mktemp -d /tmp/tile-store.XXXXXX)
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
  if [[ $subset == repeat ]]; then
    if [[ $suite == extra && $name == *x128-*-f16-dot ]]; then
      measure 3 64 1 1 11 255 tail finite
      measure 96 48 1 1 11 255 full finite
    fi
    continue
  fi
  if [[ $subset == ir ]]; then
    if [[ $suite == precision && $name == *-f32-unroll ]]; then
      export ACPP_S2_DUMP_IR_FINAL="$run/$out/$name.ll"
      measure 3 64 1 1 1 0 tail ieee
    fi
    continue
  fi
  if [[ $subset == unroll && $name != *-unroll ]]; then
    continue
  fi
  if [[ $suite =~ ^(cross|confirm|ablate|precision|long|staged|factors)$ ]]; then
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
  if [[ $suite == heldout || $suite == varied || $suite == extra ]]; then
    measure 96 48 1 1 5 63 full finite
    measure 96 256 1 1 5 63 full finite
  fi
  if [[ $suite =~ ^(pilot|heldout|varied|extra)$ ]]; then
    measure 3 3 5 1 1 0 unit ieee
    measure 3 64 1 1 1 0 empty ieee
    measure 3 1 1 1 1 0 full ieee
  fi
done
if [[ $suite =~ ^(pilot|varied|extra)$ && $flip == 0 && $subset == all ]]; then
  export ACPP_APPDB_DIR=$temp/ir
  mkdir "$ACPP_APPDB_DIR"
  if [[ $suite == pilot ]]; then
    probes=(pilot/{8x16x16-NN-f16-full,8x16x16-TT-f16-full,8x8x16-NN-f32-full}/run)
  elif [[ $suite == extra ]]; then
    probes=(extra/{4x32x64-NN-f16-dot,8x16x128-TT-f16-dot,8x16x32-TT-f16-short}/run)
  else
    probes=(varied/{4x32x32-NN-f16-long,8x16x32-TT-f16-no-wide,8x16x16-NN-f16-short}/run)
  fi
  for exe in "${probes[@]}"; do
    name=$(basename "$(dirname "$exe")")
    ACPP_S2_DUMP_IR_FINAL="$run/$out/$name.ll" "$exe" 3 64 1 1 1 0 tail finite "$flip" >/dev/null
  done
fi
sha256sum "$out"/* > "$SLURM_JOB_ID-events.sha256"
