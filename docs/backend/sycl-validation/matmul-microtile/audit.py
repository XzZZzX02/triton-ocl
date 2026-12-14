"""Audit the paired device results and their source provenance."""
import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path
from statistics import median


MICROTILE = 'sycl.register_tile_rows'
COUNTS = {'pilot': 16, 'extended': 34, 'layouts': 48, 'interactions': 34}
LOCAL64 = (64, 1, 1)


def checksums(path):
    lines = [line.split('  ', 1) for line in path.read_text().splitlines()]
    result = {name: digest for digest, name in lines}
    assert len(result) == len(lines), path
    return result


def verify(root, hashes):
    for name, expected in hashes.items():
        assert hashlib.sha256((root / name).read_bytes()).hexdigest() == expected, name


def launches(suite, case):
    yield 3, LOCAL64, 'tail', 'finite'
    if suite == 'layouts':
        yield 3, (4, 4, 4), 'tail', 'ieee'
        if not case.startswith('layout_'):
            yield 3, (3, 5, 1), 'unit', 'ieee'
            yield 3, LOCAL64, 'empty', 'ieee'
    if suite in ('interactions', 'pilot', 'extended') or (
        suite == 'layouts' and not case.startswith('layout_')
    ):
        groups = 256 if suite in ('pilot', 'extended') else 96
        for size in ((48, 64, 128, 256) if suite == 'extended' else (64, 128)):
            yield groups, (size, 1, 1), 'full', 'finite'
    if suite == 'pilot' and case in (
        '16x16x32-NN-f16-full', '32x64x64-TT-f16-full',
        '8x16x32-TT-f16-narrow', '16x32x32-NN-f32-full',
    ):
        yield 3, (4, 4, 4), 'tail', 'ieee'
        yield 3, (3, 5, 1), 'unit', 'ieee'
        yield 3, LOCAL64, 'empty', 'ieee'
        yield 3, (1, 1, 1), 'full', 'ieee'


def stats(rows):
    if not rows:
        return {}
    ratios = [median(timing) for timing in rows]
    return dict(contexts=len(rows), improving_contexts=sum(x < 1 for x in ratios),
                all_rounds_improving=sum(max(x) < 1 for x in rows),
                min_ratio=min(ratios), median_ratio=median(ratios), max_ratio=max(ratios))


def job(root, suite, job_id):
    root /= job_id
    manifests = list(root.glob('SHA256SUMS-*'))
    assert manifests, root
    for path in manifests:
        verify(root, checksums(path))
    accounting = (root / f'{job_id}.accounting.txt').read_text().strip().split('|')
    assert accounting[:3] == [job_id, 'COMPLETED', '0:0'], accounting
    manifest = f'{suite}/manifest.json'
    sources = checksums(root / suite / 'sources.sha256')
    binaries = checksums(root / suite / 'binaries.sha256')
    verify(root, {manifest: sources[manifest]})
    rows = json.loads((root / manifest).read_text())
    cases = {row['case'] for row in rows}
    assert len(cases) == len(rows) == COUNTS[suite]
    assert binaries.keys() == {f'{suite}/{case}/run' for case in cases}
    log = (root / f'{job_id}.log').read_text()
    assert 'gfx906:' in log and 'COUNT=1' in log and 'Mismatch at' not in log
    total_checks = total_samples = 0
    groups = defaultdict(list)
    pairs = defaultdict(dict)
    recorded = []
    for row in rows:
        case = row['case']
        before, after = row['variants']
        for label, variant in zip(('baseline', 'microtile'), row['variants'], strict=True):
            source = f'{suite}/{case}/{label}.sycl'
            assert sources[source] == variant['source_sha256'], source
            if (root / source).exists():
                verify(root, {source: sources[source]})
        active = bool(after['markers'][MICROTILE])
        if suite == 'interactions':
            assert active == bool(before['markers'][MICROTILE]) == (row['schedule'] == 'microtile')
            if row['axis'] == 'reuse':
                assert before['reused'] == 0 and after['reused'] == 2
                assert before['lds'][1] > after['lds'][1]
            else:
                marker = 'sycl.' + {'init': 'accumulator_init_forwarded',
                                   'staging': 'cooperative_load_staging',
                                   'store': 'terminal_store_distribution',
                                   'unroll': 'ordered_reduction_unroll'}[row['axis']]
                assert before['markers'][marker] == 0 < after['markers'][marker]
        else:
            assert before['markers'][MICROTILE] == 0
            assert before['lds'] == after['lds']
            assert active == (before['source_sha256'] != after['source_sha256'])
        for grid, local, bounds, data in launches(suite, case):
            local_name = 'x'.join(map(str, local))
            config = f'g{grid}-{local_name}-{bounds}-{data}'
            filename = f'{case}-{config}.jsonl'
            recorded.append(filename)
            events = [json.loads(line) for line in
                      (root / f'{job_id}-events' / filename).read_text().splitlines()]
            rounds, samples = (5, 63) if data == 'finite' else (1, 0)
            assert len(events) == 2 * rounds, filename
            m, n, _ = row['shape']
            geometry = row.get('geometry')
            elements = ((grid - 1) * geometry[2][4] + row['stages'] * geometry[2][3]
                        if geometry else grid * m * n) + 7
            for i, event in enumerate(events):
                assert (event['round'], event['enabled']) == divmod(i, 2), filename
                assert event['grid'] == grid and tuple(event['local']) == local, filename
                assert event['bounds'] == bounds and event['data'] == data, filename
                assert event['elements_checked'] == elements, filename
                times = event['samples_ns']
                assert len(times) == samples and all(type(x) is int and x > 0 for x in times), filename
                total_checks += elements
                total_samples += samples
            if not samples:
                continue
            ratios = [median(b['samples_ns']) / median(a['samples_ns'])
                      for a, b in zip(events[::2], events[1::2], strict=True)]
            if suite == 'interactions':
                name = f"{row['axis']}/{row['schedule']}"
                key = (case.removesuffix('-' + row['schedule']), config)
                pairs[key][row['schedule']] = median(ratios)
            else:
                name = 'active' if active else 'equal_source'
            groups[name].append(ratios)
    actual = {f.name for f in (root / f'{job_id}-events').glob('*.jsonl')}
    assert actual == set(recorded) and len(actual) == len(recorded)
    interactions = defaultdict(list)
    for (case, config), both in sorted(pairs.items()):
        a, b = both['baseline'], both['microtile']
        axis = 'reuse' if case == 'reuse-off' else case.split('-no-')[1]
        interactions[axis].append(dict(case=case, launch=config, ratio_1x4=a,
                                       ratio_2x2=b, interaction=b/a))
    return dict(suite=suite, node=accounting[4], cases=len(cases), launches=len(recorded),
                elements_checked=total_checks, samples_ns=total_samples,
                timing={name: stats(timings) for name, timings in sorted(groups.items())},
                interactions=dict(interactions))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('runs', type=Path)
    parser.add_argument('jobs', nargs='+', help='SUITE:JOB_ID')
    args = parser.parse_args()
    results = {}
    for pair in args.jobs:
        suite, job_id = pair.split(':')
        results[job_id] = job(args.runs, suite, job_id)
    print(json.dumps(results, indent=2))


if __name__ == '__main__':
    main()
