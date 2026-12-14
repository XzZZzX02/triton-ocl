#!/bin/bash
#SBATCH -p normal
#SBATCH -N 1
#SBATCH -n 1
#SBATCH -c 4
#SBATCH --gres=dcu:1
#SBATCH -t 00:12:00
#SBATCH -J sycl-half-widen
set -eo pipefail
ulimit -c 0
run=$1
suite=$2
flip=$3
llvm_dump=${4:-0}
base=/public/home/dtune/zzx/triton
source "$base/env.sh"
unset LD_PRELOAD
export ACPP_VISIBILITY_MASK=hip ACPP_ADAPTIVITY_LEVEL=1
node_tmp=$(mktemp -d /tmp/sycl-half-widen.XXXXXX)
trap 'rm -rf -- "$node_tmp"' EXIT
export TMPDIR=$node_tmp/tmp ACPP_APPDB_DIR=$node_tmp/appdb
mkdir -p "$TMPDIR" "$ACPP_APPDB_DIR"
cd "$run"
sha256sum -c --quiet harness.sha256 "$suite/binaries.sha256" "$suite/sources.sha256"
hostname
device=$(/public/home/dtune/zzx/acpp-build/hip_probe 2>&1)
printf '%s\n' "$device"
grep -q '^gfx906:' <<< "$device"
grep -Eq '(^|[[:space:]])COUNT=1([[:space:]]|$)' <<< "$device"
out=$SLURM_JOB_ID-events
mkdir "$out"
measure() {
  local exe=$1 grid=$2 x=$3 y=$4 z=$5 rounds=$6 samples=$7 bounds=$8
  local name
  name=$(basename "$(dirname "$exe")")
  local dest="$out/$name-g$grid-${x}x${y}x$z-$bounds.jsonl"
  printf '%s\n' "$dest"
  "$exe" "$grid" "$x" "$y" "$z" "$rounds" "$samples" "$bounds" "$flip" > "$dest"
}
while read -r name grid stress; do
  exe="$suite/$name/run"
  measure "$exe" "$grid" 4 4 3 5 63 full
  measure "$exe" "$grid" 64 1 1 5 63 full
  measure "$exe" "$grid" 128 1 1 5 63 full
  measure "$exe" "$grid" 256 1 1 5 63 full
  if [[ $stress == 1 ]]; then
    measure "$exe" "$((8 * grid))" 64 1 1 5 63 full
  fi
  measure "$exe" 3 4 4 4 1 0 tail
  measure "$exe" 3 1 1 1 1 0 unit
  measure "$exe" 3 3 5 1 1 0 empty
done < <(python3 -c '
import json, sys
for row in json.load(open(sys.argv[1])):
    print(row["case"], 65536 // (row["tile"][0] * row["tile"][1]),
          int(row["axis"] == "widen" and row["context"] == "full"))
' "$suite/manifest.json")
if [[ $suite == pilot && $llvm_dump == 1 ]]; then
  export ACPP_APPDB_DIR=$node_tmp/jit
  mkdir "$ACPP_APPDB_DIR"
  ACPP_S2_DUMP_IR_FINAL="$run/$out/cast.ll" \
    "$suite/linear256-widen-full/run" 256 64 1 1 1 0 full "$flip" >/dev/null
  ACPP_S2_DUMP_IR_FINAL="$run/$out/transpose.ll" \
    "$suite/transpose16x32-widen-full/run" 128 64 1 1 1 0 full "$flip" >/dev/null
fi
sha256sum "$out"/*.jsonl > "$SLURM_JOB_ID-events.sha256"
