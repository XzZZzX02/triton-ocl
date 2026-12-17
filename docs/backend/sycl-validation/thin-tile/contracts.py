"""Structural boundaries, dependence checks and host dispatch validation."""
from itertools import product
import json
from pathlib import Path
import subprocess
import sys

import triton._C as tc
from triton._C.libtriton import ir, passes, sycl
from triton.backends.sycl.compiler import SYCLOptions
from two_column_contracts import source

THIN = 'matmul_thin_tile'
GUARD = 'sycl.thin_tile_launch_guard'


def main(folder):
    folder.mkdir(parents=True, exist_ok=True)
    ctx = ir.context()
    ir.load_dialects(ctx)
    sycl.load_dialects(ctx)
    path = folder / 'fixture.mlir'
    translator = Path(tc.__path__[0]) / 'triton-sycl-translate'
    rows = []

    def run(text, *order):
        path.write_text(text)
        mod = ir.parse_mlir_module(str(path), ctx)
        pm = ir.pass_manager(ctx)
        for key in order:
            if key == 'cse':
                passes.common.add_cse(pm)
            elif key == 'tile':
                sycl.passes.memir.matmul_register_tiling(pm, True)
            elif key == 'unroll':
                sycl.passes.memir.ordered_reduction_unroll(pm, 4)
            else:
                getattr(sycl.passes.memir, key)(pm)
        pm.run(mod)
        return str(mod)

    def emit(text, legal):
        path.write_text(text)
        result = subprocess.run([translator, path, '-triton-sycl-emit-sycl'], capture_output=True, timeout=15)
        if not legal:
            assert result.returncode == 1 and b'thin tile launch guard' in result.stderr, result.stderr
        else:
            assert result.returncode == 0, result.stderr
        return result.stdout.decode()

    prefix = ('work_distribution', 'register_accumulator', 'cse')
    shapes = [(4, 64, 32), (64, 4, 32), (2, 128, 32), (128, 2, 64), (1, 256, 64),
              (256, 1, 64), (3, 256, 64), (128, 3, 32), (6, 128, 47), (128, 6, 36),
              (4, 32, 32), (4, 96, 32), (4, 64, 31), (4, 64, 33), (4, 64, 16),
              (8, 16, 64), (8, 32, 32), (16, 16, 32), (32, 8, 64), (32, 14, 64)]
    for (m, n, k), batches, dtype, init in product(shapes, (None, 2), ('f16', 'f32'), (False, True)):
        text = source(m, n, k, dtype=dtype, batches=batches)
        head = prefix + ('tile', 'cse') + (('accumulator_init_forwarding',) if init else ())
        start = run(text, *head)
        on = run(start, THIN)
        cells = m*n*(batches or 1)
        active = (dtype == 'f16' and (m < 8 or n < 16) and not m % 2 and not n % 2
                  and k >= 32 and cells % 256 == 0)
        assert on.count(GUARD) == active and (on != run(start)) == active, (m, n, k, batches, dtype, init)
        assert on == run(start, THIN, THIN)
        micro = 'matmul_microtile'
        assert run(start, micro, THIN) == run(start, THIN, micro)
        if active:
            assert on.count('sycl.register_accumulator') == 2
            assert on.count('arith.extf') == 6 and on.count('arith.addf') == on.count('arith.mulf') == 5
            assert on.count('sycl.accumulator_init_forwarded') == 2 * init
            after = run(on, 'unroll', 'cse', 'local_memory_reuse')
            assert after.count('sycl.ordered_reduction_unroll') == 2 * (k % 4 == 0)
            assert f'{GUARD} = {cells//4} : i64' in after
            assert run(after) == run(after, THIN)
        rows.append(dict(case=[m, n, k, batches, dtype, init], active=active, status='PASS'))
    plain = run(source(4, 64, 32), *prefix)
    assert GUARD in run(plain, THIN)
    for tag, bad in {
        'private': plain.replace('memref.alloc()', 'memref.alloc() {sycl.thread_private}', 1),
        'depth': plain.replace('sycl.distribution_depth = 2', 'sycl.distribution_depth = 1'),
        'wrong-address': plain.replace('[%arg0, %arg2]', '[%arg0, %arg0]'),
        'entry': plain.replace('func.func @matmul', 'func.func private @matmul'),
        'twice': plain.replace('arith.mulf %4, %5', 'arith.mulf %4, %4'),
        'missing-carry': plain.replace('arith.addf %arg3, %6', 'arith.addf %6, %6'),
        'layout': plain.replace('memref<4x32xf16>', 'memref<4x32xf16, strided<[33, 1]>>'),
        'unrolled': run(plain, 'unroll'),
        'memory-hint': plain.replace('memref.load %alloc[%arg0, %arg2]',
                                     'memref.load %alloc[%arg0, %arg2] {nontemporal = true}'),
        'reuse': plain.replace('    return ', '    %later = memref.alloc() : memref<4x32xf16>\n'
                               '    %read = memref.load %later[%z, %z] : memref<4x32xf16>\n    return ')
                      .replace('    %later =', '    %z = arith.constant 0 : index\n    %later ='),
        'no-promotion': run(source(4, 64, 32), 'work_distribution'),
        'no-ownership': run(source(4, 64, 32), 'register_accumulator'),
    }.items():
        assert bad != plain and run(bad) == run(bad, THIN), tag
        rows.append(dict(case=tag, active=False, status='PASS'))
    scheduled = run(plain, THIN)
    assert emit(scheduled, True).count('if (group_size % 64ULL == 0 && 64ULL % group_size == 0)') == 2
    for tag, bad in {
        'limit': scheduled.replace(GUARD + ' = 64', GUARD + ' = 128'),
        'dimension': scheduled.replace('gpu.block_dim  y', 'gpu.block_dim  x'),
        'comparison': scheduled.replace('arith.cmpi eq', 'arith.cmpi ne', 1),
        'condition': scheduled.replace('arith.andi', 'arith.ori'),
    }.items():
        assert bad != scheduled
        emit(bad, False)
        rows.append(dict(case=tag, active=False, status='PASS'))
    assert not SYCLOptions().matmul_thin_tile
    assert len({SYCLOptions(matmul_thin_tile=x, distribute_work=y, matmul_microtile=z).hash()
                for x, y, z in product((False, True), repeat=3)}) == 8
    (folder / 'results.json').write_text(json.dumps(rows, indent=2) + '\n')
    print('PASS', len(rows), 'contracts and cache isolation')


if __name__ == '__main__':
    main(Path(sys.argv[1]))
