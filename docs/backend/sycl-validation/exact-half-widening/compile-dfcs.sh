#!/bin/bash
# Host compilation only: run on the dfcs login node.
set -eo pipefail
run=$1
suite=$2
base=/public/home/dtune/zzx/triton
source "$base/env.sh"
unset LD_PRELOAD
cd "$run"
compiler=${TRITON_SYCL_ACPP_PATH:-${ACPP_PATH:-acpp}}
targets=${TRITON_SYCL_ACPP_TARGETS:?}
"$compiler" --acpp-version > "$suite/compiler-version.txt"
printf '%s\n' "$targets" > "$suite/targets.txt"
export compiler targets
compile() {
  set -e
  local casepath=$1
  cp exact-half-widening/cast_driver.cpp "$casepath/main.cpp"
  nice -n 10 "$compiler" --acpp-targets="$targets" -O2 -std=c++17 \
    "$casepath/main.cpp" -o "$casepath/run" > "$casepath/compile.log" 2>&1 || {
      tail -20 "$casepath/compile.log" | cut -c1-250
      return 1
    }
}
export -f compile
printf '%s\0' "$suite"/*/ | xargs -0 -P 3 -n 1 bash -c 'compile "${1%/}"' bash
sha256sum "$suite"/*/run > "$suite/binaries.sha256"
sha256sum "$suite"/{manifest.json,contracts.json} \
  "$suite"/*/{kernel_pair.h,main.cpp,baseline.memir,candidate.memir,baseline.sycl,candidate.sycl} > "$suite/sources.sha256"
wc -l "$suite"/{binaries,sources}.sha256
