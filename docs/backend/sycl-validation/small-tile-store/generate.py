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

OPTIONS = FULL | dict(small_tile_staging=True, matmul_register_tiling_2col=True)
TAG = 'sycl.small_tile_store'


def fixtures(suite):
    if suite == 'pilot':
        for shape, layout, dtype in itertools.product(((8, 8, 16), (8, 16, 16), (16, 8, 32)),
                                                       ('NN', 'TT'), ('f16', 'f32')):
            yield shape, layout, dtype, 'full', OPTIONS, None, None
        for shape in ((4, 8, 16), (8, 32, 16)):
            yield shape, 'NN', 'f16', 'control', OPTIONS, None, None
    if suite in ('layouts', 'matrix', 'coverage'):
        for case in CASES:
            _, _, layout, dtype, broadcast, *variant = case.split('_')
            shape = (8, 16, {'layouts': 16, 'matrix': 32, 'coverage': 64}[suite])
            yield shape, layout.upper(), dtype, case, OPTIONS, (broadcast, '_'.join(variant), 1, 1), None
    if suite == 'ablate':
        for layout in ('NN', 'TT', 'NT', 'TN'):
            for shape in ((8, 16, 32), (4, 32, 64)):
                yield shape, layout, 'f16', 'unroll', OPTIONS, None, 'unroll'
            yield (8, 16, 32), layout, 'f16', 'scalar', OPTIONS | dict(matmul_register_tiling=False), None, 'unroll'
            yield (8, 16, 32), layout, 'f16', 'large', OPTIONS, None, 'large'
            yield (8, 16, 32), layout, 'f16', 'init', OPTIONS, None, 'init'
    if suite == 'precision':
        for layout in ('NN', 'TT', 'NT', 'TN'):
            for shape in ((8, 16, 32), (16, 8, 64)):
                yield shape, layout, 'f32', 'unroll', OPTIONS, None, 'unroll'
        for layout in ('NN', 'TT'):
            yield (8, 16, 32), layout, 'f16', 'reuse', OPTIONS, ('none', '', 1, 2), 'reuse'
    if suite == 'long':
        for layout in ('NN', 'TT', 'NT', 'TN'):
            for axis in ('unroll', 'narrow', 'large', 'init'):
                yield (8, 16, 64), layout, 'f16', axis, OPTIONS, None, axis
            yield (16, 8, 64), layout, 'f16', 'unroll', OPTIONS, None, 'unroll'
    if suite == 'staged':
        for layout in ('NN', 'NT', 'TN', 'TT'):
            for shape in ((8, 16, 64), (16, 8, 64)):
                yield shape, layout, 'f16', 'large', OPTIONS, None, 'large'
    if suite == 'factors':
        for layout, shape in (('NN', (8, 16, 64)), ('TT', (16, 8, 64))):
            for factor in (2, 8):
                yield shape, layout, 'f16', f'factor-{factor}', OPTIONS | dict(reduction_unroll=factor), None, 'unroll'
    if suite == 'extra':
        for layout in ('NN', 'NT', 'TN', 'TT'):
            for shape in ((4, 32, 64), (32, 4, 128), (8, 16, 128)):
                yield shape, layout, 'f16', 'dot', OPTIONS, None, None
            yield (4, 16, 64), layout, 'f16', 'batch', OPTIONS, ('a', 'negative_b_cols', 2, 1), None
            yield (16, 8, 64), layout, 'f16', 'no-wide', OPTIONS | dict(terminal_store_distribution=False), None, None
        for layout in ('NN', 'TT'):
            yield (8, 16, 64), layout, 'f32', 'native', OPTIONS, None, None
            yield (8, 16, 32), layout, 'f16', 'short', OPTIONS, None, None
    if suite == 'varied':
        for layout in ('NN', 'NT', 'TN', 'TT'):
            for shape, dtype in (((4, 32, 32), 'f16'), ((32, 4, 64), 'f32'), ((16, 8, 64), 'f16')):
                yield shape, layout, dtype, 'long', OPTIONS, None, None
            yield (4, 16, 32), layout, 'f16', 'batch', OPTIONS, ('a', 'negative_b_cols', 2, 1), None
            yield (8, 16, 32), layout, 'f16', 'no-wide', OPTIONS | dict(terminal_store_distribution=False), None, None
        for layout in ('NN', 'TT'):
            yield (8, 16, 16), layout, 'f16', 'short', OPTIONS | dict(matmul_register_tiling=False), None, None
    if suite == 'heldout':
        for layout in ('NN', 'NT', 'TN', 'TT'):
            for shape, dtype in (((4, 32, 16), 'f16'), ((32, 4, 8), 'f32'),
                                 ((8, 16, 64), 'f16'), ((16, 8, 8), 'f32')):
                yield shape, layout, dtype, 'additional', OPTIONS, None, None
            yield (4, 16, 16), layout, 'f16', 'batch', OPTIONS, ('a', 'negative_b_cols', 2, 1), None
            yield (8, 16, 16), layout, 'f16', 'no-wide', OPTIONS | dict(terminal_store_distribution=False), None, None
        for off in ('accumulator_init_forwarding', 'distribute_work', 'register_accumulator'):
            yield (16, 8, 16), 'NN', 'f16', 'control-' + off, OPTIONS | {off: False}, None, None
    if suite == 'confirm':
        for layout in ('NN', 'TT', 'NT', 'TN'):
            for shape in ((8, 16, 16), (16, 8, 32)):
                yield shape, layout, 'f16', 'init', OPTIONS, None, 'init'
            yield (8, 16, 32), layout, 'f16', 'narrow', OPTIONS, None, 'narrow'
    if suite == 'cross':
        for layout in ('NN', 'TT'):
            for axis in ('large', 'narrow', 'init', 'unroll', 'promotion'):
                opts = OPTIONS
                if axis in ('unroll', 'promotion'):
                    opts = opts | dict(matmul_register_tiling=False)
                if axis == 'promotion':
                    opts = opts | dict(accumulator_init_forwarding=False, reduction_unroll=1)
                yield (8, 16, 16), layout, 'f16', axis, opts, None, axis
            for axis in ('large', 'init', 'unroll'):
                yield (16, 8, 32), layout, 'f16', axis, OPTIONS, None, axis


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
        compiled = fn.warmup(*tensors, m-1, n-3, k-1, M=m, N=n, K=k, grid=(3,),
                             **args, **opts, small_tile_store=enabled)
        ir, code = str(compiled.asm['memir']), compiled.asm['sycl']
        if isinstance(code, bytes):
            code = code.decode()
        label = 'v' + str(i)
        (folder / f'{label}.memir').write_text(ir)
        (folder / f'{label}.sycl').write_text(code)
        expected = int(enabled and half and k >= 64 and args.get('S', 1) == 1 and
                       128 <= args.get('B', 1)*m*n < 256 and opts.get('cooperative_load_staging', False) and
                       opts.get('distribute_work', True) and opts.get('accumulator_init_forwarding', False)
                       and opts.get('register_accumulator', False))
        assert ir.count(TAG) == expected, (case, i, expected)
        assert 'mfma' not in code.lower()
        assert len(re.findall(r'sycl.distribute[^\n]*sycl.small_tile_store', ir)) == expected
        markers = {key: ir.count(key) for key in (*MARKERS, 'sycl.register_accumulator',
                       'sycl.small_tile_staging', 'arith.mulf', 'arith.addf', 'arith.extf', 'scf.if')}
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
            assert markers == previous['markers'] and previous['lds'] == variants[-1]['lds']
            assert (previous['sha256'] != variants[-1]['sha256']) == bool(expected)
            assert variants[-1]['distribution'] - previous['distribution'] == expected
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
    (folder / 'main.cpp').write_text(main)
    print(case, expected, flush=True)
    return dict(case=case, shape=shape, layout=layout, dtype=dtype, options=options,
                axis=axis, group_span=span, group_stride=stride, variants=variants)


if __name__ == '__main__':
    root = Path(sys.argv[1])
    rows = [generate(root, *args) for args in fixtures(root.name)]
    assert rows
    (root / 'manifest.json').write_text(json.dumps(rows, indent=2) + '\n')
