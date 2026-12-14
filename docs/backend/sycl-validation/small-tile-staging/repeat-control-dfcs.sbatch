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
suite=fresh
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


case_name=4x64x16-NN-f16-control-accumulator_init_forwarding
pair=$suite/$case_name
cmp "$pair/base.sycl" "$pair/small.sycl"
cmp "$pair/base.memir" "$pair/small.memir"
for trial in {0..11}; do
  flip=$((trial % 2))
  export ACPP_APPDB_DIR=$temp/appdb-$trial
  mkdir "$ACPP_APPDB_DIR"
  "$pair/run" 96 256 1 1 5 63 full finite "$flip" > "$out/repeat-$trial.jsonl"
done
sha256sum "$out"/* > "$SLURM_JOB_ID-events.sha256"
