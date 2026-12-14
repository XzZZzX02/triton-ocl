"""Generate guarded conversion pairs and prove that arithmetic kernels fall back."""
import argparse
from itertools import product
import json
from pathlib import Path
import re
import sys

import triton
import triton.language as tl
from triton._C.libtriton import ir, sycl
from triton.backends.sycl.compiler import SYCLBackend, SYCLOptions

from fp_contract_contracts import source as product_ir
from full_stack_ablation import ALL
from register_accumulator import Tensor, kernel

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "matmul-microtile"))
from prepare import fingerprint, pair_header

MARKER = "sycl.exact_half_widening"
HELPER = "triton_sycl_exact_half_widen("
STAGING = "sycl.cooperative_load_staging"
TERMINAL = "sycl.terminal_store_distribution"
DISTRIBUTED = "sycl.distribute, sycl.distribution_depth = 1 : i64"


@triton.jit
def offset(row, col, M: tl.constexpr, N: tl.constexpr, STRIDE: tl.constexpr,
           TRANSPOSE: tl.constexpr):
    i = col * M + row if TRANSPOSE else row * N + col
    if STRIDE < 0:
        i = i - (M * N - 1)
    return i * STRIDE


@triton.jit(do_not_specialize=["n"])
def convert(x, y, n, M: tl.constexpr, N: tl.constexpr, XS: tl.constexpr,
            YS: tl.constexpr, XT: tl.constexpr, YT: tl.constexpr):
    g = tl.program_id(0) * (M * N)
    if N == 1:
        r = tl.arange(0, M)
        c = 0
    else:
        r = tl.arange(0, M)[:, None]
        c = tl.arange(0, N)[None, :]
    valid = g + r * N + c < n
    a = tl.load(x + g * (XS if XS >= 0 else -XS) + offset(r, c, M, N, XS, XT), valid, 0.)
    tl.store(y + g * (YS if YS >= 0 else -YS) + offset(r, c, M, N, YS, YT), a.to(tl.float32), valid)


COPY = """module {
  func.func @test(%x: memref<*xf16>, %y: memref<*xf32>) {
    %i = arith.constant 0 : index
    %a = memref.reinterpret_cast %x to offset: [0], sizes: [1], strides: [1]
      : memref<*xf16> to memref<1xf16>
    %v = memref.load %a[%i] : memref<1xf16>
    %r = arith.extf %v : f16 to f32
    %b = memref.reinterpret_cast %y to offset: [0], sizes: [1], strides: [1]
      : memref<*xf32> to memref<1xf32>
    memref.store %r, %b[%i] : memref<1xf32>
    return
  }
}
"""

STAGED_COPY = """module {
  func.func @test(%x: memref<*xf16>, %y: memref<*xf32>) {
    %i = arith.constant 0 : index
    %tmp = memref.alloc() : memref<256xf16>
    affine.for %j = 0 to 256 {
      %a = memref.reinterpret_cast %x to offset: [%j], sizes: [1], strides: [1]
        : memref<*xf16> to memref<1xf16, strided<[1], offset: ?>>
      %v = memref.load %a[%i] : memref<1xf16, strided<[1], offset: ?>>
      affine.store %v, %tmp[%j] : memref<256xf16>
    } {""" + f"{STAGING}, {DISTRIBUTED}" + """}
    gpu.barrier
    affine.for %k = 0 to 256 {
      %v = memref.load %tmp[%k] : memref<256xf16>
      %r = arith.extf %v : f16 to f32
      %b = memref.reinterpret_cast %y to offset: [%k], sizes: [1], strides: [1]
        : memref<*xf32> to memref<1xf32, strided<[1], offset: ?>>
      memref.store %r, %b[%i] : memref<1xf32, strided<[1], offset: ?>>
    } {""" + f"{DISTRIBUTED}, {TERMINAL}" + """}
    return
  }
}
"""


def distributed_phases(text, marker):
    # MEMIR prints attributes on the same line, in order. A staging marker
    # alone does not mean work distribution succeeded.
    return sum(bool(re.search(r"\bsycl\.distribute, sycl\.distribution_depth = [1-9][0-9]* : i64", line))
               for line in text.splitlines() if marker in line)


def strip_marker(text):
    return text.replace(" {" + MARKER + "}", "").replace(MARKER + ", ", "")


def source(compiled):
    code = compiled.asm["sycl"]
    return code.decode() if isinstance(code, bytes) else code


def contracts(out):
    ctx = ir.context()
    ir.load_dialects(ctx)
    sycl.load_dialects(ctx)
    fixture = out / "contract.mlir"

    def run(text, times):
        fixture.write_text(text)
        mod = ir.parse_mlir_module(str(fixture), ctx)
        pm = ir.pass_manager(ctx)
        sycl.passes.memir.fp_contract_guard(pm)
        for _ in range(times):
            sycl.passes.memir.exact_half_widening(pm)
        pm.run(mod)
        return mod, str(mod)

    rows = []

    def check(name, text, count, clean=None):
        off, before = run(text if clean is None else clean, 0)
        on, after = run(text, 1)
        assert after == run(text, 2)[1], name
        assert after.count(MARKER) == count, (name, after)
        assert strip_marker(after) == before, (name, before, after)
        a, b = (SYCLBackend.emit_sycl(m, {}, None) for m in (off, on))
        assert HELPER not in a and b.count(HELPER) == (count + 1 if count else 0), name
        assert (a == b) == (count == 0), name
        rows.append(dict(case=name, markers=count, status="PASS"))

    def marked(text):
        return text.replace("%v : f16 to f32", "%v {" + MARKER + "} : f16 to f32")

    check("direct_external", COPY, 0)
    check("staged_memref_load", STAGED_COPY, 1)
    check("staged_affine_load", STAGED_COPY.replace("memref.load %tmp", "affine.load %tmp"), 1)
    check("no_staging", STAGED_COPY.replace(f"{STAGING}, ", ""), 0)
    check("staging_hint_only", STAGED_COPY.replace(f"{STAGING}, {DISTRIBUTED}", STAGING), 0)
    no_terminal = STAGED_COPY.replace(f"{DISTRIBUTED}, {TERMINAL}", TERMINAL)
    check("terminal_hint_only", no_terminal, 0)
    check("no_terminal", STAGED_COPY.replace(f", {TERMINAL}", ""), 0)
    check("stale_widening_marker", marked(no_terminal), 0, no_terminal)
    check("stale_distribution_depth", STAGED_COPY.replace(f"{DISTRIBUTED}, {TERMINAL}",
                                                            f"{DISTRIBUTED}, {TERMINAL}".replace("1 : i64", "2 : i64")), 0)
    wrong_slot = STAGED_COPY.replace("    gpu.barrier", """    %other = memref.alloc() : memref<256xf16>
    affine.for %j = 0 to 256 {
      %v = affine.load %tmp[%j] : memref<256xf16>
      affine.store %v, %other[%j] : memref<256xf16>
    }
    gpu.barrier""").replace("memref.load %tmp[%k]", "memref.load %other[%k]")
    check("unrelated_staged_slot", wrong_slot, 0)
    mixed = STAGED_COPY.replace("    return", "    %f = arith.constant 0.0 : f32\n    %s = arith.addf %f, %f : f32\n    return")
    check("mixed_compute", mixed, 0)
    check("duplicate_use", STAGED_COPY.replace("      memref.store %r", "      %s = arith.addf %r, %r : f32\n      memref.store %r"), 0)
    check("local_f32", COPY.replace("%b = memref.reinterpret_cast %y to offset: [0], sizes: [1], strides: [1]\n"
                                    "      : memref<*xf32> to memref<1xf32>",
                                    "%b = memref.alloc() : memref<1xf32>"), 0)
    check("explicit_rounding", STAGED_COPY.replace("%v : f16 to f32", "%v {sycl.rounding = 1 : i32} : f16 to f32"), 0)
    check("bf16", COPY.replace("f16", "bf16"), 0)
    check("f64_destination", COPY.replace("f32", "f64"), 0)
    for a, b, dst in (("f16", "f16", "f32"), ("f16", "f32", "f32"), ("bf16", "bf16", "f32"),
                      ("f32", "f32", "f64"), ("f32", "f32", "f32")):
        check(f"product_{a}_{b}_{dst}", product_ir(a, b, dst), 0)
    assert not SYCLOptions().exact_half_widening
    assert SYCLOptions().hash() != SYCLOptions(exact_half_widening=True).hash()
    rows.append(dict(case="independent_cache_key", status="PASS"))
    return rows


def fallback_dots():
    for layout, tile, factor in product(("NN", "NT", "TN", "TT"), (0, 1, 2), (1, 4)):
        m, n, k = 16, 32, 32
        x, y, z = Tensor([0.] * (3*m*k), True), Tensor([0.] * (3*k*n), True), Tensor([0.] * (3*m*n))
        opts = ALL | dict(matmul_register_tiling=tile > 0, matmul_microtile=tile == 2,
                          reduction_unroll=factor)
        before, after = [kernel.warmup(x, y, z, m-1, n-3, k-1, M=m, N=n, K=k, BATCH=3,
                                       TA=layout[0] == "T", TB=layout[1] == "T",
                                       grid=(3,), **opts, exact_half_widening=on)
                         for on in (False, True)]
        mem = str(before.asm["memir"])
        assert ("sycl.register_tile = 4" in mem) == (tile > 0)
        assert ("sycl.register_tile_rows" in mem) == (tile == 2)
        assert ("sycl.ordered_reduction_unroll" in mem) == (factor > 1)
        assert mem == str(after.asm["memir"])
        assert source(before) == source(after) and HELPER not in source(after)
        yield dict(case="dot_fallback", layout=layout, tile=tile, factor=factor, status="PASS")


PILOT = [
    ("linear256", 256, 1, 1, 1, False, False),
    ("strided128", 128, 1, 3, 1, False, False),
    ("reverse512", 512, 1, -1, 1, False, False),
    ("transpose16x32", 16, 32, 1, 1, True, False),
]
EXTENDED = [
    ("linear2048", 2048, 1, 1, 1, False, False),
    ("strided1024", 1024, 1, 2, 3, False, False),
    ("broadcast256", 256, 1, 0, 1, False, False),
    ("transpose32x16", 32, 16, 1, -1, False, True),
    ("transpose8x64", 8, 64, 3, 2, True, True),
    ("linear64", 64, 1, 1, 1, False, False),
]


def conversions(out, suite):
    for name, m, n, xs, ys, xt, yt in PILOT if suite == "pilot" else EXTENDED:
        x, y = Tensor([0.] * (3*m*n*max(abs(xs), 1)), True), Tensor([0.] * (3*m*n*abs(ys)))
        tested = {}

        def compile_at(widen, stage, store):
            flags = (widen, stage, store)
            if flags not in tested:
                opts = ALL | dict(cooperative_load_staging=stage, terminal_store_distribution=store,
                                  exact_half_widening=widen)
                compiled = convert.warmup(x, y, 3*m*n-3, M=m, N=n, XS=xs, YS=ys,
                                          XT=xt, YT=yt, grid=(3,), **opts)
                mem = str(compiled.asm["memir"])
                code = source(compiled)
                counts = dict(widen=mem.count(MARKER), staging=distributed_phases(mem, STAGING),
                              store=distributed_phases(mem, TERMINAL))
                active = bool(widen and counts["staging"] and counts["store"])
                assert counts["widen"] == int(active), (name, flags, mem)
                assert code.count(HELPER) == (2 if active else 0), (name, flags, counts)
                tested[flags] = (mem, code, dict(flags=list(flags), markers=counts, source_sha256=fingerprint(code)))
            return tested[flags]

        geometry = (f"constexpr int Rows={m}, Cols={n}, InStride={xs}, OutStride={ys};\n"
                    f"constexpr bool InTranspose={str(xt).lower()}, OutTranspose={str(yt).lower()};")
        plans = [("widen", "full", (0,1,1), (1,1,1)), ("widen", "plain", (0,0,0), (1,0,0))]
        if name in ("linear256", "transpose16x32", "strided1024"):
            plans += [("widen", "no-stage", (0,0,1), (1,0,1)),
                      ("widen", "no-store", (0,1,0), (1,1,0))]
            for w in (0, 1):
                plans += [("staging", f"w{w}", (w,0,1), (w,1,1)),
                          ("store", f"w{w}", (w,1,0), (w,1,1))]
        for axis, context, base, enabled in plans:
            variants = [compile_at(*opts) for opts in (base, enabled)]
            if axis == "widen":
                assert variants[0][0] == strip_marker(variants[1][0]), (name, context)
                assert (variants[0][1] != variants[1][1]) == bool(variants[1][2]["markers"][axis]), (name, context)
            else:
                assert variants[0][2]["markers"][axis] == 0 < variants[1][2]["markers"][axis], (name, context, variants[1][0])
            case = f"{name}-{axis}-{context}"
            target = out / case
            target.mkdir()
            for label, (mem, code, _) in zip(("baseline", "candidate"), variants, strict=True):
                (target / f"{label}.memir").write_text(mem)
                (target / f"{label}.sycl").write_text(code)
            (target / "kernel_pair.h").write_text(pair_header(
                [v[1] for v in variants], 1, 1, 1, False, False, True, geometry, "convert"))
            print(case, [v[2]["markers"] for v in variants], flush=True)
            yield dict(case=case, axis=axis, context=context, tile=[m, n], input_stride=xs,
                       output_stride=ys, transpose=[xt, yt], variants=[v[2] for v in variants])


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("out", type=Path)
    p.add_argument("--suite", choices=("pilot", "extended"), default="pilot")
    p.add_argument("--contracts-only", action="store_true")
    args = p.parse_args()
    args.out.mkdir(parents=True)
    rows = contracts(args.out) + list(fallback_dots())
    (args.out/"contracts.json").write_text(json.dumps(rows, indent=2) + "\n")
    print(f"{len(rows)} frontend contracts passed", flush=True)
    if not args.contracts_only:
        manifest = list(conversions(args.out, args.suite))
        (args.out/"manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")


if __name__ == "__main__":
    main()
