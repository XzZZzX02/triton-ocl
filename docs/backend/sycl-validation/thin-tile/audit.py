"""Replay the gfx906 thin-tile experiment with the Python standard library."""
from collections import Counter, defaultdict
from hashlib import sha256
import json
import math
from pathlib import Path
import re
from statistics import median
import sys


# Directory, suite, jobs in starting order and program count before filtering.
RUNS = {
    'ungated': ('', 'pilot', (23793056, 23793058), 12),
    'pilot': ('guard', 'pilot', (23793174, 23793176), 12),
    'held': ('guard', 'held', (23793209, 23793213), 20),
    'layouts': ('guard', 'layouts', (23793240,), 44),
    'cross': ('guard', 'cross', (23793185, 23793190), 12),
    'repeat': ('guard', 'cross', (23793216, 23793219), 12),
    'fallback': ('guard', 'cross', (23793296, 23793302), 12),
    'reuse': ('final', 'reuse', (23793266, 23793268), 2),
    'factors': ('final', 'factors', (23793273, 23793278), 6),
    'tall': ('final', 'tall', (23868986,), 44),
}
AXES = {'small': 'sycl.small_tile_staging', 'init': 'sycl.accumulator_init_forwarded',
        'unroll': 'sycl.ordered_reduction_unroll', 'large': 'sycl.cooperative_load_staging',
        'store': 'sycl.terminal_store_distribution'}


def read(path):
    return json.loads(path.read_text())


def hashes(path, directory=None):
    rows = [line.split('  ', 1) for line in path.read_text().splitlines()]
    result = {name: digest for digest, name in rows}
    assert len(result) == len(rows) > 0
    for name, digest in result.items():
        assert re.fullmatch('[a-f0-9]{64}', digest)
        if directory is not None:
            assert sha256((directory / name).read_bytes()).hexdigest() == digest, name
    return result


def sources(root, folder, suite, count, changes):
    directory = root / folder
    manifest = suite + '/manifest.json'
    rows = read(directory / manifest)
    assert len(rows) == len({r['case'] for r in rows}) == count
    measured = hashes(directory / suite / 'sources.sha256', directory)
    assert (directory / suite / 'targets.txt').read_text().strip() == 'generic'
    files = {manifest}
    for row in rows:
        prefix = suite + '/' + row['case'] + '/'
        files.update((prefix + 'main.cpp', prefix + 'kernel_pair.h'))
        arms, axis = row['variants'], row['axis']
        m, n, k = row['shape']
        batch, dots = row['physical'][-2:] if row['physical'] else (1, 1)
        cells = m * n * batch
        eligible = (row['dtype'] == 'f16' and k >= 32 and not (m % 2 or n % 2 or cells % 256)
                    and (m < 8 or n < 16) and row['options']['distribute_work']
                    and row['options']['register_accumulator'] and (folder != 'final' or dots == 1))
        assert len(arms) == (4 if axis else 2)
        for i, arm in enumerate(arms):
            name = prefix + f'v{i}'
            files.update((name + '.memir', name + '.sycl'))
            ir = (directory / (name + '.memir')).read_text()
            sycl = (directory / (name + '.sycl')).read_text()
            assert arm['sha256'] == measured[name + '.sycl'] and 'mfma' not in sycl.lower()
            assert arm['barriers'] == ir.count('gpu.barrier')
            assert arm['distribution'] == ir.count('sycl.distribution_depth')
            assert 'SYCL local storage: %d -> %d bytes' % tuple(arm['lds']) in sycl
            active = eligible and i >= len(arms) // 2
            assert arm['active'] == dots * active
            assert ir.count('sycl.thin_tile_launch_guard') == (dots if active and folder else 0)
            assert sycl.count('if constexpr (triton_sycl_thin_tile)') == (dots if active and folder else 0)
            dispatch = f'if (group_size % 64ULL == 0 && {cells//4}ULL % group_size == 0)'
            assert sycl.count(dispatch) == (2 if active and folder else 0)
            assert all(ir.count(mark) == num for mark, num in arm['markers'].items())
            if axis == 'reuse':
                before, after = arm['lds']
                assert (after < before) == bool(i % 2)
            elif axis:
                assert bool(arm['markers'][AXES[axis]]) == bool(i % 2)
            if i >= len(arms) // 2:
                ref = arms[i - len(arms) // 2]
                assert ref['lds'] == arm['lds'] and ref['barriers'] == arm['barriers']
                assert (ref['sha256'] != arm['sha256']) == active
                if not active:
                    assert ref == arm
                    assert ir == (directory / (prefix + f'v{i - len(arms) // 2}.memir')).read_text()
                else:
                    for key, old in ref['markers'].items():
                        if key in ('sycl.register_tile = 4', 'sycl.register_tile_rows'):
                            assert arm['markers'][key] == old + dots
                        elif key in ('sycl.ordered_reduction_unroll', 'sycl.accumulator_init_forwarded',
                                     'sycl.register_accumulator'):
                            assert arm['markers'][key] == old * (2 if folder else 1)
                        elif key not in ('arith.mulf', 'arith.addf', 'arith.extf', 'scf.if'):
                            assert arm['markers'][key] == old
    assert files == measured.keys()
    if folder == 'guard':
        # Only the two discarded reuse variants can differ; both are retimed.
        replay = hashes(root / 'final' / suite / 'sources.sha256')
        current = root / 'final' / manifest
        assert sha256(current.read_bytes()).hexdigest() == replay[manifest]
        assert measured.keys() == replay.keys()
        diff = {k for k in replay if measured[k] != replay[k]}
        expected = set()
        for a, b in zip(rows, read(current), strict=True):
            if a['axis'] != 'reuse':
                assert a == b
                changes['unchanged'] += 1
                continue
            assert next(r for r in read(root / 'final/reuse/manifest.json') if r['case'] == a['case']) == b
            changes['retimed'] += 1
            expected.add(manifest)
            for p in ('kernel_pair.h', 'v2.memir', 'v2.sycl', 'v3.memir', 'v3.sycl'):
                name = a['case'] + '/' + p
                assert replay[suite + '/' + name] == sha256((root / 'final/reuse' / name).read_bytes()).hexdigest()
                expected.add(suite + '/' + name)
        assert diff == expected
    return rows


def configs(suite, subset, axis):
    if subset == 'fallback':
        if axis != 'reuse':
            yield 96, (128, 1, 1), 'full', 'finite', 12, 128
        return
    if subset == 'repeat':
        if axis in ('reuse', 'unroll', 'init'):
            yield 3, (64, 1, 1), 'tail', 'finite', 12, 128
            yield 96, (64, 1, 1), 'full', 'finite', 12, 128
        return
    yield 3, (64, 1, 1), 'tail', 'finite', 6, 80
    yield 96, (64, 1, 1), 'full', 'finite', 6, 80
    yield 96, (128, 1, 1), 'full', 'finite', 6, 80
    yield 3, (4, 4, 4), 'tail', 'ieee', 1, 0
    if suite in ('pilot', 'held'):
        for threads in (48, 256):
            yield 96, (threads, 1, 1), 'full', 'finite', 6, 80
        yield 3, (3, 5, 1), 'unit', 'ieee', 1, 0
        yield 3, (64, 1, 1), 'empty', 'ieee', 1, 0
        yield 3, (1, 1, 1), 'full', 'ieee', 1, 0


def stats(series):
    values = list(map(median, series))
    return dict(pairs=len(values), faster=sum(x < 1 for x in values), tied=sum(x == 1 for x in values),
                rounds=sum(map(len, series)), nonwinning_rounds=sum(x >= 1 for r in series for x in r),
                median_reduction_pct=round(100 * (1 - median(values)), 5),
                min_reduction_pct=round(100 * (1 - max(values)), 5),
                max_reduction_pct=round(100 * (1 - min(values)), 5))


def measure(root, key, job, flip, rows, groups, interactions, totals, outliers):
    folder, suite, _, _ = RUNS[key]
    directory = root / folder
    subset = key if key in ('repeat', 'fallback') else 'all'
    record = (directory / f'{job}.accounting.txt').read_text().strip().split('|')
    assert len(record) == 5 and record[:3] == [str(job), 'COMPLETED', '0:0']
    log = (directory / f'{job}.log').read_text().splitlines()
    assert record[-1] in log and 'gfx906:sramecc-:xnack-' in log
    assert f'suite={suite} flip={flip}' in log and f'subset={subset}' in log
    assert any(re.match(r'^HIP_DEVICE=.* COUNT=1$', line) for line in log)
    assert not any('Mismatch at' in s or 'Missing device event' in s for s in log)
    binaries = hashes(directory / suite / 'binaries.sha256')
    assert {s[:-4] for s in log if s.endswith('/run: OK')} == set(binaries)
    assert set(binaries) == {suite + '/' + r['case'] + '/run' for r in rows}
    files = hashes(directory / f'{job}-events.sha256', directory)
    assert set(files) == {str(p.relative_to(directory)) for p in (directory / f'{job}-events').iterdir()}
    expected = set()
    for row in rows:
        axis = row['axis']
        width = 4 if axis else 2
        rejected = not folder or (suite == 'cross' and axis == 'reuse')
        counts = totals['diagnostic' if rejected else 'accepted']
        for grid, local, bounds, data, rounds, samples in configs(suite, subset, axis):
            xyz = 'x'.join(map(str, local))
            label = f"{row['case']}-g{grid}-{xyz}-{bounds}-{data}"
            assert label in log
            name = f'{job}-events/{label}.jsonl'
            expected.add(name)
            events = [json.loads(s) for s in (directory / name).read_text().splitlines()]
            assert len(events) == width * rounds
            times = []
            for i, event in enumerate(events):
                assert (event['round'], event['enabled']) == divmod(i, width)
                assert event['grid'] == grid and tuple(event['local']) == local
                assert (event['bounds'], event['data']) == (bounds, data)
                assert event['elements_checked'] == (grid - 1) * row['group_stride'] + row['group_span'] + 7
                values = event['samples_ns']
                assert len(values) == samples and all(type(x) is int and x > 0 for x in values)
                counts['elements'] += event['elements_checked']
                counts['events'] += samples
                if samples:
                    times.append(median(values))
            counts['launch_configs'] += 1
            if not samples:
                continue
            points = math.prod(row['shape'][:2]) * (row['physical'][2] if row['physical'] else 1) // 4
            local_size = math.prod(local)
            if not row['variants'][-1]['active']:
                kind = 'static'
            elif folder and (local_size % 64 or points % local_size):
                kind = 'launch'
            else:
                kind = 'active'

            def ratio(i, j):
                return [b/a for a, b in zip(times[i::width], times[j::width], strict=True)]

            for i in range(width // 2):
                result = ratio(i, i + width // 2)
                if rejected:
                    if kind == 'active':
                        groups[f'trial/{key}/{local_size}'].append(result)
                    continue
                groups[kind].append(result)
                groups[key + '/' + kind].append(result)
                if kind == 'active' and row['case'].endswith('-alone'):
                    groups['alone'].append(result)
                if kind != 'active' and (abs(median(result) - 1) > .01 or
                                         label == '4x64x32-NN-f16-store-g96-128x1x1-full-finite'):
                    outliers[label].append([job, i, median(result)])
            if axis and kind == 'active':
                before, after = ratio(0, 1), ratio(2, 3)
                tag = axis if axis != 'unroll' else f"unroll{row['options']['reduction_unroll']}"
                group = 'trial' if rejected else 'other'
                groups[f'{group}/{tag}/before'].append(before)
                groups[f'{group}/{tag}/after'].append(after)
                interactions[f'{group}/{tag}'].append([job, label, median(before), median(after)])
    assert expected == {name for name in files if name.endswith('.jsonl')}
    return dict(node=record[-1], suite=key, configurations=len(expected))


def collect(root):
    changes = Counter()
    groups, interactions, outliers = (defaultdict(list) for _ in range(3))
    jobs, suites = {}, {}
    totals = {'accepted': Counter(), 'diagnostic': Counter()}
    for key, (folder, suite, ids, count) in RUNS.items():
        if (folder, suite) not in suites:
            suites[folder, suite] = sources(root, folder, suite, count, changes)
        for flip, job in enumerate(ids):
            jobs[job] = measure(root, key, job, flip, suites[folder, suite], groups, interactions, totals, outliers)
        assert len({jobs[j]['node'] for j in ids}) == len(ids)
    assert changes == {'unchanged': 86, 'retimed': 2}
    layouts = (root / 'history/layouts.txt').read_text().splitlines()
    assert len(set(layouts)) == len(layouts) == 44
    coverage = {}
    for folder, suite in [('guard', 'layouts'), ('final', 'tall')]:
        rows = suites[folder, suite]
        assert [r['case'].split('-', 3)[-1] for r in rows] == layouts
        half = [r for r in rows if r['dtype'] == 'f16']
        assert len(half) == 22
        baseline = {r['variants'][0]['sha256'] for r in rows}
        tiled = {r['variants'][1]['sha256'] for r in half}
        assert len(baseline) == 36 and len(tiled) == 18
        coverage[suite] = dict(labels=len(rows), distinct_baselines=len(baseline), distinct_tiled=len(tiled))
    return dict(timing={k: stats(s) for k, s in groups.items()}, jobs=jobs, totals=totals,
                replay=changes, layouts=coverage, marginal_ratios=interactions, fallback_outliers=outliers)


def isa(root):
    vgprs = {}
    checks = Counter()
    for job in (23793174, 23793296):
        out = root / 'guard' / f'{job}-offline'
        metrics = read(out / 'summary.json')
        files = sorted((root / 'guard' / f'{job}-events').glob('*.ll'))
        assert len(files) == (8 if job == 23793174 else 2)
        names = [('base', 'baseline'), ('thin', 'microtile')]
        if job == 23793296:
            names += [('v2', 'v2'), ('v3', 'v3')]
        assert len(metrics) == len(files) * len(names)
        for raw in files:
            serial = raw.stem.endswith('-serial') or job == 23793296
            bodies = []
            resources = []
            for i, (suffix, tag) in enumerate(names):
                stem = f'{raw.stem}-{suffix}'
                llvm = (out / (stem + '.ll')).read_text()
                assert llvm.count('define amdgpu_kernel') == 1 and llvm in raw.read_text()
                fallback = int(serial and i >= len(names) // 2)
                assert f'{tag}_profile_kernelENK3$_{fallback}' in llvm
                asm = (out / (stem + '.s')).read_text()
                assert 'amdgcn-amd-amdhsa--gfx906' in asm and 'v_mfma' not in asm
                for field, value in metrics[stem].items():
                    if field.startswith(('next_free_', 'private_segment')):
                        assert int(re.search(r'\.amdhsa_' + field + r'\s+(\d+)', asm)[1]) == value
                    else:
                        assert len(re.findall(r'^\s+' + field, asm, re.M)) == value
                assert not metrics[stem]['private_segment_fixed_size']
                body = asm.split('; %bb.0:')[1].split('.amdhsa_kernel')[0]
                assert 's_endpgm' in body
                bodies.append(re.sub(r';[^\n]*', '', body))
                resources.append(metrics[stem])

            offset = len(names) // 2
            for i in range(offset):
                j = i + offset
                if serial:
                    assert bodies[i] == bodies[j] and resources[i] == resources[j]
                    checks['identical_fallback'] += 1
                else:
                    assert bodies[i] != bodies[j]
                    assert [item['v_cvt'] for item in resources] == [8, 16]
                    checks['tiled'] += 1
                    vgprs[raw.stem] = [item['next_free_vgpr'] for item in resources]
    assert checks == {'identical_fallback': 8, 'tiled': 4}
    return dict(pairs=checks, vgprs=vgprs)


def contracts(root):
    final = root / 'final'
    checks = Counter()
    paths = sorted((final / 'regressions').glob('*.json'))
    assert len(paths) == 8
    for path in paths:
        rows = read(path)
        assert rows and all(r['status'] == 'PASS' for r in rows)
        checks[path.stem] = len(rows)
    assert sum(checks.values()) == 2935
    for name, count in [('small-tile-staging', 51), ('small-tile-store', 83), ('short-copy', 201),
                        ('stride-copy', 186), ('microtile', 49), ('proofs', 176)]:
        path = 'contracts.json' if name == 'microtile' else 'results.json'
        rows = read(final / name / path)
        assert len(rows) == count
        if name == 'stride-copy':
            assert 'PASS 186 checks, stale IR and cache separation' in (final / 'stride-copy.log').read_text()
        else:
            assert all(r['status'] == 'PASS' for r in rows)
        if name == 'proofs':
            assert 'PASS 176 contracts and cache isolation' in (final / 'proofs.log').read_text()
            assert len({str(r['case']) for r in rows}) == count
            assert sum(r['active'] for r in rows) == 36
        checks[name] = count
    assert sum(checks.values()) == 3681
    return checks


def provenance(root):
    index = root / 'content.sha256'
    files = hashes(index, root)
    assert files.keys() == {str(p.relative_to(root)) for p in root.rglob('*') if p.is_file() and p != index}
    src = hashes(root / 'v4.sha256')
    assert len(src) == 8 and src.keys() == hashes(root / 'base.sha256').keys()
    assert len(hashes(root / 'v2.sha256')) == 4 and len(hashes(root / 'v3.sha256')) == 7
    binaries = hashes(root / 'build-v4.sha256')
    assert len(binaries) == 2
    versions = {p.read_text() for p in root.rglob('compiler-version.txt')}
    assert len(versions) == 1 and 'AdaptiveCpp version: 25.10.0' in versions.pop()
    return dict(content_sha256=sha256(index.read_bytes()).hexdigest(), files=len(files), compiler=src,
                binaries=binaries, harness=hashes(root / 'history/harness.sha256'))


def main(root):
    build = provenance(root)
    report = collect(root)
    stats = report['timing']
    assert report['totals']['accepted'] == dict(launch_configs=1108, events=989184, elements=313277536)
    assert report['totals']['diagnostic'] == dict(launch_configs=240, events=187392, elements=62653360)
    for name, count in [('active', 410), ('alone', 10), ('pilot/active', 36), ('held/active', 92),
                        ('layouts/active', 44), ('tall/active', 66), ('cross/active', 80),
                        ('repeat/active', 32), ('factors/active', 60)]:
        assert stats[name]['pairs'] == stats[name]['faster'] == count
        assert stats[name]['nonwinning_rounds'] == 0
    assert stats['active']['rounds'] == 2652
    for name, count in [('launch', 246), ('static', 216)]:
        assert stats[name]['pairs'] == count and stats[name]['median_reduction_pct'] == 0
    for axis, count in [('init', 16), ('large', 8), ('small', 8), ('store', 8),
                        ('unroll2', 10), ('unroll4', 26), ('unroll8', 10)]:
        after = stats[f'other/{axis}/after']
        assert after['pairs'] == stats[f'other/{axis}/before']['pairs'] == count
        assert after['nonwinning_rounds'] == 0
    report.update(build=build, instructions=isa(root), contract_counts=contracts(root))
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('Run without -O so the audit assertions are active')
    main(Path(sys.argv[1]))
