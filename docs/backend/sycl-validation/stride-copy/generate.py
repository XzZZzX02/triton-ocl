"""Compile once per input/shape, exercise several runtime output layouts."""
import json
from pathlib import Path
import sys

import triton
import triton.language as tl
from full_stack_ablation import ALL
from prepare import fingerprint, pair_header
from register_accumulator import Tensor

FULL = ALL | dict(half_store_distribution=True, matmul_register_tiling_2col=True,
                  matmul_microtile=True, small_tile_staging=True, small_tile_store=True,
                  vectorize_memory=True, exact_half_widening=True, short_copy_distribution=True)


@triton.jit(do_not_specialize=['read_end', 'write_end', 'sb', 'sr', 'sc', 'start'])
def move(x, y, read_end, write_end, sb, sr, sc, start,
         B: tl.constexpr, R: tl.constexpr, C: tl.constexpr,
         X0: tl.constexpr, X1: tl.constexpr, X2: tl.constexpr, X3: tl.constexpr,
         PITCH: tl.constexpr, MODE: tl.constexpr):
    pid = tl.program_id(0)
    if B > 1:
        a = tl.arange(0, B)[:, None, None]
        b = tl.arange(0, R)[None, :, None]
        c = tl.arange(0, C)[None, None, :]
    elif R > 1:
        a = 0
        b = tl.arange(0, R)[:, None]
        c = tl.arange(0, C)[None, :]
    else:
        a = 0
        b = 0
        c = tl.arange(0, C)
    lane = ((pid * B + a) * R + b) * C + c
    src = x + pid * PITCH + a * X0 + b * X1 + c * X2 + X3
    val = tl.load(src, lane < read_end, -7.)
    dst = y + pid * PITCH + start + a * sb + b * sr
    if MODE == 'row':
        dst = dst + c
    else:
        dst = dst + c * sc
    valid = lane < write_end
    if MODE == 'holes':
        valid = valid & (lane % 5 != 2)
    tl.store(dst, val, valid)


def cases(suite):
    for half in (False, True):
        if suite == 'pilot':
            for shape in [(1, 1, 64), (1, 4, 32), (2, 8, 8)]:
                yield shape, half, 'dense', 'all', 'full'
            yield (1, 4, 32), half, 'dense', 'row', 'full'
        elif suite == 'held':
            for shape, source in [((1, 1, 128), 'scalar'), ((1, 16, 4), 'broadcast'),
                                  ((1, 8, 16), 'trans'), ((4, 4, 8), 'reverse'),
                                  ((2, 4, 8), 'negative')]:
                yield shape, half, source, 'holes', 'full'
            for stack in ('alone', 'full'):
                yield (1, 8, 8), half, 'negative', 'all', stack
            for n in (32, 256):
                yield (1, 1, n), half, 'dense', 'all', 'full'
            yield (1, 8, 16), half, 'trans', 'all', 'disabled'


def generate(out, shape, half, source, mode, stack):
    b, r, c = shape
    n = b * r * c
    pitch = n * 4
    row, col = dict(dense=(c, 1), trans=(1, r), negative=(-c-1, 1), reverse=(c, -1),
                    broadcast=(0, 1), scalar=(0, 0))[source]
    x = ((r-1)*abs(row)+(c-1)*abs(col)+1, row, col,
         max(0, -(r-1)*row)+max(0, -(c-1)*col))
    assert x[0]*b <= pitch
    name = '-'.join(('x'.join(map(str, shape)), 'f16' if half else 'f32', source, mode, stack))
    folder = out / name
    folder.mkdir(parents=True)
    opts = dict(distribute_work=True) if stack == 'alone' else FULL | dict(distribute_work=stack != 'disabled')
    arrays = [Tensor([0.] * (3 * pitch), half) for _ in range(2)]
    expected = 64 <= n < 256 and stack != 'disabled'
    pair = []
    dispatch = 'if (blockX * blockY * blockZ >= 32ULL && disjoint_strides()) {'
    for enabled in (False, True):
        kernel = move.warmup(*arrays, 3*n-3, 3*n-1, r*c, c, 1, 0, B=b, R=r, C=c,
                             X0=x[0], X1=x[1], X2=x[2], X3=x[3], PITCH=pitch, MODE=mode,
                             grid=(3,), **opts, strided_copy_distribution=enabled)
        ir = str(kernel.asm['memir'])
        code = kernel.asm['sycl']
        if isinstance(code, bytes):
            code = code.decode()
        pair.append(code)
        (folder / f'v{int(enabled)}.memir').write_text(ir)
        (folder / f'v{int(enabled)}.sycl').write_text(code)
        assert ir.count('sycl.strided_copy') == int(expected and enabled), name
        assert code.count(dispatch) == 2 * int(expected and enabled), name
        if expected and enabled:
            assert code.count('fence_space::global_and_local') == 1
            assert ir.count('sycl.scalar_half_bits') == 2 * half
    assert (pair[0] != pair[1]) == expected
    header = pair_header(pair, r, c, 1, False, False, half, entry=kernel.name)
    # Observe the actual host branch without editing either device kernel.
    header = 'static bool selected = false;\n' + header.replace(
        dispatch, 'if ((selected = blockX * blockY * blockZ >= 32ULL && disjoint_strides())) {')
    header += f'\nconstexpr int Batches = {b}, Pitch = {pitch};\n'
    header += f'constexpr int X[] = {{{",".join(map(str, x))}}};\n'
    header += f'constexpr bool Holes = {int(mode == "holes")}, Scheduled = {int(expected)};\n'
    (folder / 'kernel_pair.h').write_text(header)
    (folder / 'main.cpp').write_bytes(Path(__file__).with_name('driver.cpp').read_bytes())
    print(name, expected, flush=True)
    return dict(case=name, active=expected, shape=shape, half=half, x=x, pitch=pitch, mode=mode,
                options=opts, hashes=list(map(fingerprint, pair)))


if __name__ == '__main__':
    out = Path(sys.argv[1])
    rows = [generate(out, *params) for params in cases(out.name)]
    assert rows
    (out / 'manifest.json').write_text(json.dumps(rows, indent=2)+'\n')
