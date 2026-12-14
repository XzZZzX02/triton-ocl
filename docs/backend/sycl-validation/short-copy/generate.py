"""Generate paired kernels for a masked load, snapshot, and masked store."""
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
                  vectorize_memory=True, exact_half_widening=True)


@triton.jit(do_not_specialize=['read_end', 'write_end', 'stride'])
def move(x, y, read_end, write_end, stride, B: tl.constexpr, R: tl.constexpr, C: tl.constexpr,
         X0: tl.constexpr, X1: tl.constexpr, X2: tl.constexpr, X3: tl.constexpr,
         Y0: tl.constexpr, Y1: tl.constexpr, Y2: tl.constexpr, Y3: tl.constexpr,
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
    if MODE == 'dynamic':
        dst = y + pid * PITCH + a * Y0 + b * stride + c * Y2 + Y3
    else:
        dst = y + pid * PITCH + a * Y0 + b * Y1 + c * Y2 + Y3
    valid = lane < write_end
    if MODE == 'holes':
        valid = valid & (lane % 5 != 2)
    if MODE == 'collision':
        valid = valid & (b == 0)
    tl.store(dst, val, valid)


def mapping(shape, layout):
    batches, rows, cols = shape
    r, c = {'dense': (cols, 1), 'trans': (1, rows), 'reverse': (cols, -1),
            'padded': (cols + 7, 1), 'negative': (-cols - 1, 1),
            'skip': (cols * 3, 3), 'broadcast': (0, 1), 'scalar': (0, 0),
            'overlap': (cols // 2, 1), 'interleave': (rows + 1, rows),
            'back': (rows + 1, -rows)}[layout]
    base = max(0, -r * (rows - 1)) + max(0, -c * (cols - 1))
    span = (rows - 1) * abs(r) + (cols - 1) * abs(c) + 1
    return (span, r, c, base), batches * span


def cases(suite):
    if suite == 'pilot':
        for half in (False, True):
            for shape, src, dst in [((1, 1, 64), 'dense', 'dense'), ((1, 1, 128), 'dense', 'reverse'),
                                    ((1, 8, 8), 'trans', 'padded'), ((1, 4, 32), 'negative', 'trans'),
                                    ((2, 4, 16), 'dense', 'reverse')]:
                yield shape, src, dst, half, 'plain', 'full'
            for mode in ('dynamic', 'collision'):
                yield (1, 4, 32), 'dense', 'overlap' if mode == 'collision' else 'dense', half, mode, 'full'
    elif suite == 'extended':
        for half in (False, True):
            for shape, src, dst in [((1, 1, 128), 'scalar', 'skip'), ((1, 16, 4), 'broadcast', 'negative'),
                                    ((1, 32, 4), 'trans', 'skip'), ((2, 8, 4), 'padded', 'trans'),
                                    ((4, 4, 8), 'reverse', 'negative'), ((1, 8, 16), 'skip', 'dense')]:
                yield shape, src, dst, half, 'holes', 'full'
            for shape in ((1, 1, 32), (1, 8, 32), (1, 16, 32)):
                yield shape, 'dense', 'dense', half, 'plain', 'full'
            for stack in ('alone', 'disabled'):
                yield (1, 8, 16), 'trans', 'reverse', half, 'plain', stack
    elif suite == 'additional':
        for half in (False, True):
            yield (1, 1, 128), 'scalar', 'skip', half, 'holes', 'full'
            yield (1, 1, 64), 'scalar', 'dense', half, 'plain', 'alone'
            for shape, src, dst in [((1, 4, 32), 'dense', 'interleave'), ((1, 8, 8), 'trans', 'back'),
                                    ((2, 4, 8), 'negative', 'interleave'), ((4, 2, 16), 'padded', 'back')]:
                yield shape, src, dst, half, 'plain', 'full'
            for stack in ('full', 'alone'):
                yield (1, 16, 8), 'reverse', 'padded', half, 'holes', stack


def generate(root, shape, src, dst, half, mode, stack):
    b, r, c = shape
    x, span_x = mapping(shape, src)
    y, span_y = mapping(shape, dst)
    pitch = max(span_x, span_y)
    n = b * r * c
    name = '-'.join(('x'.join(map(str, shape)), 'f16' if half else 'f32', src, dst, mode, stack))
    folder = root / name
    folder.mkdir(parents=True)
    arrays = [Tensor([0.] * (3 * pitch), half) for _ in range(2)]
    opts = dict(distribute_work=True) if stack == 'alone' else FULL | dict(distribute_work=stack != 'disabled')
    expected = (64 <= n < 256 and mode not in ('dynamic', 'collision')
                and stack != 'disabled')
    programs = []
    for active in (0, 1):
        kernel = move.warmup(*arrays, 3*n-3, 3*n-1, y[1], B=b, R=r, C=c, PITCH=pitch,
                             X0=x[0], X1=x[1], X2=x[2], X3=x[3], Y0=y[0], Y1=y[1], Y2=y[2], Y3=y[3],
                             MODE=mode, grid=(3,), **opts, short_copy_distribution=bool(active))
        code = kernel.asm['sycl']
        if isinstance(code, bytes):
            code = code.decode()
        ir = str(kernel.asm['memir'])
        (folder / f'v{active}.memir').write_text(ir)
        (folder / f'v{active}.sycl').write_text(code)
        assert ir.count('sycl.short_copy_input') == ir.count('sycl.short_copy_output') == active * expected, name
        assert code.count('fence_space::global_and_local') == active * expected, name
        assert ir.count('sycl.short_copy_min_group = 32 : i64') == active * expected, name
        assert code.count('if (blockX * blockY * blockZ >= 32ULL)') == 2 * active * expected
        assert code.count('if constexpr (triton_sycl_short_copy)') == 2 * active * expected
        if active and expected:
            for tag in ('true', 'false'):
                assert code.count(f'{kernel.name}<{tag}>(item') == 2
            assert ir.count('sycl.distribution_depth') == 2 and code.count('get_local_linear_id') == 2
            assert ir.count('sycl.scalar_half_bits') == (2 if half else 0)
        programs.append(code)
    assert (programs[0] != programs[1]) == expected
    header = pair_header(programs, r, c, 1, False, False, half, entry=kernel.name)
    header += f'\nconstexpr int Batches = {b}, Pitch = {pitch};\n'
    header += f'constexpr int X[] = {{{",".join(map(str, x))}}}, Y[] = {{{",".join(map(str, y))}}};\n'
    header += f'constexpr bool Holes = {str(mode == "holes").lower()}, Collision = {str(mode == "collision").lower()};\n'
    (folder / 'kernel_pair.h').write_text(header)
    (folder / 'main.cpp').write_bytes(Path(__file__).with_name('driver.cpp').read_bytes())
    print(name, expected, flush=True)
    return dict(case=name, active=expected, shape=shape, half=half, x=x, y=y, pitch=pitch, mode=mode,
                options=opts, hashes=[fingerprint(code) for code in programs])


if __name__ == '__main__':
    out = Path(sys.argv[1])
    rows = [generate(out, *args) for args in cases(out.name)]
    assert rows
    (out / 'manifest.json').write_text(json.dumps(rows, indent=2) + '\n')
