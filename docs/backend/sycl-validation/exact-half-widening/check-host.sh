#!/usr/bin/env bash
set -euo pipefail
harness=$(cd "$(dirname "$0")" && pwd)
repo=$(cd "$harness/../../../.." && pwd)
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
python3 - "$repo/third_party/sycl/include/Utils/EmitNumericSupport.h" "$tmp/decoder.h" <<'PY'
from pathlib import Path
import re
import sys

source = Path(sys.argv[1]).read_text()
with Path(sys.argv[2]).open("w") as out:
    for name in ("tritonSYCLNumericSupport", "tritonSYCLExactHalfWidening"):
        pattern = rf'\b{name} = R"SYCLNUM\((.*?)\)SYCLNUM";'
        out.write(re.search(pattern, source, re.S)[1])
PY
cat > "$tmp/check.cpp" <<'CPP'
#include <cmath>
#include <cstdint>
#include <cstring>
#include <iostream>
#include <limits>

namespace sycl {
struct half { uint16_t bits; };
using std::ldexp;
using std::signbit;
template <class To, class From> To bit_cast(const From &from) {
  static_assert(sizeof(To) == sizeof(From));
  To to;
  std::memcpy(&to, &from, sizeof(to));
  return to;
}
} // namespace sycl

#include "decoder.h"

int main() {
  static_assert(sizeof(float) == 4 && std::numeric_limits<float>::is_iec559);
  for (unsigned i = 0; i < 65536; ++i) {
    const uint16_t bits = uint16_t(i);
    const unsigned exp = (bits >> 10) & 31, frac = bits & 1023;
    const uint32_t sign = uint32_t(bits & 0x8000u) << 16;
    uint32_t magnitude;
    if (exp == 31)
      magnitude = frac ? 0x7fc00000u : 0x7f800000u;
    else {
      const double mantissa = (exp ? 1.0 : 0.0) + double(frac) / 1024.0;
      magnitude = sycl::bit_cast<uint32_t>(
          float(std::ldexp(mantissa, exp ? int(exp) - 15 : -14)));
    }
    const uint32_t expected = sign | magnitude;
    triton_sycl_float16 baseline;
    baseline.bits = bits;
    const auto original = sycl::bit_cast<uint32_t>(float(baseline));
    const auto actual = sycl::bit_cast<uint32_t>(triton_sycl_exact_half_widen(bits));
    if (actual != expected || original != expected) {
      std::cerr << "encoding=" << i << " expected=" << expected
                << " actual=" << actual << " baseline=" << original << '\n';
      return 1;
    }
  }
  std::cout << "All 65536 encodings match the baseline and the reference bitwise.\n";
}
CPP
"${CXX:-c++}" -std=c++17 -O2 "$tmp/check.cpp" -o "$tmp/check"
"$tmp/check"
