"""Audit the same-source residual control with both initial orders on both nodes."""
from pathlib import Path
import json
from statistics import median
import sys

from audit import hashes, read


def main(root):
    if not __debug__:
        raise RuntimeError('Run without -O')
    hashes(root / 'content.sha256', root)
    reference = None
    for job, node in [('23791806', 'f05r1n11'), ('23791807', 'f12r3n09')]:
        record = (root / f'{job}.accounting.txt').read_text().strip().split('|')
        assert record[:3] == [job, 'COMPLETED', '0:0'] and record[-1] == node
        log = (root / f'{job}.log').read_text()
        assert 'gfx906:' in log and 'residual/8x32x8-TT-reuse/run: OK' in log
        files = hashes(root / f'{job}-events.sha256', root)
        assert len(files) == 4 and f'{job}-events/kernels.ll' in files
        isa = read(root / f'{job}-text.json')
        assert [row['name'] for row in isa] == ['baseline', 'microtile', 'v2', 'v3']
        assert all(row['bytes'] == 3368 for row in isa)
        a, b, c, d = [row['sha256'] for row in isa]
        assert a == c and b == d and a != b
        assert reference is None or reference == isa
        reference = isa
        for order in ('check', '0', '1'):
            path = f'{job}-events/{order}.jsonl'
            assert path in files
            rows = [json.loads(line) for line in (root / path).read_text().splitlines()]
            rounds, count = (1, 0) if order == 'check' else (12, 256)
            assert len(rows) == 4 * rounds
            for i, row in enumerate(rows):
                assert (row['round'], row['enabled']) == divmod(i, 4)
                assert row['grid'] == 96 and row['local'] == [128, 1, 1]
                assert row['bounds'] == 'full' and row['data'] == 'finite'
                assert row['elements_checked'] == 96 * 8 * 32 + 7
                assert len(row['samples_ns']) == count and all(t > 0 for t in row['samples_ns'])
            if count:
                values = [median(row['samples_ns']) for row in rows]
                for i in (0, 1):
                    ratio = median(b / a for a, b in zip(values[i::4], values[i+2::4], strict=True))
                    print(f'{node} order={order} reuse={i} duration={100 * (ratio-1):+.2f}%')


if __name__ == '__main__':
    main(Path(sys.argv[1]))
