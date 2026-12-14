// Portable numeric storage and exact predicate helpers emitted into each TU.
// Keep this source self-contained: kernels and standalone launchers share it.
static constexpr const char *tritonSYCLExactHalfWidening = R"SYCLNUM(
inline float triton_sycl_exact_half_widen(uint16_t bits) {
  const uint32_t sign = uint32_t(bits & 0x8000u) << 16;
  const uint32_t magnitude = bits & 0x7fffu;
  // For exponent zero, construct 0.5 + fraction * 2^-24. The subtraction
  // is exact, and even the smallest nonzero result is normal in binary32.
  // Install the sign afterward, including for negative zero.
  const float subnormal = sycl::bit_cast<float>(0x3f000000u | magnitude) - 0.5f;
  const uint32_t subnormalBits = sycl::bit_cast<uint32_t>(subnormal) & 0x7fffffffu;
  const uint32_t normal = (magnitude << 13) + 0x38000000u;
  const uint32_t special = magnitude == 0x7c00u ? 0x7f800000u : 0x7fc00000u;
  const uint32_t widened =
      magnitude < 0x400u ? subnormalBits : magnitude < 0x7c00u ? normal : special;
  return sycl::bit_cast<float>(sign | widened);
}
)SYCLNUM";

static constexpr const char *tritonSYCLNumericSupport = R"SYCLNUM(
#include <type_traits>

template<int Predicate, class T>
inline bool triton_sycl_cmp(T a, T b) {
  // MLIR CmpFPredicate values form the IEEE ordered/unordered truth table.
  const bool unordered = a != a || b != b;
  if constexpr (Predicate == 0) return false;
  if constexpr (Predicate == 1) return !unordered && a == b;
  if constexpr (Predicate == 2) return !unordered && a > b;
  if constexpr (Predicate == 3) return !unordered && a >= b;
  if constexpr (Predicate == 4) return !unordered && a < b;
  if constexpr (Predicate == 5) return !unordered && a <= b;
  if constexpr (Predicate == 6) return !unordered && a != b;
  if constexpr (Predicate == 7) return !unordered;
  if constexpr (Predicate == 8) return unordered || a == b;
  if constexpr (Predicate == 9) return unordered || a > b;
  if constexpr (Predicate == 10) return unordered || a >= b;
  if constexpr (Predicate == 11) return unordered || a < b;
  if constexpr (Predicate == 12) return unordered || a <= b;
  if constexpr (Predicate == 13) return unordered || a != b;
  if constexpr (Predicate == 14) return unordered;
  return true;
}

template<class T> inline T triton_sycl_maximum(T a, T b) {
  if (a != a) return a;
  if (b != b) return b;
  if (a == T(0) && b == T(0)) {
    bool negative = sycl::signbit(static_cast<double>(a)) && sycl::signbit(static_cast<double>(b));
    if constexpr (std::is_same<T, sycl::half>::value)
      return sycl::bit_cast<sycl::half>(uint16_t(negative ? 0x8000 : 0));
    else return negative ? T(-0.0) : T(0.0);
  }
  return a > b ? a : b;
}
template<class T> inline T triton_sycl_minimum(T a, T b) {
  if (a != a) return a;
  if (b != b) return b;
  if (a == T(0) && b == T(0)) {
    bool negative = sycl::signbit(static_cast<double>(a)) || sycl::signbit(static_cast<double>(b));
    if constexpr (std::is_same<T, sycl::half>::value)
      return sycl::bit_cast<sycl::half>(uint16_t(negative ? 0x8000 : 0));
    else return negative ? T(-0.0) : T(0.0);
  }
  return a < b ? a : b;
}
template<class T> inline T triton_sycl_fmax(T a, T b) {
  if (a != a) return b;
  if (b != b) return a;
  return triton_sycl_maximum(a, b);
}
template<class T> inline T triton_sycl_fmin(T a, T b) {
  if (a != a) return b;
  if (b != b) return a;
  return triton_sycl_minimum(a, b);
}

// IEEE binary16 and bfloat16 have a byte-stable software ABI. Convert
// directly from binary64, with explicit rounding and subnormal handling;
// AdaptiveCpp's half conversions do not implement every rounding mode.
template<int Mantissa, int Bias>
struct triton_sycl_float16_storage {
  uint16_t bits;
  triton_sycl_float16_storage() = default;
  static triton_sycl_float16_storage from(double value, bool towardZero = false) {
    triton_sycl_float16_storage result;
    uint64_t u = sycl::bit_cast<uint64_t>(value);
    uint16_t sign = uint16_t(u >> 48) & 0x8000;
    uint64_t magnitude = u & 0x7fffffffffffffffULL;
    constexpr unsigned infinity = ((1U << (15-Mantissa))-1) << Mantissa;
    if (magnitude >= 0x7ff0000000000000ULL) {
      result.bits = sign | (magnitude == 0x7ff0000000000000ULL ? infinity : infinity | (1U << (Mantissa-1)));
      return result;
    }
    int exponent = int((u >> 52) & 2047) - 1023;
    if (exponent > Bias) {
      result.bits = sign | (towardZero ? infinity-1 : infinity);
      return result;
    }
    if (exponent < -Bias-Mantissa) { result.bits = sign; return result; }
    uint64_t significand = (u & 0xfffffffffffffULL) | 0x10000000000000ULL;
    unsigned shift = exponent >= 1-Bias ? 52-Mantissa : unsigned(53-Bias-Mantissa-exponent);
    uint64_t rounded = significand >> shift;
    uint64_t remainder = significand & ((1ULL << shift)-1);
    uint64_t midpoint = 1ULL << (shift-1);
    if (!towardZero) rounded += remainder > midpoint || (remainder == midpoint && (rounded & 1));
    unsigned encoded = exponent >= 1-Bias ? ((exponent+Bias-1) << Mantissa)+rounded : rounded;
    result.bits = sign | uint16_t(encoded);
    return result;
  }
  triton_sycl_float16_storage(float value) : triton_sycl_float16_storage(from(double(value))) {}
  triton_sycl_float16_storage(double value) : triton_sycl_float16_storage(from(value)) {}
  template<class T, typename std::enable_if<std::is_integral<T>::value, int>::type = 0>
  triton_sycl_float16_storage(T value) : triton_sycl_float16_storage(from(double(value))) {}
  operator float() const {
    unsigned magnitude = bits & 0x7fff, exponent = magnitude >> Mantissa;
    unsigned fraction = magnitude & ((1U << Mantissa)-1);
    constexpr unsigned maxExponent = (1U << (15-Mantissa))-1;
    if (exponent == maxExponent)
      return sycl::bit_cast<float>((uint32_t(bits & 0x8000) << 16) | (fraction ? 0x7fc00000U : 0x7f800000U));
    float decoded = sycl::ldexp(float(exponent ? (1U << Mantissa)+fraction : fraction),
                               (exponent ? int(exponent)-Bias : 1-Bias)-Mantissa);
    return bits & 0x8000 ? -decoded : decoded;
  }
};
using triton_sycl_bfloat16 = triton_sycl_float16_storage<7, 127>;
using triton_sycl_float16 = triton_sycl_float16_storage<10, 15>;
static_assert(sizeof(triton_sycl_bfloat16) == 2 && sizeof(triton_sycl_float16) == 2, "16-bit float ABI");

// Four MLIR fp8 encodings. Special: 0=IEEE, 1=finite/NaN, 2=FNUZ.
template<int Mantissa, int Bias, int Special>
struct triton_sycl_fp8 {
  uint8_t bits;
  triton_sycl_fp8() = default;
  static float decode(uint8_t code) {
    unsigned magnitude = code & 127, fraction = magnitude & ((1 << Mantissa) - 1);
    unsigned exponent = magnitude >> Mantissa;
    bool negative = code & 128;
    if constexpr (Special == 2) {
      if (code == 128) return sycl::bit_cast<float>(0x7fc00000U);
    } else if constexpr (Special == 1) {
      if (magnitude == 127) return sycl::bit_cast<float>(0x7fc00000U);
    } else {
      if (exponent == (1U << (7 - Mantissa)) - 1)
        return sycl::bit_cast<float>((negative ? 0x80000000U : 0U) |
                                    (fraction ? 0x7fc00000U : 0x7f800000U));
    }
    float result = sycl::ldexp(float(exponent ? (1U << Mantissa) + fraction : fraction),
                              (exponent ? int(exponent) - Bias : 1 - Bias) - Mantissa);
    return negative ? -result : result;
  }
  // Binary search in monotonically ordered positive encodings. The reference
  // value remains binary64, including halfway cases from fp64 conversions.
  static triton_sycl_fp8 from(double value, bool towardZero = false) {
    triton_sycl_fp8 result;
    uint8_t sign = sycl::signbit(value) ? 128 : 0;
    constexpr unsigned maxCode = Special == 0 ? 123 : (Special == 1 ? 126 : 127);
    constexpr uint8_t nanCode = Special == 2 ? 128 : 127;
    if (value != value) { result.bits = nanCode; return result; }
    double magnitude = value < 0 ? -value : value;
    unsigned low = 0, high = maxCode;
    while (low < high) {
      unsigned middle = (low + high + 1) / 2;
      if (double(decode(uint8_t(middle))) <= magnitude) low = middle;
      else high = middle - 1;
    }
    unsigned code = low;
    if (!towardZero) {
      double below = decode(uint8_t(code));
      double above = code == maxCode
          ? below + (below - double(decode(uint8_t(code - 1))))
          : double(decode(uint8_t(code + 1)));
      double midpoint = (below + above) / 2;
      if (magnitude > midpoint || (magnitude == midpoint && (code & 1))) ++code;
    }
    if (code > maxCode || magnitude == double(INFINITY)) {
      if constexpr (Special == 0) code = (towardZero && magnitude != double(INFINITY)) ? maxCode : 124;
      else if (towardZero && magnitude != double(INFINITY)) code = maxCode;
      else { result.bits = nanCode; return result; }
    }
    result.bits = uint8_t(code) | ((Special == 2 && code == 0) ? 0 : sign);
    return result;
  }
  triton_sycl_fp8(float v) : triton_sycl_fp8(from(double(v))) {}
  triton_sycl_fp8(double v) : triton_sycl_fp8(from(v)) {}
  template<class T, typename std::enable_if<std::is_integral<T>::value, int>::type = 0>
  triton_sycl_fp8(T v) : triton_sycl_fp8(from(double(v))) {}
  operator float() const { return decode(bits); }
};
using triton_sycl_fp8e5 = triton_sycl_fp8<2, 15, 0>;
using triton_sycl_fp8e5b16 = triton_sycl_fp8<2, 16, 2>;
using triton_sycl_fp8e4nv = triton_sycl_fp8<3, 7, 1>;
using triton_sycl_fp8e4b8 = triton_sycl_fp8<3, 8, 2>;
static_assert(sizeof(triton_sycl_fp8e5) == 1, "fp8 ABI");
// Explicit toward-zero narrowing is separate from the default RTNE constructors.
template<class Target, class Source> inline Target triton_sycl_rtz(Source value) {
  if constexpr (std::is_same<Target, float>::value) {
    double input = double(value);
    float result = float(input);
    if (input != input || input == double(INFINITY) || input == -double(INFINITY)) return result;
    if ((input >= 0 && double(result) > input) || (input < 0 && double(result) < input)) {
      uint32_t bits = sycl::bit_cast<uint32_t>(result)-1;
      result = sycl::bit_cast<float>(bits);
    }
    return result;
  } else return Target::from(double(value), true);
}
)SYCLNUM";
