"""Check the LDS reuse interaction, fallback identity and prior suite coverage."""
import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path

from audit import SUITES, check_sources, hashes, job_results, read, stats


def replay(base, guard):
    older = base / 'checked'
    previous = hashes(older / 'replay.sha256')
    for suite in ('confirm', 'fresh'):
        previous.update(hashes(older / suite / 'sources.sha256'))
    current = hashes(guard / 'replay.sha256')
    assert current.keys() == {k for k in previous if not (k.startswith('fresh/') and k.endswith('/main.cpp'))}
    assert all(previous[k] == v for k, v in current.items())
    for suite in SUITES:
        path = f'{suite}/manifest.json'
        assert hashlib.sha256((guard / path).read_bytes()).hexdigest() == current[path]
    assert sum(p.endswith('.memir') for p in current) == sum(p.endswith('.sycl') for p in current) == 522
    tests = read(guard / 'contracts/results.json')
    old = [row for p in (guard / 'regressions').glob('*.json') for row in read(p)]
    assert len(tests) == 51 and len(old) == 1579
    assert all(row['status'] == 'PASS' for row in tests + old)
    return dict(matched_hashes=len(current), variants=522, contracts=len(tests), regressions=len(old))


def measure(root, jobs, fallback):
    rows, active, changed, binaries, _ = check_sources(root, root, 'residual', 8, expect_fallback=fallback)
    assert not changed and len(active) == (0 if fallback else 8)
    for row in rows:
        m, n, _ = row['shape']
        for i, variant in enumerate(row['variants']):
            before, after = variant['lds']
            assert before - after == i % 2 * m * n * 4
            assert variant['markers']['sycl.accumulator_init_forwarded'] == 1
    groups = defaultdict(list)
    results = {job: job_results(root, 'residual', job, flip, rows, active, changed, binaries, groups)
               for flip, job in enumerate(jobs)}
    assert len({item['node'] for item in results.values()}) == len(jobs)
    return dict(jobs=results, pooled={k: stats(v) for k, v in sorted(groups.items())})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('base', type=Path)
    parser.add_argument('supplement', type=Path)
    args = parser.parse_args()
    if not __debug__:
        raise RuntimeError('Run without -O')
    base, root = args.base, args.supplement
    hashes(base / 'content.sha256', base)
    hashes(root / 'content.sha256', root)
    guard = root / 'guard'
    proof = replay(base, guard)
    previous = hashes(root / 'residual/sources.sha256')
    current = hashes(guard / 'residual/sources.sha256')
    for row in read(root / 'residual/manifest.json'):
        prefix = 'residual/' + row['case'] + '/'
        for i in range(4):
            for ext in ('memir', 'sycl'):
                assert current[f'{prefix}v{i}.{ext}'] == previous[f'{prefix}v{i % 2}.{ext}']
    before = measure(root, ['23791743', '23791744'], False)
    after = measure(guard, ['23791774', '23791779'], True)
    print(json.dumps(dict(replay=proof, before=before, after=after), indent=2))


if __name__ == '__main__':
    main()
