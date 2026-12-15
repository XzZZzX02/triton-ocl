#include <algorithm>
#include <array>
#include <cstdint>
#include <iostream>
#include <stdexcept>
#include <string>
#include <type_traits>
#include <vector>
#include "kernel_pair.h"

namespace {
using Bits = std::conditional_t<Half, uint16_t, uint32_t>;
constexpr int Block = Batches * M * N;
constexpr Bits Sentinel = Bits(0x3555u);
constexpr Bits Fill = Bits(Half ? 0xc700u : 0xc0e00000u); // -7

int offset(int i, const int *s) {
  return i / Block * Pitch + i / (M * N) % Batches * s[0] +
         i / N % M * s[1] + i % N * s[2] + s[3];
}

Bits encoding(uint32_t i) {
  if constexpr (Half)
    return Bits(40503u * i + 13u);
  constexpr uint32_t specials[] = {0, 0x80000000, 1, 0x80000001, 0xff800000,
                                   0x7f800000, 0x7fc00999, 0x7fa11234};
  return i < 8 ? specials[i] : 2654435761u * i;
}
} // namespace

int main(int argc, char **argv) {
  if (argc != 10) return 2;
  const int grid = std::stoi(argv[1]), x = std::stoi(argv[2]),
            y = std::stoi(argv[3]), z = std::stoi(argv[4]),
            rounds = std::stoi(argv[5]), repeats = std::stoi(argv[6]);
  const std::string bounds = argv[7];
  const bool alias = bounds == "alias";
  const int flip = std::stoi(argv[8]);
  if (grid <= 0 || grid > 4096 || x <= 0 || y <= 0 || z <= 0 || rounds <= 0 ||
      repeats < 0 || (alias && repeats) || (flip != 0 && flip != 1)) return 2;
  const std::string layout = argv[9];
  int Y[] = {M*N, N, 1, 0};
  if (layout == "transpose") {
    Y[1] = 1;
    Y[2] = M;
  } else if (layout == "reverse") {
    Y[0] = -M*N;
    Y[1] = -N;
    Y[2] = -1;
  } else if (layout == "pad") {
    Y[0] = M*(N+3);
    Y[1] = N+3;
  } else if (layout == "skip") {
    Y[0] *= 3;
    Y[1] *= 3;
    Y[2] *= 3;
  } else if (layout == "zero") {
    Y[1] = Y[2] = 0;
  } else if (layout == "overlap") {
    Y[1] = N-1;
  } else if (layout == "interleave") {
    Y[0] = 2*M*N;
    // Consecutive coprime strides, with span less than 2*M*N even for tall tiles.
    Y[1] = M <= N ? M+1 : N;
    Y[2] = M <= N ? M : N+1;
  } else if (layout != "dense") return 2;
  const bool conflict = layout == "zero" || layout == "overlap";
  if (conflict && bounds != "unit" && bounds != "empty") return 2;
  const bool parallel = Scheduled && !conflict && x*y*z >= 32;
  Y[3] = std::max(0, -(Batches-1)*Y[0]) + std::max(0, -(M-1)*Y[1]) + std::max(0, -(N-1)*Y[2]);
  std::vector<bool> touched(Pitch);
  for (int i = 0; i < Block; ++i) {
    int src = offset(i, X), dst = offset(i, Y);
    if (src < 0 || src >= Pitch || dst < 0 || dst >= Pitch || (!conflict && touched[dst]))
      throw std::runtime_error("invalid test strides");
    touched[dst] = true;
  }
  const int elements = grid * Block;
  int readEnd = elements, writeEnd = elements;
  if (bounds == "tail") {
    readEnd -= 7;
    writeEnd -= 3;
  } else if (bounds == "unit") {
    readEnd = 0;
    writeEnd = 1;
  } else if (bounds == "empty") {
    readEnd = writeEnd = 0;
  } else if (bounds != "full" && !alias) return 2;
  std::vector<Bits> in(grid * Pitch + 7);
  for (size_t i = 0; i < in.size(); ++i) in[i] = encoding(i);
  std::vector<Bits> expected(in.size(), Sentinel), out(in.size());
  if (alias) expected = in;
  for (int i = 0; i < writeEnd; ++i) {
    if (Holes && i % 5 == 2) continue;
    expected.at(offset(i, Y)) = i < readEnd ? in.at(offset(i, X)) : Fill;
  }
  sycl::queue q{sycl::gpu_selector_v, sycl::property::queue::enable_profiling{}};
  Bits *input = sycl::malloc_device<Bits>(in.size(), q);
  Bits *output = alias ? input : sycl::malloc_device<Bits>(in.size(), q);
  if (!input || !output) throw std::runtime_error("allocation failed");
  static_assert(sizeof(Bits) == sizeof(baseline::Input) &&
                sizeof(Bits) == sizeof(microtile::Input));
  const auto bytes = in.size() * sizeof(Bits);
  q.memcpy(input, in.data(), bytes).wait_and_throw();
  auto invoke = [&](int variant) {
    uint64_t ns = 0;
    if (variant)
      microtile::microtile_profile_kernel(&q, grid, 1, 1, x, y, z,
          reinterpret_cast<microtile::Input *>(input),
          reinterpret_cast<microtile::Input *>(output), readEnd, writeEnd,
          Y[0], Y[1], Y[2], Y[3], &ns);
    else
      baseline::baseline_profile_kernel(&q, grid, 1, 1, x, y, z,
          reinterpret_cast<baseline::Input *>(input),
          reinterpret_cast<baseline::Input *>(output), readEnd, writeEnd,
          Y[0], Y[1], Y[2], Y[3], &ns);
    if (variant && selected != parallel) throw std::runtime_error("wrong kernel selected");
    if (!ns)
      throw std::runtime_error("Missing device event duration");
    return ns;
  };
  for (int round = 0; round < rounds; ++round) {
    std::array<std::vector<uint64_t>, 2> events;
    for (int i = 0; i < 2; ++i) {
      int variant = i ^ ((round + flip) & 1);
      if (alias) q.memcpy(input, in.data(), bytes).wait_and_throw();
      else q.fill(output, Sentinel, out.size()).wait_and_throw();
      invoke(variant);
      q.memcpy(out.data(), output, bytes).wait_and_throw();
      for (size_t j = 0; j < out.size(); ++j) {
        auto actual = out[j];
        auto want = expected[j];
        if (actual != want) {
          std::cerr << "Mismatch at " << j << ", variant " << variant
                    << ", actual bits " << actual << ", expected bits " << want << '\n';
          sycl::free(input, q);
          if (!alias) sycl::free(output, q);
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
                << ",\"layout\":\"" << layout << "\",\"parallel\":" << (i && parallel)
                << ",\"grid\":" << grid << ",\"local\":[" << x << ',' << y << ',' << z
                << "],\"bounds\":\"" << bounds << "\",\"elements_checked\":" << out.size()
                << ",\"samples_ns\":[";
      for (size_t j = 0; j < events[i].size(); ++j)
        std::cout << (j ? "," : "") << events[i][j];
      std::cout << "]}\n" << std::flush;
    }
  }
  sycl::free(input, q);
  if (!alias) sycl::free(output, q);
}
