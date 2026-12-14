#include <array>
#include <cstdint>
#include <iostream>
#include <stdexcept>
#include <type_traits>
#include <vector>

#include "copy.h"

using Bits = std::conditional_t<COPY_HALF, uint16_t, uint32_t>;
using Element = std::conditional_t<COPY_HALF, triton_sycl_float16, float>;
constexpr std::array<uint16_t, 10> HalfBits{0, 0x8000, 0x0001, 0x8001, 0x0400,
                                            0x7bff, 0x7c00, 0xfc00, 0x7e55, 0x3e00};
constexpr std::array<uint32_t, 10> FloatBits{
    0, 0x80000000, 0x00000001, 0x80000001, 0x00800000,
    0x7f7fffff, 0x7f800000, 0xff800000, 0x7fc12345, 0x3fc00000};

int main() {
  constexpr size_t groups = 3, tile = 7 * 19, count = groups * tile;
  constexpr Bits poison = COPY_HALF ? 0xd7b0u : 0xc2f60000u; // -123
  constexpr Bits sentinel = COPY_HALF ? 0x3555u : 0x3eaaaaabu;
  static_assert(sizeof(Bits) == sizeof(Element));
  std::vector<Bits> input(count), output(2 * count + 7);
  for (size_t i = 0; i < input.size(); ++i) {
    size_t index = (i + i / tile) % HalfBits.size();
    input[i] = COPY_HALF ? HalfBits[index] : FloatBits[index];
  }

  sycl::queue q{sycl::gpu_selector_v};
  auto *src = sycl::malloc_device<Bits>(input.size(), q);
  auto *dst = sycl::malloc_device<Bits>(output.size(), q);
  if (!src || !dst)
    throw std::runtime_error("USM allocation failed");
  q.memcpy(src, input.data(), input.size() * sizeof(Bits)).wait_and_throw();
  for (auto local : {std::array<size_t, 3>{1, 1, 1}, {48, 1, 1}, {64, 1, 1},
                     {3, 5, 1}, {4, 4, 4}, {128, 1, 1}}) {
    q.fill(dst, sentinel, output.size()).wait_and_throw();
    launch_copy2d(&q, groups, 1, 1, local[0], local[1], local[2],
                  reinterpret_cast<Element *>(src),
                  reinterpret_cast<Element *>(dst));
    q.wait_and_throw();
    q.memcpy(output.data(), dst, output.size() * sizeof(Bits)).wait_and_throw();
    for (size_t i = 0; i < output.size(); ++i) {
      Bits want = i < count ? input[i]
                           : i >= 2 * count ? sentinel
                           : i % tile == 0 ? poison
                                           : input[i - count];
      if (output[i] != want) {
        std::cerr << "copy mismatch at " << i << ": " << std::hex << output[i]
                  << " != " << want << '\n';
        return 1;
      }
    }
    std::cout << "PASS " << (COPY_HALF ? "f16" : "f32") << ' ' << local[0] << 'x'
              << local[1] << 'x' << local[2] << ' ' << output.size() << '\n';
  }
  sycl::free(src, q);
  sycl::free(dst, q);
}
