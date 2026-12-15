"""Compile the emitted host-only predicates and compare to a modular address oracle."""
import itertools
import json
import math
from pathlib import Path
import random
import re
import subprocess
import sys


def predicate(path, bits):
    src = path.read_text()
    blocks = re.findall(r'  auto disjoint_strides = .*?\n  };', src, re.S)
    assert len(blocks) == 2 and blocks[0] == blocks[1]
    assert f'mask = {(1 << bits)-1}ULL;' in blocks[0]
    return blocks[0]


def inputs(rank, width):
    bound = 1 << (width - 1)
    small = list(range(-9, 10)) + [-32, -31, 31, 32, 33, 64]
    yield from itertools.product(small, repeat=rank)
    rng = random.Random(777)
    edges = [-bound, -bound + 1, bound - 1, 0, 1, -1, 3, 16, 32, 65]
    for shift in range(1, 9):
        edges.extend([(bound >> shift) + delta for delta in (-1, 0, 1)])
    for _ in range(3072):
        yield tuple(rng.choice(edges) for _ in range(rank))
    for _ in range(2048):
        yield tuple(rng.randint(-bound, bound - 1) for _ in range(rank))


def main(root):
    samples = []
    for path in sorted((root / 'contracts').glob('*.sycl')):
        width = 64 if 'i64' in path.stem else 32
        bits = (63 if 'f16' in path.stem else 62) if 'wide' in path.stem else 32
        samples.append((path, width, bits, [4, 32], [3, 4]))
    for row in json.loads((root / 'pilot/manifest.json').read_text()):
        if row['mode'] == 'all':
            dims = [n for n in row['shape'] if n > 1]
            samples.append((root / 'pilot' / row['case'] / 'v1.sycl', 32, 32, dims,
                            list(range(7-len(dims), 7))))
    assert len(samples) == 12
    src = ['#include <algorithm>', '#include <cstdint>', '#include <iostream>',
           'int main() { int k; while (std::cin >> k) switch (k) {']
    for i, (path, width, bits, shape, args) in enumerate(samples):
        src.append(f'case {i}: {{')
        for a in args:
            src.append(f'int{width}_t var_{a}; if (!(std::cin >> var_{a})) return 2;')
        src.extend([predicate(path, bits), 'std::cout << disjoint_strides(); break; }'])
    src.append('default: return 1; } }')
    output = root / 'oracle.cpp'
    output.write_text('\n'.join(src) + '\n')
    exe = root / 'oracle'
    subprocess.run(['g++', '-std=c++17', '-O2', '-fsanitize=undefined', '-fsanitize-undefined-trap-on-error',
                    output, '-o', exe], check=True)
    results = {}
    for i, (path, width, bits, shape, _) in enumerate(samples):
        strides = list(inputs(len(shape), width))
        lines = ''.join(' '.join(map(str, (i, *s))) + '\n' for s in strides)
        answers = subprocess.check_output([exe], text=True, input=lines, timeout=30)
        assert len(strides) == len(answers) and set(answers) == {'0', '1'}
        grid = list(itertools.product(*map(range, shape)))
        assert len(grid) == math.prod(shape)
        safe, chosen = 0, 0
        for step, answer in zip(strides, answers):
            offsets = {sum(x*y for x, y in zip(p, step)) % (1 << bits) for p in grid}
            injective = len(offsets) == len(grid)
            assert answer == '0' or injective, (path, step)
            safe += injective
            chosen += int(answer)
        results[str(path.relative_to(root))] = dict(total=len(answers), unique=safe, chosen=chosen,
                                                    collisions=len(answers)-safe, bits=bits)
    (root / 'oracle.json').write_text(json.dumps(results, indent=2) + '\n')
    print('PASS', sum(r['total'] for r in results.values()), 'host dispatches')


if __name__ == '__main__':
    main(Path(sys.argv[1]).resolve())
