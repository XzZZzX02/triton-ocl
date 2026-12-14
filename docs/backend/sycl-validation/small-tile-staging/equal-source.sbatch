#!/usr/bin/env bash
#SBATCH -p normal
#SBATCH -N 1
#SBATCH -n 1
#SBATCH -c 4
#SBATCH --gres=dcu:1
#SBATCH -t 00:12:00
#SBATCH -J sycl-lds-check
set -eo pipefail
ulimit -c 0
run=$1
suite=residual
flip=$2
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

pair=$suite/8x32x8-TT-reuse
for ext in memir sycl; do
  cmp "$pair/v0.$ext" "$pair/v2.$ext"
  cmp "$pair/v1.$ext" "$pair/v3.$ext"
done
for trial in 0 1; do
  order=$(((trial+flip)%2))
  "$pair/run" 96 128 1 1 12 256 full finite "$order" > "$out/$order.jsonl"
done
export ACPP_APPDB_DIR=$temp/ir
mkdir "$ACPP_APPDB_DIR"
ACPP_S2_DUMP_IR_FINAL="$run/$out/kernels.ll" "$pair/run" 96 128 1 1 1 0 full finite "$flip" > "$out/check.jsonl"
test -s "$out/kernels.ll"
sha256sum "$out"/* > "$SLURM_JOB_ID-events.sha256"
