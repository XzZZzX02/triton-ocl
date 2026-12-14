import argparse
import hashlib
import itertools
import json
import re
import statistics
from pathlib import Path


def cases(job):
    if job == '23400774':
        for tile in (512, 1024):
            for kind, n in itertools.product(
                    ('masked', 'select', 'varying'), (16381, 1048559)):
                yield kind, tile, n, 64, 1, 0, None, 3, 63
            for n in (16381, 1048559):
                yield 'masked', tile, n, 128, 1, 0, None, 3, 63
            for n, x, y in ((0, 1, 1), (tile - 3, 3, 5), (2 * tile + 3, 8, 8)):
                yield 'masked', tile, n, x, y, 1, None, 1, 11
    elif job == '23400815':
        for level in (0, 1):
            for (tile, x), n in itertools.product(
                    ((512, 128), (1024, 256)), (8191, 16381, 32749, 65521, 1048559)):
                yield 'masked', tile, n, x, 1, 0, level, 5, 127
            yield 'masked', 512, 16381, 4, 32, 0, level, 5, 127
            yield 'select', 512, 16381, 128, 1, 0, level, 5, 127
    else:
        raise ValueError(f'Unknown uniform-phase job: {job}')


def verify_retest(archive):
    job = '23400815'
    expected = ({f'events/{job}/{p.name}' for p in (archive/'events'/job).glob('*.jsonl')}
                | {f'jit/{job}/ir-{tile}-{local}.ll'
                   for tile, local in itertools.product((512, 1024), (64, 128, 256))}
                | {f'{job}.log'})
    verified = set()
    for line in (archive/'retest.sha256').read_text().splitlines():
        digest, name = line.split('  ')
        assert name in expected - verified, name
        assert hashlib.sha256((archive/name).read_bytes()).hexdigest() == digest, name
        verified.add(name)
    assert verified == expected
    profiles = []
    for path in sorted((archive/'jit'/job).glob('*.ll')):
        modules = path.read_text().split(";---------------- Begin AdaptiveCpp IR dump --------------\n")[1:]
        entries = [name for module in modules for name in
                   re.findall(r'^define amdgpu_kernel void @("[^"]+"|\w+)', module, re.M)]
        assert len(entries) == len(modules), path
        assert all('target triple = "amdgcn-amd-amdhsa"' in m for m in modules), path
        original = [name for name in entries if 'profile_original' in name]
        specialized = [name for name in entries if 'profile_specialized' in name]
        assert len(original) == len(specialized) == 1, path
        other = [name for name in entries if name not in original + specialized]
        assert all('fill_kernel_usm' in name for name in other), path
        profiles.append(dict(file=path.name, original=len(original), specialized=len(specialized),
                             fill_kernels=len(other)))
    assert len(profiles) == 6
    return dict(files_verified=len(verified), jit=profiles)


def summarize(directory):
    checks = records = samples = 0
    contexts = []
    expected = {}
    for kind, tile, n, x, y, special, level, rounds, repeats in cases(directory.name):
        label = f'{kind}-{tile}-{n}-{x}x{y}'
        name = f'{label}-ieee{special}' if level is None else f'level{level}-{label}'
        expected[name] = tile, n, x, y, special, rounds, repeats
    files = sorted(directory.glob('*.jsonl'))
    assert {p.stem for p in files} == set(expected), directory
    for path in files:
        tile, n, x, y, special, rounds, repeats = expected[path.stem]
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        times = {}
        for row in rows:
            key = row['flag'], row['round'], row['enabled']
            assert key not in times and row['elements_checked'] == n + 7, path
            assert (row['tile'], row['n'], row['local'], row['special']) == (tile, n, [x, y], special), path
            assert row['grid'] == max(1, (n + tile - 1) // tile), path
            values = row['samples_ns']
            assert len(values) == repeats and all(type(v) is int and v > 0 for v in values), path
            times[key] = statistics.median(values)
            records += 1
            samples += len(values)
            checks += row['elements_checked']
        assert set(times) == set(itertools.product((0, 1), range(rounds), (0, 1))), path
        for flag in (0, 1):
            ratios = [
                (times[flag, round_, 1] / times[flag, round_, 0] - 1) * 100
                for round_ in range(rounds)
            ]
            contexts.append(dict(case=path.stem, flag=flag,
                                 median_change_pct=round(statistics.median(ratios), 2),
                                 rounds_pct=[round(r, 2) for r in ratios]))
    assert contexts, directory
    return dict(directory=directory.name, cases=len(files), records=records, samples=samples,
                checks=checks, contexts=contexts)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Audit paired uniform-phase device events.')
    parser.add_argument('archive', type=Path)
    args = parser.parse_args()
    archive = args.archive
    states = (archive/'device-states.tsv').read_text().splitlines()
    assert len(states) == 2
    reports = []
    for state, job in zip(states, ('23400774', '23400815')):
        job_id, status, exit_code, elapsed, node = state.split('|')
        assert (job_id, status, exit_code) == (job, 'COMPLETED', '0:0'), state
        log = (archive/f'{job}.log').read_text()
        assert 'gfx906:' in log and f'\n{node}\n' in log and 'COUNT=1' in log, job
        reports.append(dict(summarize(archive/'events'/job), node=node, elapsed=elapsed))
    print(json.dumps(dict(retest=verify_retest(archive), jobs=reports), indent=2))
