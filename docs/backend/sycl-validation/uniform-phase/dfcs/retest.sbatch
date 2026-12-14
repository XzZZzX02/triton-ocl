#!/bin/bash
#SBATCH -p normal
#SBATCH -N 1
#SBATCH -n 1
#SBATCH -c 4
#SBATCH --gres=dcu:1
#SBATCH -t 00:10:00
#SBATCH -J sycl-uniform-retest
#SBATCH --exclude=f12r1n04
set -eo pipefail
run=$1
base=/public/home/dtune/zzx/triton
source "$base/env.sh"
unset LD_PRELOAD
export ACPP_VISIBILITY_MASK=hip
node_tmp=$(mktemp -d /tmp/sycl-uniform-retest.XXXXXX)
trap 'rm -rf -- "$node_tmp"' EXIT
export TMPDIR=$node_tmp/tmp
mkdir -p "$TMPDIR"
cd "$run"
sha256sum --check pair-binaries.sha256
hostname
/public/home/dtune/zzx/acpp-build/hip_probe
out=$run/$SLURM_JOB_ID-events
mkdir "$out"
measure() {
  local kind=$1 tile=$2 n=$3 x=$4 y=$5
  local path="$out/level$ACPP_ADAPTIVITY_LEVEL-$kind-$tile-$n-${x}x$y"
  printf '%s\n' "${path##*/}"
  "$run/tile-$tile/pairs/$kind-full/test" "$kind" "$tile" "$n" "$x" "$y" 5 127 0 > "$path.jsonl"
}
for level in 1 0; do
  export ACPP_ADAPTIVITY_LEVEL=$level ACPP_APPDB_DIR=$node_tmp/appdb-$level
  mkdir "$ACPP_APPDB_DIR"
  for n in 8191 16381 32749 65521 1048559; do
    measure masked 512 "$n" 128 1
    measure masked 1024 "$n" 256 1
  done
  measure masked 512 16381 4 32
  measure select 512 16381 128 1
done
# Capture the device LLVM IR emitted by the JIT when actually launching the kernels.
export ACPP_ADAPTIVITY_LEVEL=1 ACPP_APPDB_DIR=$node_tmp/appdb-ir
mkdir "$ACPP_APPDB_DIR"
for tile in 512 1024; do
  for local_x in 64 128 256; do
    ACPP_S2_DUMP_IR_FINAL="$out/ir-$tile-$local_x.ll" \
      "$run/tile-$tile/pairs/masked-full/test" masked "$tile" 16381 "$local_x" 1 1 1 0 > /dev/null
  done
done
