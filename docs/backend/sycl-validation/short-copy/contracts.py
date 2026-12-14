"""Check short copies structurally, including schedule composition and stale requests."""
import itertools
import json
from pathlib import Path
import subprocess
import sys

from cooperative_staging_contracts import source as stage
from terminal_store_contracts import source as terminal
import triton._C as tc
from triton._C.libtriton import ir, sycl
from triton.backends.sycl.compiler import SYCLOptions

COPY = 'short_copy_distribution'
DIST = 'work_distribution'
GUARD = 'serial_half_copy_guard'
OTHER = ('cooperative_load_staging', DIST, 'terminal_store_distribution', 'half_store_distribution',
         'small_tile_store', 'small_tile_staging', 'vector_memory')


def fixture(m=4, n=32, strides=None, output='plain', half=False, bits=32, **kw):
    prefix = stage(m=m, n=n, **kw).split('      return')[0]
    prefix = prefix.replace('16x32xf32', f'{m}x{n}xf32').replace(
        '%input: memref<*xf32>', '%input: memref<*xf32>, %output: memref<*xf32>, %base:i32, %step:i32')
    tail = terminal((m, n), strides or (n, 1), bits, output).split('%local = memref.alloc()')[1].split('\n', 1)[1]
    lines = tail.replace('%local', '%out').splitlines()
    for i, line in enumerate(lines):
        if 'memref.store %value,' in line:
            lines[i] = 'scf.if %flag {\n' + line + '\n}'
    src = 'module {\n' + prefix + '  %base64 = arith.extsi %base : i32 to i64\n' + '\n'.join(lines)
    return src.replace('f32', 'f16') if half else src


def main(out):
    out.mkdir(parents=True)
    path = out / 'case.mlir'
    ctx = ir.context()
    ir.load_dialects(ctx)
    sycl.load_dialects(ctx)
    rows = []

    def apply(src, *passes):
        path.write_text(src)
        mod = ir.parse_mlir_module(str(path), ctx)
        pm = ir.pass_manager(ctx)
        for name in passes:
            getattr(sycl.passes.memir, name)(pm)
        pm.run(mod)
        return str(mod)

    def check(case, src, expected, combine=False):
        before = apply(src)
        after = apply(src, COPY)
        assert after.count('sycl.short_copy_input') == after.count('sycl.short_copy_output') == expected, case
        assert after.count('sycl.short_copy_min_group = 32 : i64') == expected, case
        assert after.count('sycl.distribution_depth') == 2 * expected and (before != after) == expected, case
        assert after.count('scf.if') == before.count('scf.if')
        assert after == apply(src, COPY, COPY) == apply(src, DIST, COPY) == apply(src, COPY, DIST), case
        assert apply(src, COPY, GUARD) == apply(src, COPY, GUARD, DIST, COPY, GUARD), case
        if combine:
            assert apply(src, COPY, *OTHER, GUARD) == apply(src, *OTHER, COPY, GUARD), case
            assert apply(src, COPY, GUARD).count('sycl.scalar_half_bits') == 2 * int(expected and 'xf16>' in src)
        rows.append(dict(case=case, active=bool(expected), composed=combine, status='PASS'))

    for half in (False, True):
        data = 'half' if half else 'float'
        caller = '''func.func @caller(%p: memref<*xf32>, %n:i32, %l:index, %f:i1) {
          func.call @stage(%p, %p, %n, %n, %l, %f) : (memref<*xf32>, memref<*xf32>, i32, i32, index, i1) -> ()
          return
        }'''
        if half:
            caller = caller.replace('f32', 'f16')
        check(f'{data}-called-function', fixture(half=half)[:-1] + caller + '}', False)
        for m, n in ((7, 9), (8, 8), (5, 13), (4, 32), (15, 17), (16, 16), (2, 129)):
            check(f'{data}-{m}x{n}', fixture(m, n, half=half), 64 <= m*n < 256, True)
        for r, c in itertools.product((0, 1, 4, 5, 31, 32, 33, -32, 65, 1 << 30), (1, -1, 2, 4, -4)):
            offsets = {(i*r+j*c) % (1 << 32) for i in range(4) for j in range(32)}
            check(f'{data}-stride-{r}-{c}', fixture(strides=(r, c), half=half), len(offsets) == 128)
        for key in ('partial', 'duplicate', 'local_read', 'extra_store', 'escape', 'dynamic', 'nested', 'unknown',
                    'input_alias', 'step', 'masked'):
            value = 2 if key == 'step' else key != 'masked'
            check(f'{data}-input-{key}', fixture(half=half, **{key: value}), False)
        # The shared address analyzer deliberately rejects widths below 32.
        check(f'{data}-truncated-unique', fixture(half=half, output='trunc8'), False)
        check(f'{data}-truncated-collision', fixture(half=half, strides=(128, 1), output='trunc8'), False)
        check(f'{data}-wrap32', fixture(half=half, strides=(1 << 31, 1)), False)
        for key in ('dynamic_stride', 'modulo', 'select', 'thread', 'external_read', 'extra_store',
                    'nontemporal', 'unknown_attr', 'nested', 'following_read', 'prior_write', 'dynamic_bound', 'step2'):
            check(f'{data}-output-{key}', fixture(half=half, output=key), False)
        check(f'{data}-byte-wrap', fixture(strides=(1 << 62, 1), bits=64, half=half), False)
        # Hoisting a broadcast view is legal only if its address is uniform.
        src = fixture(half=half)
        view = next(line for line in src.splitlines() if '%view = memref.reinterpret_cast %input' in line)
        hoisted = view.replace('%view', '%common').replace('%idx', '%zero')
        src = src.replace(view, '').replace('affine.for %r', hoisted + '\n      affine.for %r')
        src = src.replace('%x = memref.load %view', '%x = memref.load %common')
        check(f'{data}-broadcast', src, True, True)
        thread = '%lane = gpu.thread_id x\n' + hoisted.replace('%zero', '%lane')
        check(f'{data}-varying-address', src.replace(hoisted, thread), False)
        for dim in ('input', 'output'):
            src = fixture(half=half)
            pos = src.index('\n        affine.for %c') if dim == 'input' else src.index('affine.for %d1')
            end = src.index('\n      }', pos) if dim == 'input' else src.rindex('\n}\n      ')
            src = src[:end] + ' {sycl.scalar_memory_volatile}' + src[end:]
            check(f'{data}-{dim}-volatile', src, False)
        for name, old, new in (
            ('wrong-read', '%out[%d0,%d1]', '%out[%d0,%d0]'),
            ('private', 'memref.alloc()', 'memref.alloc() {sycl.thread_private}'),
            ('intervening', 'affine.for %d0', 'func.call @side_effect() : () -> ()\naffine.for %d0'),
            ('input-attrs', '%view[%zero] :', '%view[%zero] {nontemporal = true} :'),
            ('output-size', '%d1 = 0 to 32', '%d1 = 0 to 31'),
            ('reused', 'affine.for %d0', 'memref.store %other,%out[%zero,%zero] : memref<4x32xf32>\naffine.for %d0'),
        ):
            src = fixture(half=half)
            assert old in src, name
            check(f'{data}-{name}', src.replace(old, new.replace('f32', 'f16') if half else new), False)
    for source in (fixture(strides=(16, 1)), fixture(duplicate=True)):
        attrs = ', sycl.distribute, sycl.distribution_depth = 2 : i64}'
        tagged = source.replace('}\n  %base64', '} {sycl.short_copy_input' + attrs + '\n  %base64')
        pos = tagged.rfind('}\n      ')
        tagged = tagged[:pos+1] + ' {sycl.short_copy_output' + attrs + tagged[pos+1:]
        assert tagged.count('sycl.short_copy') == 2
        tagged = tagged.replace('%flag: i1) {', '%flag: i1) attributes {sycl.short_copy_min_group = 32 : i64} {')
        assert 'sycl.short_copy_min_group' in tagged
        for p in (COPY, DIST):
            assert apply(tagged, p) == apply(source)
            rows.append(dict(case=f'stale-{p}-{len(rows)}', active=False, status='PASS'))
    translator = Path(tc.__path__[0]) / 'triton-sycl-translate'
    src = apply(fixture().replace('func.func private @side_effect()', ''), COPY)
    for name, old, new in (
        ('reference', '', ''),
        ('missing-output', 'sycl.short_copy_output', 'sycl.unrelated'),
        ('two-inputs', 'sycl.short_copy_output', 'sycl.short_copy_input'),
        ('missing-minimum', 'sycl.short_copy_min_group', 'sycl.unrelated'),
        ('invalid-minimum', 'sycl.short_copy_min_group = 32', 'sycl.short_copy_min_group = 0'),
    ):
        assert old in src
        path.write_text(src.replace(old, new))
        result = subprocess.run([translator, path, '-triton-sycl-emit-sycl'], capture_output=True, timeout=30)
        if name == 'reference':
            assert result.returncode == 0 and b'blockX * blockY * blockZ >= 32ULL' in result.stdout, result.stderr
        else:
            assert result.returncode > 0 and b'guarded short-copy pair' in result.stderr, (name, result.stderr)
        rows.append(dict(case=f'emitter-{name}', active=name == 'reference', status='PASS'))
    assert not SYCLOptions().short_copy_distribution
    assert len({SYCLOptions(short_copy_distribution=x, distribute_work=y, half_store_distribution=z).hash()
                for x, y, z in itertools.product((False, True), repeat=3)}) == 8
    (out / 'results.json').write_text(json.dumps(rows, indent=2) + '\n')
    print('Passed', len(rows), 'IR checks and cache isolation')


if __name__ == '__main__':
    main(Path(sys.argv[1]))
