#!/bin/bash
# Run on the dfcs login node after building and recording build.sha256.
set -eo pipefail
repo=$1
run=$2
suite=$3
case "$suite" in
  pilot) args=() ;;
  extended) args=(--extended) ;;
  layouts) args=() ;;
  interactions) args=("$4" "$5") ;;
  *) exit 2 ;;
esac
base=/public/home/dtune/zzx/triton
source "$base/env.sh"
unset LD_PRELOAD
cd "$repo"
export TRITON_CACHE_DIR=$run/frontend-cache
export PYTHONPATH=$PWD/python:$PWD/python/test/sycl
sha256sum -c "$run/build.sha256"
cd "$run"
prepare=prepare.py
if [[ $suite == layouts ]]; then
  prepare=prepare_layouts.py
elif [[ $suite == interactions ]]; then
  prepare=prepare_interactions.py
fi
"$base/bin/python-triton" "$prepare" "$suite" "${args[@]}" > "$suite.prepare.log" 2>&1 || {
  tail -22 "$suite.prepare.log" | cut -c1-360
  exit 1
}
grep -E '^([0-9]+x){2}|^layout_|^rank3-|^reuse-' "$suite.prepare.log"
compiler=${TRITON_SYCL_ACPP_PATH:-${ACPP_PATH:-acpp}}
targets=${TRITON_SYCL_ACPP_TARGETS:?}
"$compiler" --acpp-version > compiler-version.txt
printf '%s\n' "$targets" > targets.txt
for casepath in "$suite"/*/; do
  cp paired_driver.cpp "$casepath/main.cpp"
  nice -n 10 "$compiler" --acpp-targets="$targets" -O2 -std=c++17 \
    "$casepath/main.cpp" -o "$casepath/run" > "$casepath/compile.log" 2>&1 || {
      tail -25 "$casepath/compile.log" | cut -c1-240
      exit 1
    }
done
sha256sum "$suite"/*/run > "$suite/binaries.sha256"
sha256sum "$suite/manifest.json" \
  "$suite"/*/{kernel_pair.h,main.cpp,baseline.memir,microtile.memir,baseline.sycl,microtile.sycl} > "$suite/sources.sha256"
wc -l "$suite/binaries.sha256"
