"""Validate raw measurements and classify historical results by final code identity."""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import re
from statistics import median

SUITES = {
    'pilot': (14, ['23787680', '23788902']),
    'extended': (24, ['23788905']),
    'layouts': (48, ['23789303']),
    'interactions': (20, ['23789358', '23789362']),
    'mixed': (12, ['23790451', '23790509']),
    'heldout': (32, ['23791322', '23791325']),
    'cross': (12, ['23791478', '23791482']),
    'confirm': (18, ['23791561', '23791562']),
    'fresh': (19, ['23791596', '23791582']),
}
FOUR = {'interactions', 'mixed', 'cross', 'confirm', 'residual'}


def read(path):
    return json.loads(path.read_text())


def hashes(path, root=None):
    pairs = [line.split('  ', 1) for line in path.read_text().splitlines()]
    table = {name: digest for digest, name in pairs}
    assert len(table) == len(pairs) > 0
    if root:
        for name, digest in table.items():
            assert hashlib.sha256((root / name).read_bytes()).hexdigest() == digest, name
    return table


def check_sources(root, final, suite, size, *, expect_fallback=False):
    prefix = root / suite
    rows = read(prefix / 'manifest.json')
    current = {r['case']: r for r in read(final / suite / 'manifest.json')}
    assert len(rows) == len(current) == size
    assert {r['case'] for r in rows} == current.keys()
    sources = hashes(prefix / 'sources.sha256', root)
    assert f'{suite}/manifest.json' in sources
    names = ('v0', 'v1', 'v2', 'v3') if suite in FOUR else ('base', 'small')
    binaries = hashes(prefix / 'binaries.sha256')
    assert set(binaries) == {f'{suite}/{case}/run' for case in current}
    replay = hashes(final / 'replay.sha256') if root != final else None
    if replay and f'{suite}/manifest.json' in replay:
        manifest = (final / suite / 'manifest.json').read_bytes()
        assert replay[f'{suite}/manifest.json'] == hashlib.sha256(manifest).hexdigest()
    retained = set()
    superseded = set()
    counts = Counter()
    for row in rows:
        case = row['case']
        updated = current[case]
        for k in row.keys() - {'variants'}:
            assert row[k] == updated[k], (case, k)
        before, after = row['variants'], updated['variants']
        step = len(names) // 2
        prefix = f'{suite}/{case}/'
        assert prefix + 'main.cpp' in sources and prefix + 'kernel_pair.h' in sources
        for i, (name, variant, now) in enumerate(zip(names, before, after, strict=True)):
            path = prefix + name
            ir = (root / (path + '.memir')).read_text()
            assert ir.count('sycl.small_tile_staging') == variant['small']
            assert ir.count('sycl.distribution_depth') == variant['distributed']
            assert all(ir.count(key) == val for key, val in variant['markers'].items())
            assert variant['sha256'] == sources[path + '.sycl']
            assert variant['lds'] == before[i % step]['lds']
            assert variant['markers'] == before[i % step]['markers']
            assert variant['distributed'] == before[i % step]['distributed'] + variant['small']
            approved = bool(now['small'])
            if approved:
                assert i >= step and variant['small'] and variant['sha256'] != before[i % step]['sha256']
                retained.add(case)
            target = name if approved else names[i % step]
            if replay:
                counts['retained' if approved else 'baseline' if i < step else 'fallback'] += 1
            for suffix in ('.memir', '.sycl'):
                assert (replay or sources)[path + suffix] == sources[prefix + target + suffix], path
            assert now['sha256'] == sources[prefix + target + '.sycl']
            assert now['distributed'] == before[i % step]['distributed'] + int(approved)
            assert now['lds'] == before[i % step]['lds']
            assert now['markers'] == after[i % step]['markers']
            if final.name == 'checked' and approved:
                assert now['markers']['sycl.accumulator_init_forwarded'] == 1
                assert now['small'] == 1
        unchanged = [v['sha256'] for v in before] == [v['sha256'] for v in after]
        if case in retained and not unchanged:
            assert suite in FOUR and row['axis'] == 'init'
            assert [v['small'] for v in after] == [0, 0, 0, 1]
            retained.remove(case)
            superseded.add(case)
        if replay and unchanged:
            assert replay[prefix + 'kernel_pair.h'] == sources[prefix + 'kernel_pair.h']
            if suite in FOUR:
                assert replay[prefix + 'main.cpp'] == sources[prefix + 'main.cpp']
        if suite in FOUR:
            marker = row['marker']
            for i, variant in enumerate(before):
                a, b = variant['lds']
                assert (bool(variant['markers'][marker]) if marker else a > b) == bool(i % 2)
                conditional = suite == 'confirm' and row['axis'] == 'init'
                if expect_fallback:
                    assert not variant['small']
                else:
                    assert bool(variant['small']) == (i >= (3 if conditional else step)), case
            if conditional:
                assert before[0] == before[2] and before[1]['sha256'] != before[3]['sha256']
    return rows, retained, superseded, binaries, counts


def configurations(suite, case):
    yield 3, (64, 1, 1), 'tail', 'finite'
    for x in ((48, 64, 128, 256) if suite in ('extended', 'heldout', 'fresh') else (64, 128)):
        yield 96, (x, 1, 1), 'full', 'finite'
    yield 3, (4, 4, 4), 'tail', 'ieee'
    if suite == 'pilot' or (suite not in FOUR and case.endswith(('batched', 'reuse'))):
        yield 3, (3, 5, 1), 'unit', 'ieee'
        yield 3, (64, 1, 1), 'empty', 'ieee'
        yield 3, (1, 1, 1), 'full', 'ieee'


def stats(series):
    if not series:
        return {}
    ratios = list(map(median, series))
    return dict(launches=len(series), faster=sum(r < 1 for r in ratios),
                every_round_faster=sum(max(row) < 1 for row in series),
                ratios=[min(ratios), median(ratios), max(ratios)])


def job_results(root, suite, job, flip, rows, retained, superseded, binaries, pooled):
    completed = (root / f'{job}.accounting.txt').read_text().strip().split('|')
    assert len(completed) == 5 and completed[:3] == [job, 'COMPLETED', '0:0']
    log = (root / f'{job}.log').read_text()
    assert f'suite={suite} flip={flip}' in log
    assert re.search(r'^gfx906:', log, re.M) and re.search(r'^HIP_DEVICE=.* COUNT=1$', log, re.M)
    assert 'Mismatch at' not in log and set(re.findall(r'^([^\n]+/run): OK$', log, re.M)) == binaries.keys()
    files = hashes(root / f'{job}-events.sha256', root)
    count = Counter()
    configs = {}
    groups = defaultdict(list)
    variants = 4 if suite in FOUR else 2
    for row in rows:
        case = row['case']
        for grid, local, bounds, data in configurations(suite, case):
            key = f'{case}-g{grid}-' + 'x'.join(map(str, local)) + f'-{bounds}-{data}'
            path = f'{job}-events/{key}.jsonl'
            assert path in files, path
            events = [json.loads(line) for line in (root / path).read_text().splitlines()]
            rounds, samples = (6, 80) if variants == 4 else (5, 63)
            if data == 'ieee':
                rounds, samples = 1, 0
            assert len(events) == variants * rounds, key
            elements = (grid - 1) * row['group_stride'] + row['group_span'] + 7
            for i, event in enumerate(events):
                assert (event['round'], event['enabled']) == divmod(i, variants), key
                assert event['grid'] == grid and tuple(event['local']) == local
                assert event['bounds'] == bounds and event['data'] == data
                assert event['elements_checked'] == elements
                times = event['samples_ns']
                assert len(times) == samples and all(type(t) is int and t > 0 for t in times)
            count.update(files=1, events=samples * len(events), comparisons=elements * len(events))
            if not samples:
                continue
            med = [median(e['samples_ns']) for e in events]
            rounds = list(zip(*[iter(med)] * variants))
            kind = 'active' if case in retained else 'withdrawn' if row['variants'][-1]['small'] else 'control'
            if case in superseded:
                kind = 'superseded'
            if suite == 'confirm' and row['axis'] == 'init':
                kind = 'conditional'
            if variants == 2:
                ratios = [b / a for a, b in rounds]
                groups[kind].append(ratios)
                pooled[kind].append(ratios)
            else:
                result = dict(kind=kind, axis=row['axis'])
                for tag, num, den in (('existing_without', 1, 0), ('existing_with', 3, 2),
                                      ('small_without', 2, 0), ('small_with', 3, 1)):
                    ratios = [r[num] / r[den] for r in rounds]
                    result[tag] = median(ratios)
                    pooled[f"{kind}/{row['axis']}/{tag}"].append(ratios)
                configs[key] = result
    expected = {f'{job}-events/{path.name}' for path in (root / f'{job}-events').glob('*.jsonl')}
    assert {p for p in files if p.endswith('.jsonl')} == expected and len(expected) == count['files']
    return dict(suite=suite, node=completed[4], flip=flip, counts=dict(count),
                timing={k: stats(v) for k, v in groups.items()}, interactions=configs)


def check_control(root):
    case = '4x64x16-NN-f16-control-accumulator_init_forwarding'
    failed, retry, stress = '23791578', '23791596', '23791600'
    rows = read(root / 'fresh/manifest.json')
    row, = (row for row in rows if row['case'] == case)
    assert row['variants'][0] == row['variants'][1] and not row['variants'][1]['small']
    for job, outcome in ((failed, ['FAILED', '6:0']), (retry, ['COMPLETED', '0:0']),
                         (stress, ['COMPLETED', '0:0'])):
        record = (root / f'{job}.accounting.txt').read_text().strip().split('|')
        assert record[:3] == [job, *outcome] and record[-1] == 'f04r1n12'
        log = (root / f'{job}.log').read_text()
        assert 'gfx906:' in log and f'fresh/{case}/run: OK' in log
        if job == failed:
            assert 'smallbin double linked list corrupted' in log and 'dag_builder' in log
        else:
            assert 'Mismatch at' not in log
    partial = hashes(root / f'{failed}-events.sha256', root)
    path = f'{failed}-events/{case}-g96-256x1x1-full-finite.jsonl'
    assert path in partial and len((root / path).read_text().splitlines()) == 2
    files = hashes(root / f'{stress}-events.sha256', root)
    assert len(files) == 12
    for trial in range(12):
        key = f'{stress}-events/repeat-{trial}.jsonl'
        assert key in files
        rows = [json.loads(s) for s in (root / key).read_text().splitlines()]
        assert len(rows) == 10
        for i, event in enumerate(rows):
            assert (event['round'], event['enabled']) == divmod(i, 2)
            assert event['grid'] == 96 and event['local'] == [256, 1, 1]
            assert event['bounds'] == 'full' and event['data'] == 'finite'
            assert event['elements_checked'] == 96 * 4 * 64 + 7
            assert len(event['samples_ns']) == 63 and min(event['samples_ns']) > 0
    return dict(excluded=failed, retry=retry, repeats=len(files), stress=stress)


def check_isa(root):
    folder = root / '23787680-offline'
    summary = read(folder / 'summary.json')
    assert len(summary) == 6
    for name, info in summary.items():
        asm = (folder / (name + '.s')).read_text()
        for opcode in ('global_load', 'v_mfma', 'ds_write', 's_cbranch', 's_barrier'):
            assert len(re.findall(r'^\s+' + opcode, asm, re.M)) == info[opcode]
        assert info['private_segment_fixed_size'] == info['v_mfma'] == 0
        assert re.search(r'\.amdhsa_private_segment_fixed_size\s+0\b', asm)
        if name.endswith('-small'):
            assert info['global_load'] < summary[name[:-5] + 'base']['global_load']
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    args = parser.parse_args()
    if not __debug__:
        raise RuntimeError('Run without -O to enable audit checks')
    root = args.root
    hashes(root / 'content.sha256', root)
    final = root / 'checked'
    for directory, n in ((root, 34), (root / 'final', 42), (final, 47)):
        tests = read(directory / 'contracts/results.json')
        assert len(tests) == n and all(t['status'] == 'PASS' for t in tests)
        previous = [r for f in (directory / 'regressions').glob('*.json') for r in read(f)]
        assert len(previous) == 1579 and all(row['status'] == 'PASS' for row in previous)
    jobs = {}
    pooled = defaultdict(list)
    totals, replay = Counter(), Counter()
    for suite, (size, ids) in SUITES.items():
        directory = final if suite in ('confirm', 'fresh') else root / 'final' if suite in ('heldout', 'cross') else root
        if directory == root:
            check_sources(root, root / 'final', suite, size)
        rows, active, superseded, binaries, counts = check_sources(directory, final, suite, size)
        replay.update(counts)
        for flip, job in enumerate(ids):
            jobs[job] = job_results(directory, suite, job, flip, rows, active, superseded, binaries, pooled)
            totals.update(jobs[job]['counts'])
        assert len({jobs[job]['node'] for job in ids}) == len(ids)
    repeated = {key for job in jobs.values() if job['suite'] == 'confirm' for key in job['interactions']}
    for job in jobs.values():
        for key, config in job['interactions'].items():
            if config['kind'] == 'superseded':
                assert key in repeated
    for key, measurements in pooled.items():
        if key.startswith('active') or key in ('conditional/init/existing_with', 'conditional/init/small_with'):
            assert all(max(values) < 1 for values in measurements), key
    print(json.dumps(dict(replay=replay, totals=totals, control=check_control(final), isa=check_isa(root),
                          pooled={k: stats(v) for k, v in sorted(pooled.items())},
                          jobs=jobs), indent=2))


if __name__ == '__main__':
    main()
