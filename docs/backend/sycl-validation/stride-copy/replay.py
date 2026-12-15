"""Exercise both schedulers on the previous pass's actual Triton entry point."""
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'short-copy'))
from generate import FULL, Tensor, cases, mapping, move, fingerprint


def run(shape, src, dst, half, mode, stack):
    b, r, c = shape
    x, sx = mapping(shape, src)
    y, sy = mapping(shape, dst)
    pitch = max(sx, sy)
    arrays = [Tensor([0.] * (3 * pitch), half) for _ in range(2)]
    opts = dict(distribute_work=True) if stack == 'alone' else FULL | dict(distribute_work=stack != 'disabled')
    name = '-'.join(('x'.join(map(str, shape)), 'f16' if half else 'f32', src, dst, mode, stack))
    arms = []
    for old, new in [(False, False), (True, False), (False, True), (True, True)]:
        fn = move.warmup(*arrays, 3*b*r*c-3, 3*b*r*c-1, y[1], B=b, R=r, C=c, PITCH=pitch,
                         X0=x[0], X1=x[1], X2=x[2], X3=x[3], Y0=y[0], Y1=y[1], Y2=y[2], Y3=y[3],
                         MODE=mode, grid=(3,), **opts, short_copy_distribution=old,
                         strided_copy_distribution=new)
        code = fn.asm['sycl']
        if isinstance(code, bytes):
            code = code.decode()
        ir = str(fn.asm['memir'])
        assert ir.count('sycl.strided_copy') == int(new and mode == 'dynamic')
        arms.append(dict(sycl=fingerprint(code), memir=fingerprint(ir)))
    if mode == 'dynamic':
        assert arms[0] == arms[1] != arms[2] == arms[3]
    else:
        assert arms[0] == arms[2] and arms[1] == arms[3]
    return dict(case=name, arms=arms, dynamic=mode == 'dynamic')


if __name__ == '__main__':
    data = {s: [run(*case) for case in cases(s)] for s in ('pilot', 'extended', 'additional')}
    Path(sys.argv[1]).write_text(json.dumps(data, indent=2) + '\n')
    print('PASS', sum(map(len, data.values())), 'x 4 option combinations')
