#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <iostream>
#include <limits>
#include <stdexcept>
#include <string>
#include <vector>

#include "kernel_pair.h"

namespace {
constexpr float sentinel = -123456.0f;
constexpr int Block = Rows * Cols;

uint16_t encoding(size_t i) {
  return uint16_t(uint32_t(i) * 40503u + 13u);
}

float reference(uint16_t bits) {
  const unsigned exp = (bits >> 10) & 31, frac = bits & 1023;
  const uint32_t sign = uint32_t(bits & 0x8000u) << 16;
  if (exp == 31)
    return sycl::bit_cast<float>(sign | (frac ? 0x7fc00000u : 0x7f800000u));
  float val = std::ldexp(float(exp ? 1024 + frac : frac), exp ? int(exp) - 25 : -24);
  return sign ? -val : val;
}

int position(int i, bool transpose, int stride) {
  int index = i % Block;
  if (transpose)
    index = (index % Cols) * Rows + index / Cols;
  if (stride < 0)
    index -= Block - 1;
  return (i / Block) * Block * std::abs(stride) + index * stride;
}
} // namespace

int main(int argc, char **argv) {
  if (argc != 9)
    return 2;
  const int grid = std::stoi(argv[1]), x = std::stoi(argv[2]),
            y = std::stoi(argv[3]), z = std::stoi(argv[4]),
            rounds = std::stoi(argv[5]), repeats = std::stoi(argv[6]);
  const std::string bounds = argv[7];
  const int flip = std::stoi(argv[8]);
  constexpr int MaxStride =
      std::max(InStride < 0 ? -InStride : InStride, OutStride < 0 ? -OutStride : OutStride);
  static_assert(OutStride != 0);
  if (grid <= 0 || x <= 0 || y <= 0 || z <= 0 || rounds <= 0 || repeats < 0 ||
      grid > std::numeric_limits<int>::max() / (Block * MaxStride) ||
      (flip != 0 && flip != 1))
    return 2;
  const int elements = grid * Block;
  int n = elements;
  if (bounds == "tail")
    n -= 3;
  else if (bounds == "unit")
    n = 1;
  else if (bounds == "empty")
    n = 0;
  else if (bounds != "full")
    return 2;

  std::vector<uint16_t> in(std::max(1, elements * std::abs(InStride)), 0x7c00u);
  std::vector<float> expected(size_t(elements) * std::abs(OutStride) + 7, sentinel);
  std::vector<float> out(expected.size());
  for (int i = 0; i < elements; ++i)
    in[position(i, InTranspose, InStride)] = encoding(InStride == 0 ? 0 : i);
  for (int i = 0; i < n; ++i)
    expected[position(i, OutTranspose, OutStride)] = reference(in[position(i, InTranspose, InStride)]);

  sycl::queue q{sycl::gpu_selector_v, sycl::property::queue::enable_profiling{}};
  auto *input = sycl::malloc_device<uint16_t>(in.size(), q);
  auto *output = sycl::malloc_device<float>(out.size(), q);
  if (!input || !output)
    throw std::runtime_error("USM allocation failed");
  static_assert(sizeof(baseline::Input) == 2 && sizeof(microtile::Input) == 2);
  q.memcpy(input, in.data(), in.size() * sizeof(uint16_t)).wait_and_throw();
  auto invoke = [&](int variant) {
    uint64_t ns = 0;
    if (variant)
      microtile::microtile_profile_kernel(&q, grid, 1, 1, x, y, z,
          reinterpret_cast<microtile::Input *>(input), output, n, &ns);
    else
      baseline::baseline_profile_kernel(&q, grid, 1, 1, x, y, z,
          reinterpret_cast<baseline::Input *>(input), output, n, &ns);
    if (!ns)
      throw std::runtime_error("Missing device event duration");
    return ns;
  };
  for (int round = 0; round < rounds; ++round) {
    std::array<std::vector<uint64_t>, 2> events;
    for (int i = 0; i < 2; ++i) {
      int variant = i ^ ((round + flip) & 1);
      q.fill(output, sentinel, out.size()).wait_and_throw();
      invoke(variant);
      q.memcpy(out.data(), output, out.size() * sizeof(float)).wait_and_throw();
      for (size_t j = 0; j < out.size(); ++j) {
        auto actual = sycl::bit_cast<uint32_t>(out[j]);
        auto want = sycl::bit_cast<uint32_t>(expected[j]);
        if (actual != want) {
          std::cerr << "Mismatch at " << j << ", variant " << variant
                    << ", actual bits " << actual << ", expected bits " << want << '\n';
          sycl::free(input, q);
          sycl::free(output, q);
          return 4;
        }
      }
    }
    for (int i = -16; repeats && i < repeats; ++i)
      for (int j = 0; j < 2; ++j) {
        int variant = j ^ ((i + 16 + round + flip) & 1);
        uint64_t ns = invoke(variant);
        if (i >= 0)
          events[variant].push_back(ns);
      }
    for (int i = 0; i < 2; ++i) {
      std::cout << "{\"enabled\":" << i << ",\"round\":" << round
                << ",\"first\":" << ((round + flip) & 1)
                << ",\"grid\":" << grid << ",\"local\":[" << x << ',' << y << ',' << z
                << "],\"bounds\":\"" << bounds << "\",\"elements_checked\":" << out.size()
                << ",\"encodings_checked\":" << (InStride == 0 ? int(n > 0) : std::min(n, 65536))
                << ",\"samples_ns\":[";
      for (size_t j = 0; j < events[i].size(); ++j)
        std::cout << (j ? "," : "") << events[i][j];
      std::cout << "]}\n" << std::flush;
    }
  }
  sycl::free(input, q);
  sycl::free(output, q);
}
