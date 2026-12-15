"""Confirm that matrix schedules are unaffected, including the previous pass."""
import hashlib
import json
from pathlib import Path
import sys

from cases import inputs, FULL
from model_layout_semantics import CASES


def digest(blob):
    if isinstance(blob, str):
        blob = blob.encode()
    return hashlib.sha256(blob).hexdigest()


def main(output):
    rows = []
    options = FULL | dict(small_tile_staging=True, matmul_register_tiling_2col=True, small_tile_store=True)
    for shape in ((8, 16, 64), (8, 32, 16), (16, 32, 32)):
        m, n, k = shape
        for case in CASES:
            _, _, layout, dtype, broadcast, *variant = case.split('_')
            physical = (broadcast, '_'.join(variant), 1, 1)
            fn, tensors, args, *_ = inputs(shape, layout.upper(), dtype == 'f16', physical)
            pair = []
            for enabled in (False, True):
                compiled = fn.warmup(*tensors, m-1, n-3, k-1, M=m, N=n, K=k, grid=(3,),
                                     **args, **options, short_copy_distribution=True, strided_copy_distribution=enabled)
                ir = str(compiled.asm['memir'])
                assert 'sycl.short_copy' not in ir and 'sycl.strided_copy' not in ir
                markers = {key: ir.count('sycl.' + key) for key in (
                    'small_tile_store', 'small_tile_staging', 'register_tile_rows',
                    'cooperative_load_staging', 'terminal_store_distribution', 'two_column_launch_guard',
                    'ordered_reduction_unroll', 'accumulator_init_forwarded')}
                pair.append(dict(memir=digest(ir), sycl=digest(compiled.asm['sycl']), markers=markers))
            assert pair[0] == pair[1], (shape, case)
            rows.append(dict(case=case, shape=shape, pair=pair))
        print(shape, len(rows), flush=True)
    assert all(any(r['pair'][0]['markers'][key] for r in rows) for key in markers)
    output.write_text(json.dumps(rows, indent=2) + '\n')


if __name__ == '__main__':
    main(Path(sys.argv[1]))
