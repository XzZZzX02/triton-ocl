"""Exercise the terminal-copy proof in isolation and after rescheduling."""
import json
from pathlib import Path
import sys

from terminal_store_contracts import source
from triton._C.libtriton import ir, sycl
from triton.backends.sycl.compiler import SYCLOptions

KEY = 'small_tile_store'
MARK = 'sycl.' + KEY
LARGE = 'terminal_store_distribution'
DIST = 'work_distribution'


def sample(shape=(8, 16), strides=(16, 1), bits=32, variant='plain'):
    module = source(shape, strides, bits, variant)
    dtype = 'f16' if variant == 'narrow' else 'f32'
    mem = 'memref<' + 'x'.join(map(str, shape)) + 'x' + dtype + '>'
    ivs = ','.join(f'%piv{i}' for i in range(len(shape)))
    term = '%seed' if dtype == 'f16' else '%product'
    compute = f"""
      %sum = scf.for %h = %zero to %bound step %unit iter_args(%carry = %seed) -> ({dtype}) {{
        %a = memref.load %lhs[%h] : memref<128xf16>
        %b = memref.load %rhs[%h] : memref<128xf16>
        %x = arith.extf %a : f16 to f32
        %y = arith.extf %b : f16 to f32
        %product = arith.mulf %x, %y : f32
        %next = arith.addf %carry, {term} : {dtype}
        scf.yield %next : {dtype}
      }}
      memref.store %sum,%local[{ivs}] : {mem}
    """
    for i, extent in reversed(list(enumerate(shape))):
        compute = f'affine.for %piv{i} = 0 to {extent} {{\n{compute}\n}} {{sycl.parallel}}'
    compute = f"""%seed = arith.constant 1.0 : {dtype}
    %lhs = memref.alloc() : memref<128xf16>
    %rhs = memref.alloc() : memref<128xf16>
    %bound = arith.constant 64 : index
    %unit = arith.constant 1 : index
    {compute}
    """
    module = module.replace('affine.for %d0', compute + 'affine.for %d0')
    lines = module.splitlines()
    for i, line in enumerate(lines):
        if variant != 'unmasked' and 'memref.store %value,' in line:
            lines[i] = 'scf.if %flag {\n' + line + '\n}'
    return '\n'.join(lines)


def main(folder):
    folder.mkdir(parents=True)
    path = folder / 'test.mlir'
    rows = []
    ctx = ir.context()
    ir.load_dialects(ctx)
    sycl.load_dialects(ctx)

    def apply(src, *order):
        path.write_text(src)
        mod = ir.parse_mlir_module(str(path), ctx)
        pm = ir.pass_manager(ctx)
        for step in order:
            getattr(sycl.passes.memir, step)(pm)
        pm.run(mod)
        return str(mod)

    def check(name, src, expected):
        before = apply(src)
        out = apply(src, KEY)
        assert out.count(MARK) == expected and (before != out) == expected, name
        assert out.count('sycl.distribution_depth') == out.count('gpu.barrier') == expected, name
        assert out.count('scf.if') == before.count('scf.if')
        assert out == apply(src, KEY, KEY) == apply(src, DIST, KEY) == apply(src, KEY, DIST)
        assert apply(src, LARGE, KEY) == apply(src, KEY, LARGE), name
        assert apply(src, LARGE, KEY).count('sycl.' + LARGE) == apply(src, LARGE).count('sycl.' + LARGE)
        rows.append(dict(case=name, enabled=expected, status='PASS'))

    for n in (31, 32, 33, 63, 64, 65, 127, 128, 129):
        check(f'count-{2*n}', sample((2, n), (n, 1)), 128 <= 2*n < 256)
    for shape in ((7, 9), (5, 13), (3, 43), (15, 17), (16, 16)):
        check(str(shape), sample(shape, (shape[1], 1)), 128 <= shape[0]*shape[1] < 256)
    for strides in ((16, 1), (17, 1), (1, 8), (-16, 1), (16, -1), (35, 2),
                    (0, 1), (1, 1), (4, 1), (1 << 30, 1)):
        offsets = {(i*strides[0]+j*strides[1]) % (1 << 32) for i in range(8) for j in range(16)}
        check('strides-' + str(strides), sample(strides=strides), len(offsets) == 128)
    check('rank3', sample((2, 4, 16), (64, 16, 1)), True)
    check('rank1', sample((128,), (1,)), False)
    check('rank4', sample((2, 2, 4, 8), (64, 32, 8, 1)), False)
    check('pointer-byte-wrap', sample(strides=(1 << 61, 1), bits=64), False)
    check('unmasked', sample(variant='unmasked'), False)
    for length in (1, 16, 31, 32, 33, 48, 63, 64, 65, 96):
        check(f'reduction-{length}', sample().replace('constant 64 : index', f'constant {length} : index'),
              length >= 64)
    for factor in (2, 4, 8):
        expanded = sample().replace('%unit = arith.constant 1', f'%unit = arith.constant {factor}')
        check(f'missing-updates-{factor}', expanded, False)
        body = ['%next = arith.addf %carry, %product : f32']
        prev = '%next'
        for step in range(1, factor):
            body.append(f'%update{step} = arith.addf {prev}, %product : f32')
            prev = f'%update{step}'
        expanded = expanded.replace(body[0], '\n'.join(body)).replace('yield %next', 'yield ' + prev)
        check(f'expanded-{factor}', expanded, True)
        check(f'short-expanded-{factor}', expanded.replace('constant 64 : index', 'constant 32 : index'), False)
        check(f'partial-expanded-{factor}', expanded.replace('constant 64 : index', 'constant 65 : index'), False)
    serial = '''%input = memref.reinterpret_cast %output to offset: [0], sizes: [1], strides: [1]
               : memref<*xf32> to memref<1xf32>
               %read = memref.load %input[%zero] : memref<1xf32>'''
    check('serial-input', sample().replace('%lhs =', serial + '\n%lhs ='), False)
    for variant in ('dynamic_stride', 'modulo', 'select', 'trunc8', 'thread', 'external_read',
                    'extra_store', 'nontemporal', 'unknown_attr', 'nested', 'following_read',
                    'prior_write', 'dynamic_bound', 'step2', 'narrow', 'escape'):
        check(variant, sample(variant=variant), False)
    for name, old, new in (
        ('bad-producer', '%local[%piv0,%piv1]', '%local[%piv0,%piv0]'),
        ('native-multiply', 'arith.mulf %x, %y', 'arith.mulf %seed, %seed'),
        ('mixed-multiply', 'arith.mulf %x, %y', 'arith.mulf %x, %seed'),
        ('unused-carry', 'arith.addf %carry,', 'arith.addf %seed,'),
        ('nonzero-lower', '%h = %zero', '%h = %unit'),
        ('producer-tail', '%piv1 = 0 to 16', '%piv1 = 0 to 15'),
        ('unforwarded', '%carry = %seed', '%carry = %initial'),
        ('extra-fill', 'affine.for %piv0', 'memref.store %seed,%local[%zero,%zero] : memref<8x16xf32>\naffine.for %piv0'),
        ('private', 'memref.alloc()', 'memref.alloc() {sycl.thread_private}'),
        ('wrong-index', '%local[%d0,%d1]', '%local[%d0,%d0]'),
        ('volatile', '}\n      \n      return', '} {sycl.scalar_memory_volatile}\n      \n      return'),
        ('conversion', '%value,%view', '%neg,%view'),
        ('partial', '8x16xf32', '8x17xf32'),
    ):
        text = sample()
        assert old in text, name
        if name == 'unforwarded':
            text = text.replace('%sum = scf.for',
                                '%initial = memref.load %local[%piv0,%piv1] : memref<8x16xf32>\n%sum = scf.for')
        if name == 'conversion':
            text = text.replace('scf.if', '%neg = arith.negf %value : f32\nscf.if')
        check(name, text.replace(old, new), False)
    forged = sample(strides=(1, 1))
    pos = forged.rfind('}\n      ')
    assert pos >= 0
    forged = forged[:pos+1] + ' {sycl.small_tile_store, sycl.distribute, sycl.distribution_depth = 2 : i64}' + forged[pos+1:]
    for step in (KEY, DIST):
        assert apply(forged, step) == apply(sample(strides=(1, 1)))
        rows.append(dict(case='stale-' + step, enabled=False, status='PASS'))
    assert not SYCLOptions().small_tile_store
    assert len({SYCLOptions(small_tile_store=x, terminal_store_distribution=y).hash()
                for x in (False, True) for y in (False, True)}) == 4
    (folder / 'results.json').write_text(json.dumps(rows, indent=2) + '\n')
    print(f'Passed {len(rows)} cases and cache isolation')


if __name__ == '__main__':
    main(Path(sys.argv[1]))
