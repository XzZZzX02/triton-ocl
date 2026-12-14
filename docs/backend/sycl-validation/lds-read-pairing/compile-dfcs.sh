#!/usr/bin/env bash
# Run on the login node. This script never creates a queue or submits a job.
set -eo pipefail
test "$(hostname -s)" = login10
repo=$1
run=$2
suite=$3
validation=$(cd -- "$(dirname "$0")" && pwd)
common=$validation/../matmul-microtile
base=/public/home/dtune/zzx/triton
source "$base/env.sh"
unset LD_PRELOAD
export TRITON_CACHE_DIR=$run/frontend-cache
export PYTHONPATH=$repo/python:$repo/python/test/sycl:$common
mkdir -p "$run"
cd "$run"
case $suite in
  pilot|extended|layouts)
    "$base/bin/python-triton" "$validation/prepare_pairing.py" "$suite" --suite "$suite"
    ;;
  interactions)
    "$base/bin/python-triton" "$validation/prepare_interactions.py" "$suite"
    ;;
  factorial)
    "$base/bin/python-triton" "$validation/prepare_factorial.py" "$run"
    ;;
  *)
    printf 'Unknown suite: %s\n' "$suite" >&2
    exit 2
    ;;
esac
compiler=${TRITON_SYCL_ACPP_PATH:-${ACPP_PATH:-acpp}}
targets=${TRITON_SYCL_ACPP_TARGETS:?}
driver=$common/paired_driver.cpp
"$compiler" --acpp-version > "$suite/compiler-version.txt"
printf '%s\n' "$targets" > "$suite/targets.txt"
export compiler targets driver suite
compile() {
  if [[ $suite != factorial ]]; then
    cp "$driver" "$1/main.cpp" || return
  fi
  nice -n 10 "$compiler" --acpp-targets="$targets" -O2 -std=c++17 \
    "$1/main.cpp" -o "$1/run" > "$1/compile.log" 2>&1 || {
    tail -25 "$1/compile.log" | cut -c1-280
    return 1
  }
}
export -f compile
case $suite in
  factorial) dirs=(factorial/cases/*/);;
  *) dirs=("$suite"/*/);;
esac
printf '%s\0' "${dirs[@]}" | xargs -0 -P 3 -n 1 bash -c 'compile "${1%/}"' bash
sha256sum "${dirs[@]/%/run}" > "$suite/binaries.sha256"
{
  sha256sum "$suite/manifest.json"
  for dir in "${dirs[@]}"; do
    sha256sum "${dir}"{main.cpp,kernel_pair.h,*.memir,*.sycl}
  done
} > "$suite/sources.sha256"
