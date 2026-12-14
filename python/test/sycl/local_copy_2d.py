"""Emit a memcpy regression with two distinct, initialized local allocations."""
import argparse
from pathlib import Path
import re

from triton._C.libtriton import ir, sycl
from triton.backends.sycl.compiler import SYCLBackend


def source(dtype):
    return f"""
#offset = affine_map<(d0,d1,d2) -> (d0*133+d1*19+d2)>
#next = affine_map<(d0) -> (d0+399)>
module {{
  func.func @copy2d(%x: memref<*x{dtype}>, %y: memref<*x{dtype}>) {{
    %a = memref.alloc() : memref<7x19x{dtype}>
    %b = memref.alloc() : memref<7x19x{dtype}>
    %zero = arith.constant 0 : index
    %poison = arith.constant -123. : {dtype}
    %group = gpu.global_id x
    affine.for %r = 0 to 7 {{
      affine.for %c = 0 to 19 {{
        %i = affine.apply #offset(%group,%r,%c)
        %src = memref.reinterpret_cast %x to offset: [%i], sizes: [1], strides: [1]
          : memref<*x{dtype}> to memref<1x{dtype}, strided<[1], offset: ?>>
        %v = memref.load %src[%zero] : memref<1x{dtype}, strided<[1], offset: ?>>
        affine.store %v, %a[%r,%c] : memref<7x19x{dtype}>
        affine.store %poison, %b[%r,%c] : memref<7x19x{dtype}>
      }} {{sycl.parallel}}
    }} {{sycl.parallel}}
    memref.copy %a, %b : memref<7x19x{dtype}> to memref<7x19x{dtype}>
    memref.store %poison, %b[%zero,%zero] : memref<7x19x{dtype}>
    affine.for %r = 0 to 7 {{
      affine.for %c = 0 to 19 {{
        %i = affine.apply #offset(%group,%r,%c)
        %j = affine.apply #next(%i)
        %dst0 = memref.reinterpret_cast %y to offset: [%i], sizes: [1], strides: [1]
          : memref<*x{dtype}> to memref<1x{dtype}, strided<[1], offset: ?>>
        %dst1 = memref.reinterpret_cast %y to offset: [%j], sizes: [1], strides: [1]
          : memref<*x{dtype}> to memref<1x{dtype}, strided<[1], offset: ?>>
        %original = affine.load %a[%r,%c] : memref<7x19x{dtype}>
        %copied = affine.load %b[%r,%c] : memref<7x19x{dtype}>
        memref.store %original, %dst0[%zero] : memref<1x{dtype}, strided<[1], offset: ?>>
        memref.store %copied, %dst1[%zero] : memref<1x{dtype}, strided<[1], offset: ?>>
      }} {{sycl.parallel}}
    }} {{sycl.parallel}}
    return
  }}
}}
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('out', type=Path)
    args = parser.parse_args()
    context = ir.context()
    ir.load_dialects(context)
    sycl.load_dialects(context)
    for dtype in ('f32', 'f16'):
        target = args.out / dtype
        target.mkdir(parents=True, exist_ok=True)
        fixture = target / 'copy.memir'
        fixture.write_text(source(dtype))
        module = ir.parse_mlir_module(str(fixture), context)
        pm = ir.pass_manager(context)
        sycl.passes.memir.serial_half_copy_guard(pm)
        pm.run(module)
        code = SYCLBackend.emit_sycl(module, {}, None)
        match = re.search(r'for \(int64_t copy_linear.*\n'
                          r'\s*(var_\d+)\[copy_linear / 19\]\[copy_linear % 19\] = '
                          r'(var_\d+)\[copy_linear / 19\]\[copy_linear % 19\];\n'
                          r'\s*\}[^\n]*\n(?:[ \t]*//[^\n]*\n)?\s*item\.barrier', code)
        assert match and match[1] != match[2], code
        (target / 'copy.h').write_text(code + f'\n#define COPY_HALF {int(dtype == "f16")}\n')
        print(dtype, 'PASS', flush=True)


if __name__ == '__main__':
    main()
