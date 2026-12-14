#include <array>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <iostream>
#include <limits>
#include <stdexcept>
#include <string>
#include <type_traits>
#include <vector>

#include "kernel_pair.h"

namespace {
using Input = std::conditional_t<Half, uint16_t, float>;
constexpr float Sentinel = -999.0f;
constexpr std::array<uint16_t, 12> Ieee{0x8000, 0,      1,      0x8001,
                                        0x0400, 0x8400, 0x7bff, 0xfbff,
                                        0x7c00, 0xfc00, 0x7e00, 0xfe55};

#ifndef LAYOUT_GEOMETRY
constexpr int Batches = 1, Stages = 1;
constexpr std::array<int, 6> A{TA ? 1 : K, TA ? M : 1, 0, M * K, M * K, 0};
constexpr std::array<int, 6> B{TB ? 1 : N, TB ? K : 1, 0, K * N, K * N, 0};
constexpr std::array<int, 6> C{N, 1, 0, M * N, M * N, 0};
#endif

size_t address(const std::array<int, 6> &layout, int g, int stage, int batch,
               int row, int col) {
  return int64_t(g) * layout[4] + stage * layout[3] + batch * layout[2] +
         row * layout[0] + col * layout[1] + layout[5];
}

size_t storage(const std::array<int, 6> &layout, int grid) {
  return size_t(grid - 1) * layout[4] + Stages * layout[3];
}

float decodeHalf(uint16_t bits) {
  unsigned exp = (bits >> 10) & 31;
  unsigned frac = bits & 1023;
  float value = exp == 31 ? (frac ? std::numeric_limits<float>::quiet_NaN()
                                  : std::numeric_limits<float>::infinity())
                          : std::ldexp(float(exp ? 1024 + frac : frac),
                                       exp ? int(exp) - 25 : -24);
  return bits & 0x8000 ? -value : value;
}

Input makeInput(uint32_t &state, size_t index, bool special) {
  state = state * 1664525u + 1013904223u;
  unsigned v = state >> 17;
  uint16_t bits = (v & 0x3ffu) | (v & 1 ? 0x8000 : 0) | ((11 + v % 6) << 10);
  if (special && index % 127 < Ieee.size())
    bits = Ieee[index % 127];
  if constexpr (Half)
    return bits;
  else
    return decodeHalf(bits);
}

float valueOf(Input value) {
  if constexpr (Half)
    return decodeHalf(value);
  else
    return value;
}

std::vector<float> reference(const std::vector<Input> &a,
                             const std::vector<Input> &b, int grid, int m,
                             int n, int k) {
  std::vector<float> result(storage(C, grid) + 7, Sentinel);
  for (int g = 0; g < grid; ++g)
    for (int stage = 0; stage < Stages; ++stage)
      for (int bch = 0; bch < Batches; ++bch)
        for (int r = 0; r < m; ++r)
          for (int c = 0; c < n; ++c) {
            float sum = 0;
            for (int h = 0; h < K; ++h) {
              float x = h < k ? valueOf(a[address(A, g, stage, bch, r, h)]) : 0.0f;
              float y = h < k ? valueOf(b[address(B, g, stage, bch, h, c)]) : 0.0f;
              volatile float product = x * y;
              sum += product;
            }
            result[address(C, g, stage, bch, r, c)] = sum;
        }
  return result;
}

bool equal(float actual, float expected) {
  return std::isnan(expected)
             ? std::isnan(actual)
             : std::memcmp(&actual, &expected, sizeof(float)) == 0;
}

template <typename T> class DeviceBuffer {
public:
  DeviceBuffer(size_t size, sycl::queue &q)
      : queue(q), ptr(sycl::malloc_device<T>(size, queue)) {
    if (!ptr)
      throw std::runtime_error("USM allocation failed");
  }
  DeviceBuffer(const DeviceBuffer &) = delete;
  DeviceBuffer &operator=(const DeviceBuffer &) = delete;
  ~DeviceBuffer() { sycl::free(ptr, queue); }
  T *get() const { return ptr; }

private:
  sycl::queue &queue;
  T *ptr;
};
} // namespace

int main(int argc, char **argv) {
  if (argc != 10)
    return 2;
  int grid = std::stoi(argv[1]), x = std::stoi(argv[2]), y = std::stoi(argv[3]);
  int z = std::stoi(argv[4]), rounds = std::stoi(argv[5]),
      repeats = std::stoi(argv[6]);
  std::string bounds = argv[7];
  std::string data = argv[8];
  bool flip = std::stoi(argv[9]);
  if (grid <= 0 || x <= 0 || y <= 0 || z <= 0 || rounds <= 0 || repeats < 0 ||
      (data != "finite" && data != "ieee"))
    return 2;
  int m = M, n = N, k = K;
  if (bounds == "tail") {
    m -= 1;
    n -= 3;
    k -= 1;
  } else if (bounds == "empty") {
    m = 0;
    k = 0;
  } else if (bounds == "unit") {
    m = n = k = 1;
  } else if (bounds != "full") {
    return 2;
  }
  bool special = data == "ieee";
  std::vector<Input> a(storage(A, grid)), b(storage(B, grid));
  uint32_t seed = 906;
  for (size_t i = 0; i < a.size(); ++i)
    a[i] = makeInput(seed, i, special);
  for (size_t i = 0; i < b.size(); ++i)
    b[i] = makeInput(seed, i + 43, special);
  auto expected = reference(a, b, grid, m, n, k);
  sycl::queue queue{sycl::gpu_selector_v,
                    sycl::property::queue::enable_profiling{}};
  DeviceBuffer<Input> devA(a.size(), queue), devB(b.size(), queue);
  DeviceBuffer<float> devC(expected.size(), queue);
  static_assert(sizeof(Input) == sizeof(baseline::Input) &&
                sizeof(Input) == sizeof(microtile::Input));
  queue.memcpy(devA.get(), a.data(), a.size() * sizeof(Input)).wait_and_throw();
  queue.memcpy(devB.get(), b.data(), b.size() * sizeof(Input)).wait_and_throw();
  std::vector<float> output(expected.size());
  auto invoke = [&](int variant) {
    uint64_t ns = 0;
    if (variant)
      microtile::microtile_profile_kernel(
          &queue, grid, 1, 1, x, y, z,
          reinterpret_cast<microtile::Input *>(devA.get()),
          reinterpret_cast<microtile::Input *>(devB.get()), devC.get(), m, n, k,
          &ns);
    else
      baseline::baseline_profile_kernel(
          &queue, grid, 1, 1, x, y, z,
          reinterpret_cast<baseline::Input *>(devA.get()),
          reinterpret_cast<baseline::Input *>(devB.get()), devC.get(), m, n, k,
          &ns);
    if (!ns)
      throw std::runtime_error("Missing device event duration");
    return ns;
  };
  for (int round = 0; round < rounds; ++round) {
    for (int i = 0; i < 2; ++i) {
      int variant = i ^ ((round + int(flip)) % 2);
      queue.fill(devC.get(), Sentinel, expected.size()).wait_and_throw();
      invoke(variant);
      queue.memcpy(output.data(), devC.get(), output.size() * sizeof(float))
          .wait_and_throw();
      for (size_t j = 0; j < output.size(); ++j)
        if (!equal(output[j], expected[j])) {
          std::cerr << "Mismatch at " << j << ", variant " << variant
                    << ", actual " << output[j] << ", expected " << expected[j]
                    << '\n';
          return 4;
        }
    }
    std::array<std::vector<uint64_t>, 2> events;
    for (int i = -16; repeats && i < repeats; ++i)
      for (int j = 0; j < 2; ++j) {
        int variant = j ^ ((i + 16 + round + int(flip)) % 2);
        auto ns = invoke(variant);
        if (i >= 0)
          events[variant].push_back(ns);
      }
    for (int variant = 0; variant < 2; ++variant) {
      std::cout << "{\"enabled\":" << variant << ",\"round\":" << round
                << ",\"grid\":" << grid << ",\"local\":[" << x << ',' << y
                << ',' << z << "],\"bounds\":\"" << bounds << "\",\"data\":\""
                << data << "\",\"elements_checked\":" << expected.size()
                << ",\"samples_ns\":[";
      for (size_t i = 0; i < events[variant].size(); ++i)
        std::cout << (i ? "," : "") << events[variant][i];
      std::cout << "]}\n" << std::flush;
    }
  }
}
