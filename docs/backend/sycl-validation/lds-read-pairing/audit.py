"""Audit paired device events, source hashes, and pass interactions."""
import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import re
from statistics import median

JOBS = {
    '23779423': 'pilot',
    '23779424': 'pilot',
    '23780652': 'extended',
    '23780683': 'layouts',
    '23781789': 'interactions',
    '23781790': 'interactions',
}
COUNTS = {'pilot': 14, 'extended': 24, 'layouts': 48, 'interactions': 24}
FACTORIAL_COUNTS = {'factorial': 2, 'exact-probe': 1, 'grouped-probe': 1}
PILOT_IEEE = {
    '16x32x32-NN-f16-micro', '16x32x32-NN-f16-tile',
    '32x64x64-TT-f16-micro', '8x16x32-NN-f16-untiled',
}
AXES = {
    'microtile': 'sycl.register_tile_rows',
    'unroll': 'sycl.ordered_reduction_unroll',
    'staging': 'sycl.cooperative_load_staging',
    'store': 'sycl.terminal_store_distribution',
    'init': 'sycl.accumulator_init_forwarded',
}


def read_json(path):
    return json.loads(path.read_text())


def checksums(path):
    records = [line.split('  ', 1) for line in path.read_text().splitlines()]
    result = {name: digest for digest, name in records}
    assert len(result) == len(records), path
    return result


def verify(root, hashes):
    for name, expected in hashes.items():
        assert hashlib.sha256((root / name).read_bytes()).hexdigest() == expected, name


def launch_configs(suite, case):
    yield 3, (64, 1, 1), 'tail', 'finite'
    for threads in ((48, 64, 128, 256) if suite == 'extended' else (64, 128)):
        yield 96, (threads, 1, 1), 'full', 'finite'
    yield 3, (4, 4, 4), 'tail', 'ieee'
    if suite == 'pilot' and case in PILOT_IEEE:
        yield 3, (3, 5, 1), 'unit', 'ieee'
        yield 3, (64, 1, 1), 'empty', 'ieee'


def summary(entries):
    ratios = [median(rounds) for rounds in entries]
    return dict(launches=len(ratios), faster=sum(x < 1 for x in ratios),
                ties=sum(x == 1 for x in ratios),
                every_round_faster=sum(max(x) < 1 for x in entries),
                min_ratio=min(ratios), median_ratio=median(ratios), max_ratio=max(ratios))


def check_job(root, location, job, binaries):
    accounting = (root / location / f'{job}.accounting.txt').read_text().strip().split('|')
    assert len(accounting) == 5 and accounting[:3] == [job, 'COMPLETED', '0:0']
    log = (root / location / f'{job}.log').read_text()
    assert re.search(r'^gfx906:', log, re.M)
    assert re.search(r'^HIP_DEVICE=.* COUNT=1$', log, re.M)
    assert 'Mismatch at' not in log
    verified = set(re.findall(r'^([^\n]+/run): OK$', log, re.M))
    assert verified == binaries.keys(), (job, verified ^ binaries.keys())
    hashes = checksums(root / location / f'{job}-events.sha256')
    # One pilot's LLVM is archived separately; the other has the same launch
    # files but its redundant JIT dump is represented only by its digest.
    for name in hashes:
        assert (root / name).is_file() or (job == '23779423' and name.endswith('.ll')), name
    verify(root, {name: digest for name, digest in hashes.items() if (root / name).is_file()})
    events = root / location / f'{job}-events'
    assert {str(p.relative_to(root)) for p in events.glob('*.jsonl')} == {
        name for name in hashes if name.endswith('.jsonl')}
    return accounting[4], events


def measured(file, variants, rounds, samples, grid, local, bounds, data, elements):
    events = [json.loads(line) for line in file.read_text().splitlines()]
    assert len(events) == rounds * variants, file
    for index, event in enumerate(events):
        assert (event['round'], event['enabled']) == divmod(index, variants), file
        assert event['grid'] == grid and tuple(event['local']) == local, file
        assert event['bounds'] == bounds and event['data'] == data, file
        assert event['elements_checked'] == elements, file
        times = event['samples_ns']
        assert len(times) == samples and all(type(x) is int and x > 0 for x in times), file
    if not samples:
        return []
    return [tuple(median(event['samples_ns']) for event in events[i:i + variants])
            for i in range(0, len(events), variants)]


def job_results(root, suite, job):
    prefix = root / suite
    manifest = f'{suite}/manifest.json'
    sources = checksums(prefix / 'sources.sha256')
    verify(root, {name: sha for name, sha in sources.items() if (root / name).is_file()})
    verify(root, checksums(prefix / 'harness.sha256'))
    assert manifest in sources, manifest
    rows = read_json(root / manifest)
    cases = {row['case'] for row in rows}
    assert len(rows) == len(cases) == COUNTS[suite]
    binaries = checksums(prefix / 'binaries.sha256')
    assert binaries.keys() == {f'{suite}/{case}/run' for case in cases}, suite
    node, event_path = check_job(root, Path('.'), job, binaries)
    timings = defaultdict(list)
    ablation = defaultdict(dict)
    counts = dict(value_checks=0, timed_events=0, launch_files=0)
    expected = set()
    for row in rows:
        case = row['case']
        before, after = row['variants']
        for label, variant in zip(('baseline', 'candidate'), (before, after), strict=True):
            assert variant['sha256'] == sources[f'{suite}/{case}/{label}.sycl'], case
        active = bool(after['packed'])
        if suite == 'interactions':
            axis, packing = row['axis'], row['packing']
            assert bool(after['packed']) == bool(packing)
            assert bool(before['packed']) == (bool(packing) and axis != 'unroll')
            if axis == 'reuse':
                assert after['lds'][1] < before['lds'][1], case
            else:
                marker = AXES[axis]
                assert before['markers'][marker] == 0 < after['markers'][marker], case
            key = f'{axis}/packing{packing}'
            assert before['sha256'] != after['sha256'], case
        else:
            assert not before['packed'] and before['lds'] == after['lds'], case
            assert before['markers'] == after['markers'], case
            assert active == (before['sha256'] != after['sha256']), case
            key = 'active' if active else 'equal_source'

        m, n, _ = row['shape']
        group_stride = stage_stride = m * n
        if suite == 'layouts' or (suite == 'interactions' and axis == 'reuse'):
            header = (root / 'layouts' / ('reuse-off' if suite == 'interactions' else case)
                      / 'kernel_pair.h').read_text()
            geometry = [int(v) for v in re.search(r'^constexpr std::array<int, 6> C\{([\d,]+)\};',
                                                   header, re.M)[1].split(',')]
            stage_stride, group_stride = geometry[3:5]
        for grid, local, bounds, data in launch_configs(suite, case):
            cfg = f'g{grid}-' + 'x'.join(map(str, local)) + f'-{bounds}-{data}'
            file = event_path / f'{case}-{cfg}.jsonl'
            expected.add(file.name)
            rounds, samples = (5, 63) if data == 'finite' else (1, 0)
            elements = (grid - 1) * group_stride + row['stages'] * stage_stride + 7
            medians = measured(file, 2, rounds, samples, grid, local, bounds, data, elements)
            counts['launch_files'] += 1
            counts['value_checks'] += 2 * rounds * elements
            counts['timed_events'] += 2 * rounds * samples
            if not medians:
                continue
            ratios = [b / a for a, b in medians]
            timings[key].append(ratios)
            if suite == 'interactions':
                ablation[axis, case.removesuffix(f'-packing{packing}'), cfg][packing] = median(ratios)
    assert {p.name for p in event_path.glob('*.jsonl')} == expected
    cross = defaultdict(list)
    for (axis, case, cfg), pair in sorted(ablation.items()):
        cross[axis].append(dict(case=case, launch=cfg, packing_off=pair[0],
                                packing_on=pair[1], ratio_of_ratios=pair[1] / pair[0]))
    return dict(suite=suite, node=node, **counts,
                timing={key: summary(val) for key, val in sorted(timings.items())},
                interactions=dict(cross)), timings.get('active', [])


def factorial_results(root, suite, job):
    prefix = root / suite
    rows = read_json(root / 'factorial/manifest.json')
    assert len(rows) == 6
    hashes = checksums(prefix / 'sources.sha256')
    archived = {name: sha for name, sha in hashes.items() if not name.endswith(('.sycl', '.memir'))}
    expected_inputs = {f'{suite}/cases/{row["case"]}/{name}' for row in rows
                       for name in ('kernel_pair.h', 'main.cpp')}
    assert expected_inputs <= archived.keys()
    verify(root, archived)
    binaries = checksums(prefix / 'binaries.sha256')
    assert binaries.keys() == {f'{suite}/cases/{row["case"]}/run' for row in rows}
    node, event_path = check_job(root, Path(suite), job, binaries)
    counts = dict(value_checks=0, timed_events=0, launch_files=0)
    timed = []
    expected = set()
    for row in rows:
        case = row['case']
        assert row['variants'] == [dict(initializer=i % 2, packing=i // 2) for i in range(4)]
        m, n, _ = row['shape']
        for grid, local, bounds, data in (
            (3, 64, 'tail', 'finite'), (96, 64, 'full', 'finite'),
            (96, 128, 'full', 'finite'), (3, 64, 'tail', 'ieee'),
        ):
            cfg = f'g{grid}-{local}-{bounds}-{data}'
            file = event_path / f'{case}-{cfg}.jsonl'
            expected.add(file.name)
            rounds, samples = (6, 80) if data == 'finite' else (1, 0)
            elements = grid * m * n + 7
            medians = measured(file, 4, rounds, samples, grid, (local, 1, 1), bounds, data, elements)
            counts['launch_files'] += 1
            counts['value_checks'] += 4 * rounds * elements
            counts['timed_events'] += 4 * rounds * samples
            if medians:
                timed.append(dict(case=case, launch=cfg,
                                  packing_init_off=median(c / a for a, b, c, d in medians),
                                  packing_init_on=median(d / b for a, b, c, d in medians),
                                  init_packing_off=median(b / a for a, b, c, d in medians),
                                  init_packing_on=median(d / c for a, b, c, d in medians),
                                  ratio_of_ratios=median((d / c) / (b / a) for a, b, c, d in medians)))
    assert {p.name for p in event_path.glob('*.jsonl')} == expected
    return dict(node=node, **counts, timing=timed)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    args = parser.parse_args()
    jobs, active = {}, []
    for job, suite in JOBS.items():
        jobs[job], ratios = job_results(args.root, suite, job)
        active.extend(ratios)
    results = dict(jobs=jobs, pooled_active=summary(active), factorial={})
    for suite, count in FACTORIAL_COUNTS.items():
        job_ids = [line.split()[0] for line in (args.root / suite / 'jobs.txt').read_text().splitlines()]
        assert len(job_ids) == len(set(job_ids)) == count, suite
        for job in job_ids:
            results['factorial'][job] = dict(suite=suite, **factorial_results(args.root, suite, job))
    print(json.dumps(results, indent=2))


if __name__ == '__main__':
    main()
