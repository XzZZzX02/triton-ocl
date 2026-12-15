"""Prove dispatch conditions on IR and exhaust the generated host guards."""
from itertools import product
import json
from pathlib import Path
import re
import subprocess
import sys

import triton._C as tc
from triton._C.libtriton import ir, sycl
from triton.backends.sycl.compiler import SYCLOptions

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'short-copy'))
from contracts import COPY, DIST, GUARD, OTHER, fixture

PASS = 'strided_copy_distribution'


def source(bits=32, axis='both', **kwargs):
    src = fixture(bits=bits, **kwargs).replace('func.func private @side_effect()', '')
    src = src.replace('%step:i32', f'%step:i{bits}, %col:i{bits}')
    for i, arg in enumerate(('%step', '%col')):
        if axis == 'both' or axis == str(i):
            src = src.replace(f'%i{i},%c{i}', f'%i{i},{arg}')
    return src


def main(folder):
    folder.mkdir(parents=True)
    ctx = ir.context()
    ir.load_dialects(ctx)
    sycl.load_dialects(ctx)
    path = folder / 'case.mlir'
    translator = Path(tc.__path__[0]) / 'triton-sycl-translate'
    rows = []

    def run(src, *passes):
        path.write_text(src)
        mod = ir.parse_mlir_module(str(path), ctx)
        pm = ir.pass_manager(ctx)
        for name in passes:
            getattr(sycl.passes.memir, name)(pm)
        pm.run(mod)
        return str(mod)

    def emit(src):
        path.write_text(src)
        p = subprocess.run([translator, path, '-triton-sycl-emit-sycl'], capture_output=True, timeout=30)
        assert p.returncode == 0, p.stderr
        return p.stdout.decode()

    def check(label, src, active):
        before, after = run(src), run(src, PASS)
        assert after.count('sycl.strided_copy') == active and (after != before) == active, label
        assert after.count('sycl.short_copy_output') == after.count('sycl.short_copy_input') == active
        assert after.count('sycl.distribution_depth') == 2 * active
        assert after == run(src, PASS, PASS) == run(src, PASS, DIST) == run(src, DIST, PASS), label
        assert run(src, COPY, PASS, GUARD) == run(src, PASS, COPY, GUARD), label
        assert run(src, PASS, *OTHER, GUARD) == run(src, *OTHER, PASS, GUARD), label
        if active:
            assert before == run(src, COPY)
            assert after == run(src, PASS, GUARD, DIST, COPY, PASS, GUARD)
            assert after.count('sycl.scalar_half_bits') == (2 if 'xf16>' in src else 0)
        rows.append(dict(case=label, active=active))
        return after

    for half, bits in product((False, True), (32, 64)):
        tag = f'f{16 if half else 32}-i{bits}'
        for axis in ('both', '0', '1', 'none'):
            for r, c in [(7, 9), (8, 8), (5, 13), (4, 32), (15, 17), (16, 16)]:
                src = source(bits, axis, half=half, m=r, n=c)
                check(f'{tag}-{r}x{c}-{axis}', src, axis != 'none' and 64 <= r*c < 256)
        src = source(bits, half=half)
        for name, original, edit in (
            ('bad-index', '%out[%d0,%d1]', '%out[%d1,%d0]'),
            ('private', 'memref.alloc()', 'memref.alloc() {sycl.thread_private}'),
            ('repeat', '%i1,%col', '%i0,%col'),
            ('product', '%i1,%col', '%i1,%i0'),
            ('dynamic-expression', '%i1,%col', '%i1,%p0'),
            ('different-bound', '%d0 = 0 to 4', '%d0 = 0 to 3'),
            ('square', '%i1,%col', '%i1,%i1'),
        ):
            assert original in src
            check(f'{tag}-{name}', src.replace(original, edit), False)
        for variant in ('external_read', 'extra_store', 'nontemporal', 'unknown_attr', 'nested',
                        'following_read', 'prior_write', 'dynamic_bound', 'step2'):
            check(f'{tag}-{variant}', source(bits, half=half, output=variant), False)
        for k in ('extra_store', 'input_alias', 'partial', 'escape', 'local_read', 'nested'):
            check(f'{tag}-input-{k}', source(bits, half=half, **{k: True}), False)
        # Replanning invalidated IR must discard the paired schedule and launch guard.
        scheduled = run(src, PASS)
        invalid = scheduled.replace(' = 0 to 4 {', ' = 0 to 3 {', 1)
        assert invalid != scheduled
        for p in (DIST, PASS):
            changed = run(invalid, p, GUARD)
            assert 'sycl.strided_copy' not in changed and 'sycl.short_copy' not in changed
            assert 'sycl.distribute' not in changed and 'sycl.scalar_half_bits' not in changed
        (folder / f'{tag}.sycl').write_text(emit(scheduled))
        if bits == 64:
            wide = src.replace('%base:i32', '%base:i64').replace(
                '%base64 = arith.extsi %base : i32 to i64', '').replace('%base64', '%base')
            wide = check(tag + '-wide', wide, True)
            (folder / f'{tag}-wide.sycl').write_text(emit(wide))
    assert not SYCLOptions().strided_copy_distribution
    assert len({SYCLOptions(strided_copy_distribution=x, distribute_work=y, short_copy_distribution=z).hash()
                for x, y, z in product((False, True), repeat=3)}) == 8
    (folder / 'results.json').write_text(json.dumps(rows, indent=2) + '\n')
    print('PASS', len(rows), 'checks, stale IR and cache separation')


if __name__ == '__main__':
    main(Path(sys.argv[1]))
