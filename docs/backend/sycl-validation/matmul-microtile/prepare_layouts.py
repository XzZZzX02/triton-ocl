"""Build the 44 model-style layout pairs and physical batch/reuse fixtures."""
import argparse
import json
from pathlib import Path
import re

import triton
import triton.language as tl

from model_layout_semantics import CASES, LAYOUTS, physical_strides
from prepare import MARKERS, fingerprint, pair_header
from full_stack_ablation import ALL
from register_accumulator import Tensor


@triton.jit(do_not_specialize=['m', 'n', 'k'])
def dot(x, y, z, m, n, k, M: tl.constexpr, N: tl.constexpr, K: tl.constexpr,
        B: tl.constexpr, S: tl.constexpr,
        Xr: tl.constexpr, Xc: tl.constexpr, Xb: tl.constexpr,
        Xs: tl.constexpr, Xp: tl.constexpr, Xq: tl.constexpr,
        Yr: tl.constexpr, Yc: tl.constexpr, Yb: tl.constexpr,
        Ys: tl.constexpr, Yp: tl.constexpr, Yq: tl.constexpr,
        Zr: tl.constexpr, Zc: tl.constexpr, Zb: tl.constexpr,
        Zs: tl.constexpr, Zp: tl.constexpr, Zq: tl.constexpr):
    g = tl.program_id(0)
    r, c, h = tl.arange(0, M), tl.arange(0, N), tl.arange(0, K)
    for s in tl.static_range(S):
        xa = x + Xq + g * Xp + s * Xs
        yb = y + Yq + g * Yp + s * Ys
        zc = z + Zq + g * Zp + s * Zs
        if B == 1:
            a = tl.load(xa + r[:, None] * Xr + h[None, :] * Xc,
                        (r[:, None] < m) & (h[None, :] < k), 0.)
            b = tl.load(yb + h[:, None] * Yr + c[None, :] * Yc,
                        (h[:, None] < k) & (c[None, :] < n), 0.)
            tl.store(zc + r[:, None] * Zr + c[None, :] * Zc, tl.dot(a, b),
                     (r[:, None] < m) & (c[None, :] < n))
        else:
            t = tl.arange(0, B)
            a = tl.load(xa + t[:, None, None] * Xb +
                        r[None, :, None] * Xr + h[None, None, :] * Xc,
                        (r[None, :, None] < m) & (h[None, None, :] < k), 0.)
            b = tl.load(yb + t[:, None, None] * Yb +
                        h[None, :, None] * Yr + c[None, None, :] * Yc,
                        (h[None, :, None] < k) & (c[None, None, :] < n), 0.)
            tl.store(zc + t[:, None, None] * Zb +
                     r[None, :, None] * Zr + c[None, None, :] * Zc,
                     tl.dot(a, b), (r[None, :, None] < m) & (c[None, None, :] < n))


def geometry(rows, cols, transposed, batches, stages, padding=0,
             reversed_axis=None, broadcast_axis=None, broadcast_grid=False):
    dr, dc, _ = physical_strides(rows, cols, transposed,
                                 2 if transposed and padding else 1, padding)
    if reversed_axis == 'row':
        dr = -dr
    if reversed_axis == 'column':
        dc = -dc
    if broadcast_axis == 'row':
        dr = 0
    if broadcast_axis == 'column':
        dc = 0
    low = min(0, (rows-1)*dr) + min(0, (cols-1)*dc)
    high = max(0, (rows-1)*dr) + max(0, (cols-1)*dc)
    batch_stride = high - low + 15
    stage_stride = batch_stride * batches
    return dr, dc, batch_stride, stage_stride, 0 if broadcast_grid else stage_stride*stages, 7-low


def spec(case):
    if case.startswith('layout_'):
        _, rank, layout, dtype, broadcast, *variant = case.split('_')
        # Both 2D (no input broadcast across programs) and 3D grid-batched
        # layouts use three independent outputs to exercise the same launch.
        assert rank == '3d' or broadcast == 'none'
        index = (LAYOUTS.index(layout) + ('none', 'a', 'b').index(broadcast)) % 3
        return ((8,32,16),(16,16,32),(32,16,64))[index], layout, dtype, broadcast, '_'.join(variant), 1, 1
    if case.startswith('rank3-'):
        return (8,16,32), case.split('-')[1], 'f16', 'none', '', 2, 1
    assert case in ('reuse-on', 'reuse-off')
    return (16,16,32), 'nn', 'f16', 'none', '', 1, 2


def prepare(out, case):
    (m,n,k), layout, dtype, broadcast, variant, batches, stages = spec(case)
    half = dtype == 'f16'
    ax = geometry(m,k,layout[0] == 't',batches,stages,padding=3,
                  reversed_axis={'negative_a_rows':'row','negative_a_k':'column'}.get(variant),
                  broadcast_axis='row' if variant == 'broadcast_a_rows' else None,
                  broadcast_grid=broadcast == 'a')
    bx = geometry(k,n,layout[1] == 't',batches,stages,padding=5,
                  reversed_axis={'negative_b_k':'row','negative_b_cols':'column'}.get(variant),
                  broadcast_axis='column' if variant == 'broadcast_b_cols' else None,
                  broadcast_grid=broadcast == 'b')
    cx = geometry(m,n,False,batches,stages,padding=4)
    x, y, z = Tensor([0.]*3*ax[3]*stages,half), Tensor([0.]*3*bx[3]*stages,half), Tensor([0.]*3*cx[3]*stages)
    options = ALL | dict(reuse_local_memory=case != 'reuse-off')
    target = out / case
    target.mkdir(parents=True, exist_ok=True)
    pair, variants = [], []
    layout_args = {name+field: value for name, values in zip('XYZ', (ax,bx,cx))
                   for field, value in zip('rcbspq', values)}
    for enabled in (False, True):
        compiled = dot.warmup(x,y,z,m-1,n-3,k-1,M=m,N=n,K=k,B=batches,S=stages,
                              grid=(3,),**layout_args,**options,matmul_microtile=enabled)
        ir = str(compiled.asm['memir'])
        code = compiled.asm['sycl']
        if isinstance(code, bytes):
            code = code.decode()
        markers = {name: ir.count(name) for name in MARKERS}
        reused = re.search(r'sycl.local_buffers_reused = (\d+)', ir)
        local = re.search(r'SYCL local storage: (\d+) -> (\d+) bytes', code)
        assert local, case
        variant_stats = dict(enabled=enabled, markers=markers, lds=[int(v) for v in local.groups()],
                             reused=int(reused[1]) if reused else 0, source_sha256=fingerprint(code))
        variants.append(variant_stats)
        assert markers['sycl.register_tile = 4'] == (stages if half else 0), (case, ir)
        assert markers['sycl.register_tile_rows'] == (stages if enabled and half else 0), (case, ir)
        if half:
            loops = re.findall(r'(?m)^([ ]+).* = scf.for.*\{\n([\s\S]*?)^\1\}', ir)
            assert len(loops) == stages, (case, ir)
            for _, body in loops:
                factor = 4 if k >= 32 else 1
                loads = (4 if enabled else 5) * factor
                assert body.count('memref.load') == body.count('arith.extf') == loads, (case, body)
                assert body.count('arith.addf') == 4 * factor, (case, body)
        if case == 'reuse-on':
            assert variant_stats['reused'] and int(local[2]) < int(local[1]), (case, ir)
        name = 'microtile' if enabled else 'baseline'
        (target/f'{name}.memir').write_text(ir)
        (target/f'{name}.sycl').write_text(code)
        pair.append(code)
    off, on = variants
    assert off['lds'] == on['lds'] and off['reused'] == on['reused'], (case, variants)
    assert all(off['markers'][mk] == on['markers'][mk] for mk in MARKERS
               if mk != 'sycl.register_tile_rows'), (case, variants)
    if not half:
        assert pair[0] == pair[1], case
    header = '\n'.join(('#define LAYOUT_GEOMETRY',
                        f'constexpr int Batches = {batches}, Stages = {stages};',
                        *(f'constexpr std::array<int, 6> {name}{{{",".join(map(str, values))}}};'
                          for name, values in zip('ABC', (ax, bx, cx)))))
    (target/'kernel_pair.h').write_text(
        pair_header(pair,m,n,k,False,False,half,header,entry=compiled.name))
    return dict(case=case, shape=[m,n,k], layout=layout, dtype=dtype,
                batches=batches, stages=stages, geometry=[ax,bx,cx], variants=variants)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('out', type=Path)
    args = p.parse_args()
    manifest = []
    for case in ('rank3-nn','rank3-tt','reuse-on','reuse-off',*CASES):
        row = prepare(args.out, case)
        manifest.append(row)
        print(case, row['variants'][1]['markers']['sycl.register_tile_rows'],
              row['variants'][1]['reused'], flush=True)
    (args.out/'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')


if __name__ == '__main__':
    main()
