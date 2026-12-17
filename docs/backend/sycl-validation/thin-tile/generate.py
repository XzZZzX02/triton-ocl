"""Create paired or four-way tests from real masked Triton dots."""
import itertools
import json
from pathlib import Path
import re
import sys

from cases import FULL, inputs
from interactions import AXES, combine
from model_layout_semantics import CASES
from prepare import MARKERS, fingerprint, pair_header
from prepare_factorial import driver

OPTIONS = FULL | dict(small_tile_staging=True, matmul_register_tiling_2col=True, small_tile_store=True,
                      strided_copy_distribution=True, short_copy_distribution=True, half_store_distribution=True,
                      vectorize_memory=True)
TAG = 'sycl.thin_tile_launch_guard'
AXES = AXES | {'small': ('small_tile_staging', 'sycl.small_tile_staging')}


def fixtures(suite):
    if suite == 'pilot':
        for shape, layout in itertools.product(((4, 64, 32), (32, 8, 32), (64, 4, 64), (4, 128, 64)), ('NN', 'TT')):
            yield shape, layout, 'f16', 'dot', OPTIONS, None, None
        for shape, dtype in (((16, 16, 32), 'f16'), ((8, 16, 64), 'f16'), ((4, 64, 32), 'f32'),
                             ((32, 8, 16), 'f16')):
            yield shape, 'NN', dtype, 'control', OPTIONS, None, None
    elif suite == 'cross':
        for shape, layout in [((4, 64, 32), 'NN'), ((32, 8, 32), 'TT')]:
            for axis in ('init', 'large', 'unroll', 'store'):
                yield shape, layout, 'f16', axis, OPTIONS, None, axis
        for shape, layout in [((4, 64, 32), 'TT'), ((64, 4, 32), 'NN')]:
            yield shape, layout, 'f16', 'small', OPTIONS, None, 'small'
            yield shape, layout, 'f16', 'reuse', OPTIONS, ('none', '', 1, 2), 'reuse'
    elif suite == 'layouts':
        for case in CASES:
            _, _, layout, dtype, broadcast, *variant = case.split('_')
            yield (4, 64, 32), layout.upper(), dtype, case, OPTIONS, (broadcast, '_'.join(variant), 1, 1), None
    elif suite == 'held':
        for shape, layout in itertools.product(((2, 128, 64), (128, 2, 64), (64, 8, 64), (4, 256, 32)), ('NT', 'TN')):
            yield shape, layout, 'f16', 'held', OPTIONS, None, None
        for shape, layout in (((4, 64, 64), 'NN'), ((64, 8, 32), 'TT')):
            for factor in (1, 2, 8):
                yield shape, layout, 'f16', f'factor{factor}', OPTIONS | dict(reduction_unroll=factor), None, None
            yield shape, layout, 'f16', 'alone', dict(register_accumulator=True, distribute_work=True), None, None
        for layout in ('NT', 'TN'):
            yield (4, 32, 64), layout, 'f16', 'batch', OPTIONS, ('b', 'negative_b_cols', 2, 1), None
        for opt in ('register_accumulator', 'distribute_work'):
            yield (32, 8, 64), 'NN', 'f16', opt, OPTIONS | {opt: False}, None, None
    elif suite == 'reuse':
        for shape, layout in [((4, 64, 32), 'TT'), ((64, 4, 32), 'NN')]:
            yield shape, layout, 'f16', 'reuse', OPTIONS, ('none', '', 1, 2), 'reuse'
    elif suite == 'factors':
        for shape, layout in [((4, 64, 64), 'NN'), ((64, 8, 32), 'TT')]:
            for factor in (2, 4, 8):
                yield shape, layout, 'f16', f'unroll{factor}', OPTIONS | dict(reduction_unroll=factor), None, 'unroll'

    elif suite == 'tall':
        for case in CASES:
            _, _, layout, dtype, broadcast, *variant = case.split('_')
            yield (64, 8, 64), layout.upper(), dtype, case, OPTIONS, (broadcast, '_'.join(variant), 1, 1), None

def generate(root, shape, layout, dtype, name, options, physical, axis):
    m, n, k = shape
    half = dtype == 'f16'
    case = 'x'.join(map(str, shape)) + '-' + layout + '-' + dtype + '-' + name
    folder = root / case
    folder.mkdir(parents=True)
    fn, tensors, args, geom, stride, span = inputs(shape, layout, half, physical)
    programs, variants = [], []
    for i in range(4 if axis else 2):
        enabled = bool(i // (2 if axis else 1))
        opts = options.copy()
        if axis and not i % 2:
            opts[AXES[axis][0]] = 1 if axis == 'unroll' else False
        compiled = fn.warmup(*tensors, m-1, max(1, n-3), k-1, M=m, N=n, K=k, grid=(3,),
                             **args, **opts, matmul_thin_tile=enabled)
        ir, code = str(compiled.asm['memir']), compiled.asm['sycl']
        if isinstance(code, bytes):
            code = code.decode()
        label = 'v' + str(i)
        (folder / f'{label}.memir').write_text(ir)
        (folder / f'{label}.sycl').write_text(code)
        expected = (1 if enabled and args.get('S', 1) == 1 and half and k >= 32 and (m < 8 or n < 16)
                    and args.get('B', 1)*m*n >= 256 and opts.get('distribute_work', True)
                    and opts.get('register_accumulator', False) else 0)
        assert ir.count(TAG) == expected, (case, i, expected, ir.count(TAG))
        if expected:
            points = m * n * args.get('B', 1) // 4
            dispatch = f'if (group_size % 64ULL == 0 && {points}ULL % group_size == 0)'
            assert code.count(dispatch) == 2
            assert code.count('if constexpr (triton_sycl_thin_tile)') == expected
        assert 'mfma' not in code.lower()
        markers = {key: ir.count(key) for key in (*MARKERS, 'sycl.register_accumulator',
                       'sycl.small_tile_staging', 'sycl.small_tile_store', 'arith.mulf', 'arith.addf', 'arith.extf', 'scf.if')}
        lds = re.search(r'SYCL local storage: (\d+) -> (\d+) bytes', code)
        variants.append(dict(sha256=fingerprint(code), markers=markers, active=expected,
                             distribution=ir.count('sycl.distribution_depth'), barriers=ir.count('gpu.barrier'),
                             lds=list(map(int, lds.groups()))))
        if axis == 'reuse':
            before, after = variants[-1]['lds']
            assert (after < before) == bool(i % 2)
        elif axis:
            assert bool(markers[AXES[axis][1]]) == bool(i % 2), (case, i, markers)
        if enabled:
            previous = variants[i - (2 if axis else 1)]
            for key, count in markers.items():
                before = previous['markers'][key]
                if key in ('sycl.register_tile = 4', 'sycl.register_tile_rows', 'scf.if', 'sycl.register_accumulator'):
                    assert count == before + expected
                elif expected and key in ('sycl.accumulator_init_forwarded', 'sycl.ordered_reduction_unroll'):
                    assert count == 2 * before, (case, key, before, count)
                elif expected and key in ('arith.mulf', 'arith.addf', 'arith.extf'):
                    assert count == before * (3 if key == 'arith.extf' else 5), (case, key, before, count)
                else:
                    assert count == before, (case, key, before, count)
            assert previous['lds'] == variants[-1]['lds']
            assert (previous['sha256'] != variants[-1]['sha256']) == bool(expected)
            assert variants[-1]['distribution'] == previous['distribution'] + expected
        programs.append(code)
    cpp = Path(__file__).resolve().parent.parent / 'matmul-microtile/paired_driver.cpp'
    if axis:
        header = combine(programs, geom, m, n, k, layout)
        if not half:
            assert header.count('using Input = triton_sycl_float16;') == 4
            header = header.replace('using Input = triton_sycl_float16;', 'using Input = float;')
            header = header.replace('Half = true;', 'Half = false;')
        main = driver(cpp)
    else:
        header = pair_header(programs, m, n, k, layout[0] == 'T', layout[1] == 'T', half, geom, entry=compiled.name)
        main = cpp.read_text()
    (folder / 'kernel_pair.h').write_text(header)
    (folder / 'main.cpp').write_text(main.replace('n -= 3;', 'n -= (N > 3 ? 3 : 1);'))
    print(case, expected, flush=True)
    return dict(case=case, shape=shape, layout=layout, dtype=dtype, options=options,
                physical=physical, axis=axis, group_span=span, group_stride=stride, variants=variants)


if __name__ == '__main__':
    root = Path(sys.argv[1])
    rows = [generate(root, *args) for args in fixtures(root.name)]
    assert rows
    (root / 'manifest.json').write_text(json.dumps(rows, indent=2) + '\n')
