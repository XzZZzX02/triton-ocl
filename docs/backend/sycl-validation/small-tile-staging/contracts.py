"""Check ownership, mask, tile reuse and scheduling boundaries in fresh MLIR contexts."""
import argparse
import json
from pathlib import Path

from cooperative_staging_contracts import source
from triton._C.libtriton import ir, sycl
from triton.backends.sycl.compiler import SYCLOptions


def fixture(m=8, k=16, n=32, **kwargs):
    text = source(m=m, n=k, **kwargs).replace('16x32xf32', f'{m}x{k}xf32')
    compute = f"""
      %rhs = memref.alloc() : memref<{k}x{n}xf32>
      %acc = memref.alloc() : memref<{m}x{n}xf32>
      affine.for %i = 0 to {m} {{
        affine.for %j = 0 to {n} {{
          %one = arith.constant 1 : index
          %end = arith.constant {k} : index
          %sum = scf.for %h = %zero to %end step %one iter_args(%z = %other) -> (f32) {{
            %x = memref.load %out[%i,%h] : memref<{m}x{k}xf32>
            %y = memref.load %rhs[%h,%j] : memref<{k}x{n}xf32>
            %p = arith.mulf %x,%y : f32
            %s = arith.addf %z,%p : f32
            scf.yield %s : f32
          }}
          memref.store %sum,%acc[%i,%j] : memref<{m}x{n}xf32>
        }} {{sycl.parallel}}
      }} {{sycl.parallel, sycl.distribute, sycl.distribution_depth = 2 : i64}}
    """
    assert text.count('      return') == 1
    return text.replace('      return', compute + '      return')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('out', type=Path)
    out = parser.parse_args().out
    out.mkdir(parents=True, exist_ok=True)
    file = out / 'input.mlir'
    tests = []
    stage, large = 'small_tile_staging', 'cooperative_load_staging'

    def run(text, order):
        file.write_text('module {\n' + text + '\n}')
        ctx = ir.context()
        ir.load_dialects(ctx)
        sycl.load_dialects(ctx)
        mod = ir.parse_mlir_module(str(file), ctx)
        pm = ir.pass_manager(ctx)
        for name in order:
            getattr(sycl.passes.memir, name)(pm)
        pm.run(mod)
        return str(mod)

    def check(label, text, match):
        before = run(text, [])
        after = run(text, [stage])
        assert (before != after) == match, label
        assert after.count('sycl.small_tile_staging') == int(match), label
        assert after.count('scf.if') == before.count('scf.if')
        assert after.count('memref.load') == before.count('memref.load')
        assert after == run(text, [stage, stage]), label
        assert run(text, [large, stage]) == run(text, [stage, large]), label
        assert after.count('sycl.distribution_depth') == before.count('sycl.distribution_depth') + int(match)
        if match:
            assert 'sycl.cooperative_load_staging' not in after
            assert after.count('sycl.distribution_depth = 2') == 2
        else:
            assert run(text, [large, stage]) == run(text, [large]), label
        tests.append(dict(case=label, small=match, status='PASS'))

    for count in (32, 63, 64, 65, 120, 128, 192, 255, 256, 512):
        m = 8 if count % 8 == 0 else (7 if count == 63 else 5)
        check(f'elements-{count}', fixture(m, count // m, n=64), 64 <= count < 256)
    for name in ('partial', 'duplicate', 'local_read', 'extra_store', 'escape',
                 'dynamic', 'nested', 'unknown', 'input_alias'):
        check(name, fixture(**{name: True}), False)
    check('unmasked', fixture(masked=False), False)
    check('step', fixture(step=2), False)
    check('no-reuse', fixture(n=1), False)
    check('small-output', fixture(m=8, k=16, n=16), False)
    check('both-small', fixture(m=16, k=8, n=16), False)
    check('right-boundary', fixture(m=16, k=4, n=64), True)
    check('peer-short', fixture(m=16, k=4, n=63), False)
    check('output-short', fixture(m=8, k=16, n=31), False)
    check('multiple-reductions', fixture().replace(
        '      return', '      affine.for %t = 0 to 10 {} {sycl.reduction}\n      return'), False)
    check('wrong-accumulator', fixture().replace(
        'memref.store %sum,%acc[%i,%j]', 'memref.store %sum,%acc[%i,%i]'), False)
    check('wrong-peer', fixture().replace('%rhs[%h,%j]', '%rhs[%i,%j]'), False)
    check('copy-only', source(m=8, n=16).replace('16x32xf32', '8x16xf32'), False)
    text = fixture()
    later = """
      %late = memref.alloc() : memref<16x32xf32>
      affine.for %t = 0 to 16 {
        memref.store %other,%late[%t,%zero] : memref<16x32xf32>
      }
      return"""
    check('disjoint-peer-slot', text.replace('      return', later), False)
    check('different-slot-type', text.replace('      return', later.replace('16x32xf32', '16x33xf32')), True)
    check('overlap-at-last-phase', text.replace('      return', later.replace(
        'memref.store %other', '%u = memref.load %rhs[%t,%zero] : memref<16x32xf32>\nmemref.store %u')), True)
    check('disjoint-before-stage', text.replace('      affine.for %r', later.replace(
        '16x32xf32', '8x16xf32').replace('to 16', 'to 8').replace('return', 'affine.for %r')), False)
    for name, old, new in (
        ('extra-reader', '%p = arith.mulf', '%unused = memref.load %out[%i,%h] : memref<8x16xf32>\n%p = arith.mulf'),
        ('private', '%out = memref.alloc()', '%out = memref.alloc() {sycl.thread_private}'),
        ('volatile', '}\n      }\n', '}\n      } {sycl.scalar_memory_volatile}\n'),
        ('nontemporal', '%view[%zero] :', '%view[%zero] {nontemporal = true} :'),
        ('unknown-attr', '%out[%r,%c] :', '%out[%r,%c] {custom.attr} :'),
        ('no-product', 'arith.mulf', 'arith.addf'),
        ('no-distribution', 'sycl.distribute, ', ''),
        ('wrong-depth', 'depth = 2', 'depth = 1'),
        ('non-unit-k', '%one = arith.constant 1', '%one = arith.constant 2'),
        ('missing-carry', 'arith.addf %z,%p', 'arith.addf %x,%p'),
        ('lds-init', '%sum = scf.for',
         '%init = memref.load %acc[%i,%j] : memref<8x32xf32>\n%sum = scf.for'),
        ('prior-fill', 'affine.for %i', 'memref.store %other,%acc[%zero,%zero] : memref<8x32xf32>\naffine.for %i'),
        ('bad-k-index', '%out[%i,%h]', '%out[%i,%i]'),
        ('partial-consumer', '%end = arith.constant 16', '%end = arith.constant 15'),
        ('thread-capture', 'affine.for %r', '%tid = gpu.thread_id x\naffine.for %r'),
        ('prior-write', 'affine.for %r',
         '%prior = memref.reinterpret_cast %input to offset: [0], sizes: [1], strides: [1] : '
         'memref<*xf32> to memref<1xf32>\nmemref.store %other,%prior[%zero] : memref<1xf32>\naffine.for %r'),
    ):
        assert old in text, name
        edited = text.replace(old, new, 1)
        if name == 'lds-init':
            edited = edited.replace('%z = %other', '%z = %init')
        if name == 'thread-capture':
            edited = edited.replace('%r,%c : index', '%r,%tid : index')
        check(name, edited, False)
    assert not SYCLOptions().small_tile_staging
    assert len({SYCLOptions(cooperative_load_staging=x, small_tile_staging=y).hash()
                for x in (False, True) for y in (False, True)}) == 4
    (out / 'results.json').write_text(json.dumps(tests, indent=2) + '\n')
    print(f'Passed {len(tests)} stage contracts and cache isolation')


if __name__ == '__main__':
    main()
