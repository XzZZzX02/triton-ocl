#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <iostream>
#include <limits>
#include <stdexcept>
#include <string>
#include <type_traits>
#include <vector>
#include <sycl/sycl.hpp>

#include "kernel_pair.h"

namespace {
float reference(float value, const std::string &kind, bool enabled) {
  if (kind == "masked")
    return enabled ? value : -7.0f;
  if (!enabled)
    return value - 1.0f;
  if (kind == "squares") {
    volatile float square = value * value;
    volatile float plusOne = square + 1.0f;
    volatile float half = plusOne * 0.5f;
    volatile float shifted = half + 1.0f;
    return shifted * 0.5f;
  }
  volatile float half = value * 0.5f;
  return half + 1.0f;
}

bool same(float actual, float expected) {
  return std::isnan(expected) ? std::isnan(actual)
                              : std::memcmp(&actual, &expected, sizeof(float)) == 0;
}
} // namespace

int main(int argc, char **argv) {
  if (argc != 9)
    return 2;
  const std::string kind = argv[1];
  const int tile = std::stoi(argv[2]);
  const int n = std::stoi(argv[3]);
  const int localX = std::stoi(argv[4]);
  const int localY = std::stoi(argv[5]);
  const int rounds = std::stoi(argv[6]);
  const int repeats = std::stoi(argv[7]);
  const bool special = std::stoi(argv[8]);
  if (tile <= 0 || n < 0 || localX <= 0 || localY <= 0 || rounds <= 0 || repeats <= 0)
    return 2;

  sycl::queue queue{sycl::gpu_selector_v, sycl::property::queue::enable_profiling{}};
  std::cerr << "Device " << queue.get_device().get_info<sycl::info::device::name>() << '\n';
  constexpr float sentinel = -999.0f;
  const size_t size = n + 7;
  const size_t grid = std::max(1, (n + tile - 1) / tile);
  float *x = sycl::malloc_device<float>(size, queue);
  float *y = sycl::malloc_device<float>(size, queue);
  if (!x || !y)
    throw std::runtime_error("USM allocation failed");
  const float inf = std::numeric_limits<float>::infinity();
  const std::array<float, 9> ieee{
      -0.0f, 0.0f, inf, -inf, std::numeric_limits<float>::quiet_NaN(),
      std::numeric_limits<float>::max(), -std::numeric_limits<float>::max(),
      std::numeric_limits<float>::denorm_min(),
      -std::numeric_limits<float>::denorm_min()};
  std::vector<float> input(size), output(size);
  for (size_t i = 0; i < size; ++i)
    input[i] = special && i % 31 < ieee.size()
                   ? ieee[i % 31]
                   : (static_cast<int>(i % 31) - 15) * 0.25f;
  queue.memcpy(x, input.data(), size * sizeof(float)).wait_and_throw();

  for (int round = 0; round < rounds; ++round) {
    for (int flagIndex = 0; flagIndex < 2; ++flagIndex) {
      const int flag = flagIndex ^ (round % 2);
      auto invoke = [&](int version) {
        uint64_t duration = 0;
        auto profile = version ? candidate::profile_specialized : baseline::profile_original;
        profile(&queue, grid, 1, 1, localX, localY, 1, x, y, n, flag, &duration);
        if (duration == 0)
          throw std::runtime_error("Missing device event duration");
        return duration;
      };
      for (int version = 0; version < 2; ++version) {
        queue.fill(y, sentinel, size).wait_and_throw();
        invoke(version);
        queue.memcpy(output.data(), y, size * sizeof(float)).wait_and_throw();
        for (size_t i = 0; i < size; ++i) {
          auto active = kind == "group" ? (i / tile) % 2 == 0
                      : kind == "varying" ? i % 2 == 0 : bool(flag);
          const float expected = i < size_t(n) ? reference(input[i], kind, active) : sentinel;
          if (!same(output[i], expected)) {
            std::cerr << "Incorrect result at " << i << " flag " << flag
                      << " version " << version << " expected " << expected
                      << " actual " << output[i] << '\n';
            return 4;
          }
        }
      }

      std::array<std::vector<uint64_t>, 2> events;
      for (int i = -16; i < repeats; ++i) {
        for (int j = 0; j < 2; ++j) {
          int version = j ^ ((i + 16 + round) % 2);
          auto ns = invoke(version);
          if (i >= 0)
            events[version].push_back(ns);
        }
      }
      for (int version = 0; version < 2; ++version) {
        std::cout << "{\"flag\":" << flag << ",\"round\":" << round
                  << ",\"enabled\":" << version << ",\"n\":" << n
                  << ",\"tile\":" << tile << ",\"grid\":" << grid
                  << ",\"local\":[" << localX << ',' << localY << "],\"special\":"
                  << special << ",\"elements_checked\":" << size
                  << ",\"samples_ns\":[";
        for (size_t index = 0; index < events[version].size(); ++index)
          std::cout << (index ? "," : "") << events[version][index];
        std::cout << "]}\n" << std::flush;
      }
    }
  }
  sycl::free(y, queue);
  sycl::free(x, queue);
}
