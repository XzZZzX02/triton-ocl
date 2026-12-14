set -eo pipefail
base=/public/home/dtune/zzx/triton
run=$base/gap-validation/next/uniform-dfcs.hjWXKt
source "$base/env.sh"
unset LD_PRELOAD
cd /work1/dtune/zzx/triton/triton-ocl
sha256sum --check "$run/sha256.txt"
export TRITON_CACHE_DIR=$run/frontend-cache
compiler=${TRITON_SYCL_ACPP_PATH:-${ACPP_PATH:-acpp}}
targets=${TRITON_SYCL_ACPP_TARGETS:?missing AdaptiveCpp target}
printf 'AdaptiveCpp targets: %s\n' "$targets"
"$compiler" --acpp-version
for tile in 512 1024; do
  dir=$run/tile-$tile
  mkdir -p "$dir"
  for kind in masked select varying; do
    "$base/bin/python-triton" python/test/sycl/uniform_phase_probe.py --kind "$kind" \
      --block "$tile" --n 0 --plans full no_staging --flags 0 --blocks 64 --rounds 1 \
      --compile-only --dump-dir "$dir/$kind" --output "$dir/$kind.json" \
      > "$dir/$kind.compile.log" 2>&1 || { tail -24 "$dir/$kind.compile.log" | cut -c1-280; exit 1; }
  done
  pairs=$dir/pairs
  mkdir -p "$pairs"
  "$base/bin/python-triton" "$run/make_memory_pairs.py" "$dir" "$pairs" "$run/paired_memory_driver.cpp" --all --plans full
  for pair in "$pairs"/*/; do
    printf 'Compiling %s\n' "$pair"
    nice -n 10 "$compiler" --acpp-targets="$targets" -O2 -std=c++17 \
      "$pair/main.cpp" -o "$pair/test" > "$pair/compile.log" 2>&1 || { tail -32 "$pair/compile.log" | cut -c1-350; exit 1; }
  done
done
cd "$run"
sha256sum tile-*/pairs/*/test > pair-binaries.sha256
sha256sum tile-*/pairs/{manifest.json,*/main.cpp,*/kernel_pair.h} > pair-sources.sha256
