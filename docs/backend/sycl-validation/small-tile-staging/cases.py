"""Build paired Triton matrix inputs and verify the generated schedules."""
import argparse
import itertools
import json
from pathlib import Path
import re

from full_stack_ablation import ALL
from model_layout_semantics import CASES
from prepare import MARKERS, fingerprint, pair_header
from prepare_layouts import dot, geometry
from register_accumulator import Tensor, kernel

FULL = ALL | dict(matmul_microtile=True, exact_half_widening=True)
SMALL = 'sycl.small_tile_staging'
STAGE = 'sycl.cooperative_load_staging'


def fixtures(suite):
    if suite == 'pilot':
        for shape, dtype in (((8, 32, 16), 'f16'), ((8, 8, 8), 'f32'),
                             ((16, 8, 16), 'f16')):
            for layout in ('NN', 'NT', 'TN', 'TT'):
                yield shape, layout, dtype, 'full', FULL, None
        for shape in ((4, 4, 8), (16, 16, 16)):
            yield shape, 'NN', 'f16', 'control', FULL, None
    elif suite == 'layouts':
        for case in CASES:
            _, rank, layout, dtype, broadcast, *variant = case.split('_')
            physical = (broadcast, '_'.join(variant), 1, 1)
            yield (8, 32, 16), layout.upper(), dtype, case, FULL, physical
        for layout in ('NN', 'TT'):
            yield (4, 16, 16), layout, 'f16', 'batched', FULL, ('none', '', 2, 1)
            yield (8, 16, 16), layout, 'f16', 'reuse', FULL, ('none', '', 1, 2)
    elif suite == 'extended':
        for shape, layout, dtype in itertools.product(
                ((16, 16, 8), (4, 64, 32), (32, 4, 16), (8, 16, 8), (2, 32, 64)),
                ('NN', 'TT'), ('f16', 'f32')):
            yield shape, layout, dtype, 'full', FULL, None
        for layout in ('NN', 'TT'):
            yield (8, 32, 16), layout, 'f16', 'alone', {}, None
            yield (8, 16, 16), layout, 'f16', 'narrow', FULL | dict(matmul_register_tiling_2col=True), None
    elif suite == 'fresh':
        for layout in ('NN', 'NT', 'TN', 'TT'):
            yield (8, 64, 16), layout, 'f16', 'standalone-tiler', FULL | dict(register_accumulator=False), None
            yield (128, 4, 16), layout, 'f32', 'right', FULL, None
            yield (8, 128, 16), layout, 'f32', 'left', FULL, None
            yield (4, 64, 8), layout, 'f16', 'physical', FULL, ('b', 'negative_b_k', 2, 1)
        for key in ('register_accumulator', 'distribute_work', 'accumulator_init_forwarding'):
            yield (4, 64, 16), 'NN', 'f16', 'control-' + key, FULL | {key: False}, None
    elif suite == 'heldout':
        for shape, layout, dtype in itertools.product(
                ((8, 64, 16), (64, 8, 16), (4, 128, 32), (32, 32, 4)),
                ('NN', 'TT'), ('f16', 'f32')):
            yield shape, layout, dtype, 'full', FULL, None
        for layout in ('NN', 'NT', 'TN', 'TT'):
            for sign in ('negative_a_k', 'negative_b_cols'):
                yield (4, 32, 16), layout, 'f16', 'batch-' + sign, FULL, ('a', sign, 2, 1)
            yield (8, 32, 16), layout, 'f16', 'no-staging', FULL | dict(cooperative_load_staging=False), None
        yield (4, 64, 16), 'NT', 'f16', 'wave', FULL, None
        yield (16, 8, 16), 'TT', 'f16', 'control-init', FULL, None
        yield (8, 16, 16), 'NN', 'f16', 'control-reuse', FULL, ('none', '', 1, 2)
        yield (16, 16, 8), 'NN', 'f16', 'control-short', FULL, None


def inputs(shape, layout, half, physical):
    m, n, k = shape
    ta, tb = (c == 'T' for c in layout)
    if not physical:
        tensors = [Tensor([0.] * (3 * size), half and i < 2)
                   for i, size in enumerate((m*k, n*k, m*n))]
        return kernel, tensors, dict(BATCH=3, TA=ta, TB=tb), '', m*n, m*n
    broadcast, variant, batches, stages = physical
    a = geometry(m, k, ta, batches, stages, padding=3,
                 reversed_axis={'negative_a_rows': 'row', 'negative_a_k': 'column'}.get(variant),
                 broadcast_axis='row' if variant == 'broadcast_a_rows' else None,
                 broadcast_grid=broadcast == 'a')
    b = geometry(k, n, tb, batches, stages, padding=5,
                 reversed_axis={'negative_b_k': 'row', 'negative_b_cols': 'column'}.get(variant),
                 broadcast_axis='column' if variant == 'broadcast_b_cols' else None,
                 broadcast_grid=broadcast == 'b')
    c = geometry(m, n, False, batches, stages, padding=4)
    tensors = [Tensor([0.] * (3 * ary[3] * stages), half and i < 2)
               for i, ary in enumerate((a, b, c))]
    opts = {name + f: v for name, ary in zip('XYZ', (a, b, c)) for f, v in zip('rcbspq', ary)}
    geom = '\n'.join(('#define LAYOUT_GEOMETRY',
                      f'constexpr int Batches = {batches}, Stages = {stages};',
                      *(f'constexpr std::array<int, 6> {name}{{{",".join(map(str, ary))}}};'
                        for name, ary in zip('ABC', (a, b, c)))))
    return dot, tensors, dict(opts, B=batches, S=stages), geom, c[4], stages * c[3]


def prepare_case(root, shape, layout, dtype, plan, options, physical):
    m, n, k = shape
    half = dtype == 'f16'
    case = f'{m}x{n}x{k}-{layout}-{dtype}-{plan}'
    dest = root / case
    dest.mkdir(parents=True)
    fn, tensors, opts, geom, stride, span = inputs(shape, layout, half, physical)
    sizes = [d * k * opts.get('B', 1) for d in (m, n)]
    standalone = options.get('matmul_register_tiling', False) and half and m >= 8 and n >= 16 and k >= 16
    expected = int(64 <= min(sizes) < 256 <= max(sizes) and
                   m * n * opts.get('B', 1) >= 256 and opts.get('S', 1) == 1 and
                   options.get('accumulator_init_forwarding', False) and
                   (options.get('register_accumulator', False) or standalone) and options.get('distribute_work', True))
    versions, codes, variants = [], [], []
    for enable, name in ((False, 'base'), (True, 'small')):
        compiled = fn.warmup(*tensors, m-1, n-3, k-1, M=m, N=n, K=k, grid=(3,),
                             **opts, **options, small_tile_staging=enable)
        ir = str(compiled.asm['memir'])
        code = compiled.asm['sycl']
        if isinstance(code, bytes):
            code = code.decode()
        counts = {marker: ir.count(marker) for marker in (*MARKERS, 'sycl.register_accumulator',
                                                          'arith.addf', 'arith.mulf',
                                                          'arith.extf', 'scf.if')}
        small = ir.count(SMALL)
        assert small == int(enable) * expected, (case, small, expected)
        assert counts[STAGE] == int(
            options.get('cooperative_load_staging', False) and options.get('distribute_work', True)) * sum(
            size >= 256 for size in sizes), (case, counts)
        assert len(re.findall(r'sycl.distribute[^\n]*sycl.small_tile_staging', ir)) == small
        lds = re.search(r'SYCL local storage: (\d+) -> (\d+) bytes', code)
        assert lds and 'mfma' not in code.lower(), case
        versions.append(ir)
        codes.append(code)
        variants.append(dict(markers=counts, small=small, sha256=fingerprint(code),
                             distributed=ir.count('sycl.distribution_depth'), lds=list(map(int, lds.groups()))))
        (dest / f'{name}.memir').write_text(ir)
        (dest / f'{name}.sycl').write_text(code)
    assert variants[0]['markers'] == variants[1]['markers'], case
    assert variants[0]['lds'] == variants[1]['lds'], case
    assert variants[1]['distributed'] - variants[0]['distributed'] == expected, case
    assert (versions[0] == versions[1]) == (codes[0] == codes[1]) == (not expected), case
    header = pair_header(codes, m, n, k, layout[0] == 'T', layout[1] == 'T', half,
                         geom, entry=compiled.name)
    (dest / 'kernel_pair.h').write_text(header)
    print(case, expected, flush=True)
    return dict(case=case, shape=shape, layout=layout, dtype=dtype, plan=plan, options=options,
                physical=physical, group_stride=stride, group_span=span, variants=variants)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('suite', choices=('pilot', 'layouts', 'extended', 'heldout', 'fresh'))
    args = parser.parse_args()
    root = Path(args.suite)
    rows = [prepare_case(root, *args) for args in fixtures(args.suite)]
    (root / 'manifest.json').write_text(json.dumps(rows, indent=2) + '\n')


if __name__ == '__main__':
    main()
