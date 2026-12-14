"""Measure a residual read after a single dot with active LDS reuse."""
import itertools
import json
from pathlib import Path
import re
import sys

import triton
import triton.language as tl

from cases import FULL, SMALL
from interactions import combine
from prepare import MARKERS, fingerprint
from prepare_factorial import driver, once
from register_accumulator import Tensor


@triton.jit(do_not_specialize=['m', 'n', 'k'])
def residual(x, y, z, m, n, k, M: tl.constexpr, N: tl.constexpr,
             K: tl.constexpr, TA: tl.constexpr, TB: tl.constexpr):
    g = tl.program_id(0)
    r, c, h = tl.arange(0, M), tl.arange(0, N), tl.arange(0, K)
    # Read the larger input again after the dot as a row-major residual.
    ar = h[None, :] * M + r[:, None] if TA else r[:, None] * K + h[None, :]
    br = c[None, :] * K + h[:, None] if TB else h[:, None] * N + c[None, :]
    a = tl.load(x + g*M*K + ar, (r[:, None] < m) & (h[None, :] < k), 0.)
    b = tl.load(y + g*K*N + br, (h[:, None] < k) & (c[None, :] < n), 0.)
    product = tl.dot(a, b)
    index = g*M*N + r[:, None]*N + c[None, :]
    mask = (r[:, None] < m) & (c[None, :] < n)
    if M == K:
        skip = tl.load(y + index, mask, 0.)
    else:
        skip = tl.load(x + index, mask, 0.)
    tl.store(z + index, skip - product, mask)


def main():
    root = Path(sys.argv[1])
    main_src = driver(Path(__file__).resolve().parent.parent / 'matmul-microtile/paired_driver.cpp')
    main_src = once(main_src, 'result[address(C, g, stage, bch, r, c)] = sum;',
                    'auto i = address(C, g, stage, bch, r, c);\n'
                    '            result[i] = valueOf(M == K ? b[i] : a[i]) - sum;')
    # A fresh build should keep both sides of the staging comparison
    # identical, while reuse should still save one whole buffer.
    rows = []
    for shape, layout in itertools.product(((8, 32, 8), (32, 8, 8), (8, 128, 8), (128, 8, 8)),
                                           ('NN', 'TT')):
        m, n, k = shape
        case = 'x'.join(map(str, shape)) + '-' + layout + '-reuse'
        folder = root / case
        folder.mkdir(parents=True)
        tensors = [Tensor([0.] * (3 * size)) for size in (m*k, k*n, m*n)]
        programs, variants = [], []
        for index in range(4):
            reuse, small = bool(index % 2), bool(index // 2)
            opts = FULL | dict(reuse_local_memory=reuse, small_tile_staging=small)
            compiled = residual.warmup(*tensors, m-1, n-3, k-1, M=m, N=n, K=k,
                                       TA=layout[0] == 'T', TB=layout[1] == 'T', grid=(3,), **opts)
            ir, code = str(compiled.asm['memir']), compiled.asm['sycl']
            if isinstance(code, bytes):
                code = code.decode()
            (folder / f'v{index}.memir').write_text(ir)
            (folder / f'v{index}.sycl').write_text(code)
            lds = re.search(r'SYCL local storage: (\d+) -> (\d+) bytes', code)
            before, after = map(int, lds.groups())
            print(case, index, ir.count(SMALL), before, after, flush=True)
            assert not ir.count(SMALL) and before - after == reuse * m*n*4
            assert 'mfma' not in code.lower()
            markers = {key: ir.count(key) for key in (*MARKERS, 'sycl.register_accumulator',
                                                        'arith.mulf', 'arith.addf', 'scf.if')}
            assert markers['sycl.accumulator_init_forwarded'] == 1
            variants.append(dict(markers=markers, small=ir.count(SMALL), sha256=fingerprint(code),
                                 lds=[before, after], distributed=ir.count('sycl.distribution_depth')))
            programs.append(code)
        assert programs[:2] == programs[2:] and programs[0] != programs[1]
        for i in range(2):
            assert (folder / f'v{i}.memir').read_bytes() == (folder / f'v{i+2}.memir').read_bytes()
        header = combine(programs, '', *shape, layout)
        header = header.replace('using Input = triton_sycl_float16;', 'using Input = float;')
        (folder / 'kernel_pair.h').write_text(once(header, 'Half = true;', 'Half = false;'))
        (folder / 'main.cpp').write_text(main_src)
        rows.append(dict(case=case, axis='reuse', marker=None, shape=shape, layout=layout,
                         options=FULL, group_stride=m*n, group_span=m*n, variants=variants))
    (root / 'manifest.json').write_text(json.dumps(rows, indent=2) + '\n')


if __name__ == '__main__':
    main()
