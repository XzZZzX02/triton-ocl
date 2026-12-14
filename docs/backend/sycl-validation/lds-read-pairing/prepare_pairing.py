"""Prepare paired gfx906 kernels without creating a SYCL queue."""
import argparse
import itertools
import json
from pathlib import Path
import re

from full_stack_ablation import ALL
from register_accumulator import Tensor, kernel
from model_layout_semantics import CASES
from prepare import MARKERS, fingerprint, pair_header
from prepare_layouts import dot, geometry, spec

MARKERS = (*MARKERS, 'sycl.local_buffers_reused', 'sycl.register_accumulator')


def compile_variants(out, case, shape, layout, dtype, options, expected, physical=None):
    m, n, k = shape
    half = dtype == 'f16'
    ta, tb = (a.upper() == 'T' for a in layout)
    directory = out / case
    directory.mkdir(parents=True)
    geom = ''
    batches = stages = 1
    if physical:
        broadcast, variant, batches, stages = physical
        ax = geometry(m, k, ta, batches, stages, padding=3,
                      reversed_axis={'negative_a_rows':'row', 'negative_a_k':'column'}.get(variant),
                      broadcast_axis='row' if variant == 'broadcast_a_rows' else None,
                      broadcast_grid=broadcast == 'a')
        bx = geometry(k, n, tb, batches, stages, padding=5,
                      reversed_axis={'negative_b_k':'row', 'negative_b_cols':'column'}.get(variant),
                      broadcast_axis='column' if variant == 'broadcast_b_cols' else None,
                      broadcast_grid=broadcast == 'b')
        cx = geometry(m, n, False, batches, stages, padding=4)
        sizes = [3 * ary[3] * stages for ary in (ax,bx,cx)]
        opts = {name+f: v for name, ary in zip('XYZ', (ax,bx,cx)) for f,v in zip('rcbspq', ary)}
        opts.update(B=batches, S=stages)
        geom = '\n'.join(('#define LAYOUT_GEOMETRY',
                          f'constexpr int Batches = {batches}, Stages = {stages};',
                          *(f'constexpr std::array<int, 6> {name}{{{",".join(map(str, ary))}}};'
                            for name, ary in zip('ABC', (ax,bx,cx)))))
        fn = dot
    else:
        opts = dict(BATCH=3, TA=ta, TB=tb)
        sizes = (3*m*k, 3*k*n, 3*m*n)
        fn = kernel
    x, y, z = [Tensor([0.] * size, half and i < 2) for i, size in enumerate(sizes)]
    rows = []
    code_pair = []
    for enabled, label in ((False, 'baseline'), (True, 'candidate')):
        compiled = fn.warmup(x, y, z, m-1, n-3, k-1, M=m, N=n, K=k,
                             grid=(3,), **opts, **options, lds_read_pairing=enabled)
        memir = str(compiled.asm['memir'])
        code = compiled.asm['sycl']
        if isinstance(code, bytes):
            code = code.decode()
        markers = {marker: memir.count(marker) for marker in MARKERS}
        lds = re.search(r'SYCL local storage: (\d+) -> (\d+) bytes', code)
        assert lds, case
        packed = memir.count('vector.load')
        assert packed == (expected if enabled else 0), (case, expected, enabled, packed)
        assert memir.count('vector.extract') == 2 * packed, case
        for op in ('mulf', 'addf', 'extf'):
            markers[op] = memir.count('arith.' + op)
        markers['scalar_equivalent_reads'] = memir.count('memref.load') + 2*packed
        rows.append(dict(enabled=enabled, packed=packed, markers=markers,
                         lds=[int(v) for v in lds.groups()], sha256=fingerprint(code)))
        code_pair.append(code)
        (directory/f'{label}.memir').write_text(memir)
        (directory/f'{label}.sycl').write_text(code)
    assert rows[0]['lds'] == rows[1]['lds'] and rows[0]['markers'] == rows[1]['markers'], case
    assert (code_pair[0] == code_pair[1]) == (expected == 0), case
    (directory/'kernel_pair.h').write_text(pair_header(code_pair, m, n, k, ta, tb,
                                                     half, geom, entry=compiled.name))
    print(f'{case}: {expected} pairs', flush=True)
    return dict(case=case, shape=shape, layout=layout, dtype=dtype, options=options,
                batches=batches, stages=stages, variants=rows)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('out', type=Path)
    p.add_argument('--suite', default='pilot', choices=('pilot','extended','layouts'))
    args = p.parse_args()
    result = []
    full = ALL | dict(matmul_microtile=True)
    def write(shape, layout, plan, pairs, dtype='f16', **options):
        case = 'x'.join(map(str, shape)) + f'-{layout}-{dtype}-{plan}'
        row = compile_variants(args.out, case, shape, layout, dtype, full | options, pairs)
        result.append(row)

    if args.suite == 'pilot':
        for layout, micro in itertools.product(('NN', 'NT', 'TN', 'TT'), (True, False)):
            write((16,32,32), layout, 'micro' if micro else 'tile', 4 if micro else 2,
                  matmul_microtile=micro)
        write((32,64,64), 'TT', 'micro', 4)
        write((8,16,32), 'NN', 'untiled', 2, matmul_register_tiling=False)
        write((16,32,32), 'TT', 'factor2', 2, reduction_unroll=2)
        write((16,32,32), 'NN', 'factor8', 8, reduction_unroll=8)
        write((16,32,32), 'NN', 'no-unroll', 0, reduction_unroll=1)
        write((16,32,32), 'TT', 'f32', 0, dtype='f32')
    elif args.suite == 'extended':
        for shape, layout in itertools.product(((16,32,64),(32,64,64),(16,64,128)),
                                                ('NN','NT','TN','TT')):
            write(shape, layout, 'micro', 4)
        for layout, (plan, options) in itertools.product(('NN','TT'), (
            ('no-staging', dict(cooperative_load_staging=False)),
            ('no-store', dict(terminal_store_distribution=False)),
            ('no-init', dict(accumulator_init_forwarding=False)),
            ('no-promotion', dict(register_accumulator=False)),
            ('no-reuse', dict(reuse_local_memory=False)),
        )):
            write((16,32,64), layout, plan, 4, **options)
        write((8,16,32), 'TT', 'narrow', 4, matmul_register_tiling_2col=True)
        write((16,32,16), 'TT', 'short', 0)
    else:
        for case in ('rank3-nn','rank3-tt','reuse-on','reuse-off',*CASES):
            shape, layout, dtype, broadcast, variant, batches, stages = spec(case)
            opts = full | dict(reuse_local_memory=case != 'reuse-off')
            pairs = 4 * stages if dtype == 'f16' and shape[-1] >= 32 else 0
            row = compile_variants(args.out, case, shape, layout, dtype, opts, pairs,
                                   (broadcast, variant, batches, stages))
            result.append(row)
    (args.out/'manifest.json').write_text(json.dumps(result, indent=2) + '\n')


if __name__ == '__main__':
    main()
