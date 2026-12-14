"""Compile identical Triton dots with/without the two-dimensional microtile."""
import argparse
import hashlib
import itertools
import json
from pathlib import Path
import re
import time

from full_stack_ablation import ALL
from register_accumulator import Tensor, kernel


PLANS = {
    'full': {},
    'no-unroll': {'reduction_unroll': 1},
    'no-init': {'accumulator_init_forwarding': False},
    'no-staging': {'cooperative_load_staging': False},
    'no-store': {'terminal_store_distribution': False},
    'no-promotion': {'register_accumulator': False},
    'no-reuse': {'reuse_local_memory': False},
    'narrow': {'matmul_register_tiling_2col': True},
}
MARKERS = (
    'sycl.register_tile = 4', 'sycl.register_tile = 2', 'sycl.register_tile_rows',
    'sycl.register_tile_composed_accumulator', 'sycl.ordered_reduction_unroll',
    'sycl.accumulator_init_forwarded', 'sycl.cooperative_load_staging',
    'sycl.terminal_store_distribution', 'sycl.two_column_launch_guard',
    'sycl.fp_contract_off',
)


def fingerprint(text):
    return hashlib.sha256(text.encode()).hexdigest()


def pair_header(pair, m, n, k, trans_a, trans_b, half, geometry="", entry="kernel"):
    includes = set()
    sources = []
    cxx = 'triton_sycl_float16' if half else 'float'
    for source, namespace in zip(pair, ('baseline', 'microtile'), strict=True):
        includes.update(re.findall(r'^#include[^\n]*', source, re.M))
        body = re.sub(r'^#include[^\n]*\n', '', source, flags=re.M)
        for prefix in ('launch_', 'profile_'):
            symbol = prefix + entry
            assert f'extern "C" void {symbol}(' in body, symbol
            # C linkage is shared across namespaces; use distinct names.
            body = body.replace(symbol + '(', namespace + '_' + prefix + 'kernel(')
        sources.append(f"""namespace {namespace} {{
{body}
using Input = {cxx};
}}
""")
    return '\n'.join([*sorted(includes), *sources, f"""
constexpr int M = {m}, N = {n}, K = {k};
constexpr bool TA = {str(trans_a).lower()}, TB = {str(trans_b).lower()};
constexpr bool Half = {str(half).lower()};
{geometry}
"""])


def write_pair(out, m, n, k, layout, dtype, plan):
    half = dtype == 'f16'
    trans_a, trans_b = (c == 'T' for c in layout)
    x, y, z = Tensor([0.]*(3*m*k), half), Tensor([0.]*(3*k*n), half), Tensor([0.]*(3*m*n+7))
    options = ALL | PLANS[plan]
    target = out / f'{m}x{n}x{k}-{layout}-{dtype}-{plan}'
    target.mkdir(parents=True, exist_ok=True)
    pair = []
    variants = []
    for enable in (False, True):
        start = time.perf_counter()
        compiled = kernel.warmup(x, y, z, m-1, n-3, k-1, M=m, N=n, K=k, BATCH=3,
                                 TA=trans_a, TB=trans_b, grid=(3,),
                                 **options, matmul_microtile=enable)
        elapsed = time.perf_counter() - start
        ir = str(compiled.asm['memir'])
        source = compiled.asm['sycl']
        if isinstance(source, bytes):
            source = source.decode()
        markers = {marker: ir.count(marker) for marker in MARKERS}
        tile = markers['sycl.register_tile = 4'] == 1
        assert markers['sycl.register_tile_rows'] == int(enable and tile), (target, ir)
        assert not enable or not tile or 'sycl.register_tile_rows = 2 : i64' in ir, ir
        assert (not half or not tile or not markers['sycl.fp_contract_off']), ir
        lds = re.search(r'SYCL local storage: (\d+) -> (\d+) bytes', source)
        assert lds, target
        metadata = dict(enabled=enable, markers=markers, lds=[int(v) for v in lds.groups()],
                        source_sha256=fingerprint(source), warmup_seconds=elapsed)
        variants.append(metadata)
        pair.append(source)
        name = ('microtile' if enable else 'baseline')
        (target/f'{name}.memir').write_text(ir)
        (target/f'{name}.sycl').write_text(source)
    off, on = variants
    assert off['lds'] == on['lds'], variants
    assert all(off['markers'][mk] == on['markers'][mk] for mk in MARKERS
               if mk != 'sycl.register_tile_rows'), variants
    if not on['markers']['sycl.register_tile_rows']:
        assert pair[0] == pair[1], target
    else:
        factor = 4 if off['markers']['sycl.ordered_reduction_unroll'] else 1
        for name, expected in (('baseline', 5), ('microtile', 4)):
            ir = (target/f'{name}.memir').read_text()
            loop = re.search(r'(?m)^([ ]+).* = scf.for.*\{\n([\s\S]*?)^\1\}', ir)
            assert loop, ir
            text = loop[2]
            assert text.count('memref.load') == expected * factor, (name, target, text)
            assert text.count('arith.extf') == expected * factor, (name, target, text)
            assert text.count('arith.addf') == 4 * factor, (name, target, text)
    (target/'kernel_pair.h').write_text(pair_header(pair, m, n, k, trans_a, trans_b, half))
    return dict(case=target.name, shape=[m,n,k], layout=layout, dtype=dtype, plan=plan,
                variants=variants)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('out', type=Path)
    p.add_argument('--extended', action='store_true')
    args = p.parse_args()
    if args.extended:
        cases = [(*shape, layout, 'f16', plan) for shape, layout, plan in
                 itertools.product(((16,32,32),(32,64,64)), ('NN','TT'),
                                   ('full','no-unroll','no-init','no-staging',
                                    'no-store','no-promotion','no-reuse'))]
        cases += [
            (8,64,64,'TN','f16','full'),
            (64,32,16,'NT','f16','full'),
            (32,32,128,'TT','f16','full'),
            (64,16,256,'NN','f16','full'),
            (16,128,32,'TT','f16','full'),
            (8,256,16,'NN','f16','full'),
        ]
    else:
        cases = [(*shape, layout, 'f16', 'full') for shape, layout in
                 itertools.product(((8,32,16),(16,16,32),(16,32,32),
                                    (32,16,64),(32,64,64),(16,64,128)), ('NN','TT'))]
        cases += [(16,32,32,l,'f16','full') for l in ('TN','NT')]
        cases += [(16,32,32,'NN','f32','full'), (8,16,32,'TT','f16','narrow')]
    manifest = []
    for case in cases:
        row = write_pair(args.out, *case)
        manifest.append(row)
        print(row['case'], row['variants'][1]['markers']['sycl.register_tile_rows'], flush=True)
    (args.out/'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')


if __name__ == '__main__':
    main()
