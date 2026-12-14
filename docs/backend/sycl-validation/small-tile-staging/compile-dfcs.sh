#!/usr/bin/env bash
# Use the login host for frontend generation and AdaptiveCpp compilation.
set -eo pipefail
test "$(hostname -s)" = login10
repo=$1
run=$2
suite=$3
base=/public/home/dtune/zzx/triton
source "$base/env.sh"
unset LD_PRELOAD
harness=$(cd -- "$(dirname "$0")" && pwd)
export TRITON_CACHE_DIR=$run/cache
export PYTHONPATH=$repo/python:$repo/python/test/sycl:$harness/../matmul-microtile:$harness/../lds-read-pairing
cd "$run"
case $suite in
  pilot|extended|layouts|heldout|fresh) generator=cases.py ;;
  interactions|mixed|cross|confirm) generator=interactions.py ;;
  residual) generator=residual.py ;;
  *) exit 2 ;;
esac
if [[ ! -f $suite/manifest.json ]]; then
  "$base/bin/python-triton" "$harness/$generator" "$suite" > "$suite.prepare.log"
fi
compiler=${TRITON_SYCL_ACPP_PATH:-${ACPP_PATH:-acpp}}
targets=${TRITON_SYCL_ACPP_TARGETS:?}
"$compiler" --acpp-version > "$suite/compiler-version.txt"
printf '%s\n' "$targets" > "$suite/targets.txt"
export compiler targets
compile_case() {
  nice -n 10 "$compiler" --acpp-targets="$targets" -O2 -std=c++17 \
    "$1/main.cpp" -o "$1/run" > "$1/compile.log" 2>&1 || {
      tail -18 "$1/compile.log" | cut -c1-240
      return 1
    }
}
export -f compile_case
if [[ $generator == cases.py ]]; then
  for folder in "$suite"/*/; do
    cp "$harness/../matmul-microtile/paired_driver.cpp" "$folder/main.cpp"
  done
fi
sha256sum "$suite"/manifest.json "$suite"/*/{main.cpp,kernel_pair.h,*.memir,*.sycl} > "$suite/sources.sha256"
printf '%s\0' "$suite"/*/ | xargs -0 -n 1 -P 3 bash -c 'compile_case "${1%/}"' bash
sha256sum "$suite"/*/run > "$suite/binaries.sha256"
wc -l "$suite/binaries.sha256"
