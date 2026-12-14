"""Read-only audit of the guarded gfx906 short-copy experiment (standard library)."""
from collections import Counter, defaultdict
from hashlib import sha256
import json
import math
from pathlib import Path
import re
from statistics import median
import sys


JOBS = {'pilot': (23792698, 23792703), 'extended': (23792713, 23792715),
        'additional': (23792718, 23792720), 'boundary': (23792697, 23792702),
        'sparse': (23792716, 23792733, 23792738), 'large': (23792826, 23792827)}


def read(path):
    return json.loads(path.read_text())


def hashes(root, path, verify=True):
    entries = {}
    for line in path.read_text().splitlines():
        digest, name = line.split('  ', 1)
        assert name not in entries and re.fullmatch('[a-f0-9]{64}', digest)
        if verify:
            assert sha256((root / name).read_bytes()).hexdigest() == digest, name
        entries[name] = digest
    return entries


def contracts(root):
    counts = {}
    for folder, n in [('contract2', 201), ('small-tile-staging', 51), ('small-tile-store', 83)]:
        rows = read(root / folder / 'results.json')
        assert len(rows) == n and all(x['status'] == 'PASS' for x in rows)
        counts[folder] = n
    for path in (root / 'regressions').glob('*.json'):
        rows = read(path)
        assert rows and all(x['status'] == 'PASS' for x in rows)
        counts[path.stem] = len(rows)
    assert len(counts) == 11 and sum(counts.values()) == 201 + 51 + 83 + 2935
    return counts


def matrix(root):
    dots = read(root / 'dots.json')
    prior = read(root / 'prior.json')
    assert len(dots) == 132 and len(prior) == 44
    assert {(r['case'], tuple(r['shape'])) for r in dots} == {
        (name, shape) for name in prior for shape in [(8, 16, 64), (8, 32, 16), (16, 32, 32)]}
    markers = Counter()
    for row in dots:
        a, b = row['pair']
        assert a == b
        if row['shape'] == [8, 16, 64]:
            assert a['sycl'] == prior[row['case']]
        markers.update(k for k, v in a['markers'].items() if v)
    assert len(markers) == 8 and markers['two_column_launch_guard'] == 22
    return dict(unchanged=len(dots), previous_commit=len(prior), markers=markers)


def serial_source(code):
    """Select just the false arms; compare all device code, including half stores."""
    result = []
    arm = None
    for line in code.split('extern "C"')[0].splitlines():
        if line == 'template <bool triton_sycl_short_copy>':
            continue
        if line == '  if constexpr (triton_sycl_short_copy) {':
            assert arm is None
            arm = True
        elif arm is True and line == '  } else {':
            arm = False
        elif arm is False and line == '  }':
            arm = None
        elif arm is not True:
            result.append(line if arm is None else line[2:])
    assert arm is None
    return result


def sources(root, suite, size):
    base = root / suite
    rows = read(base / 'manifest.json')
    assert len(rows) == len({row['case'] for row in rows}) == size
    assert (base / 'targets.txt').read_text().strip() == 'generic'
    binaries = hashes(root, base / 'binaries.sha256', False)
    assert set(binaries) == {suite + '/' + row['case'] + '/run' for row in rows}
    contents = {suite + '/manifest.json'}
    for row in rows:
        name = row['case']
        f = base / name
        for filename in ('v0.sycl', 'v1.sycl', 'v0.memir', 'v1.memir', 'main.cpp', 'kernel_pair.h'):
            contents.add(f'{suite}/{name}/{filename}')
        enabled = (64 <= math.prod(row['shape']) < 256 and row['mode'] not in ('dynamic', 'collision')
                   and row['options']['distribute_work'])
        assert row['active'] is enabled
        before, after = [(f / f'v{i}.sycl').read_text() for i in range(2)]
        ir0, ir1 = [(f / f'v{i}.memir').read_text() for i in range(2)]
        assert row['hashes'] == [sha256(x.encode()).hexdigest() for x in (before, after)]
        assert (before != after) == (ir0 != ir1) == enabled
        assert 'sycl.short_copy' not in ir0 and 'triton_sycl_short_copy' not in before
        for marker in ('input', 'output', 'min_group = 32 : i64'):
            assert ir1.count('sycl.short_copy_' + marker) == enabled
        if enabled:
            assert ir1.count('sycl.scalar_half_bits') == 2 * row['half']
            assert after.count('blockX * blockY * blockZ >= 32ULL') == 2
            assert after.count('if constexpr (triton_sycl_short_copy)') == 2
            assert after.count('fence_space::global_and_local') == 1
            assert serial_source(before) == serial_source(after), name
    assert set(hashes(root, base / 'sources.sha256')) == contents
    return rows


def configurations(row, subset):
    if subset == 'large':
        for x in (128, 256):
            yield 96, (x, 1, 1), 'full', 15, 191
    elif subset == 'sparse':
        for x in (32, 33, 48, 64):
            for mode in ('empty', 'unit'):
                yield 96, (x, 1, 1), mode, 15, 191
    elif subset == 'boundary':
        for local in [(1, 1, 1), (3, 1, 1), (3, 5, 1), (31, 1, 1), (2, 4, 4), (33, 1, 1)]:
            yield 96, local, 'full', 7, 95
        for x in (32, 64):
            for mode in ('empty', 'unit'):
                yield 96, (x, 1, 1), mode, 7, 95
        for local in [(31, 1, 1), (2, 4, 4)]:
            yield 3, local, 'alias', 1, 0
    else:
        yield 3, (64, 1, 1), 'tail', 7, 95
        for x in (48, 64, 128, 256):
            yield 96, (x, 1, 1), 'full', 7, 95
        yield 3, (1, 1, 1), 'full', 1, 0
        yield 3, (3, 5, 1), 'unit', 1, 0
        yield 3, (4, 4, 4), 'empty', 1, 0
        for local in [(4, 4, 4), (48, 1, 1)]:
            yield 3, local, 'alias', 1, 0
        if row['case'] == '1x1x64-f16-dense-dense-plain-full':
            assert row['pitch'] == 64 and row['x'] == row['y'] == [64, 64, 1, 0]
            yield 1024, (64, 1, 1), 'full', 1, 0


def events(path, flip, pitch, config, totals):
    grid, local, mode, rounds, count = config
    data = [json.loads(line) for line in path.read_text().splitlines()]
    assert len(data) == rounds * 2, path
    times = []
    for i, r in enumerate(data):
        assert (r['enabled'], r['first'], r['round']) == (i % 2, (flip + i // 2) % 2, i // 2)
        assert (r['grid'], tuple(r['local']), r['bounds']) == (grid, local, mode)
        assert r['elements_checked'] == grid * pitch + 7
        totals['checked_elements'] += r['elements_checked']
        samples = r['samples_ns']
        assert len(samples) == count and all(type(x) is int and x > 0 for x in samples)
        totals['timed_events'] += count
        if count:
            times.append(median(samples))
    totals['configurations'] += 1
    totals['aliases'] += mode == 'alias'
    return [y / x for x, y in zip(times[::2], times[1::2])]


def summary(ratios):
    m = [median(r) for r in ratios]
    return dict(pairs=len(m), faster=sum(x < 1 for x in m), tied=sum(x == 1 for x in m),
                rounds=sum(map(len, ratios)), nonwinning_rounds=sum(x >= 1 for r in ratios for x in r),
                median_reduction_pct=round(100 * (1 - median(m)), 4),
                min_reduction_pct=round(100 * (1 - max(m)), 4), max_reduction_pct=round(100 * (1 - min(m)), 4))


def measure(root, key, job, rows, totals, groups, by_case):
    suite, subset = (key, 'all') if key in ('pilot', 'extended', 'additional') else ('pilot', key)
    if key == 'large':
        suite = 'extended'
    flip = int(job == JOBS[key][-1])
    account = (root / f'{job}.accounting.txt').read_text().strip().split('|')
    assert len(account) == 5 and account[:3] == [str(job), 'COMPLETED', '0:0']
    log = (root / f'{job}.log').read_text().splitlines()
    assert account[-1] in log and 'gfx906:sramecc-:xnack-' in log
    assert any(re.search(r'\bCOUNT=1$', line) for line in log)
    assert f'suite={suite} flip={flip} subset={subset}' in log
    assert ('ACPP_RT_GC_TRIGGER_BATCH_SIZE=8192' in log) == (job in (23792733, 23792738) or key == 'large')
    assert not any('Mismatch' in s or 'corrupted' in s for s in log)
    assert {line for line in log if line.endswith('/run: OK')} == {f"{suite}/{r['case']}/run: OK" for r in rows}
    paths = hashes(root, root / f'{job}-events.sha256')
    assert set(paths) == {str(f.relative_to(root)) for f in (root / f'{job}-events').iterdir()}
    expected = set()
    active = []
    for row in rows:
        name = row['case']
        if subset == 'large':
            if math.prod(row['shape']) < 256:
                continue
            assert not row['active']
        elif subset != 'all' and not row['active']:
            continue
        for config in configurations(row, subset):
            grid, local, mode, _, _ = config
            block = 'x'.join(map(str, local))
            label = f'{name}-g{grid}-{block}-{mode}'
            assert label in log
            path = f'{job}-events/{label}.jsonl'
            expected.add(path)
            ratios = events(root / path, flip, row['pitch'], config, totals)
            if not ratios:
                continue
            if not row['active']:
                groups['large_repeat' if subset == 'large' else 'static_fallback'].append(ratios)
            elif math.prod(local) < 32:
                groups['small_group_fallback'].append(ratios)
            else:
                active.append(ratios)
                category = 'regular' if subset == 'all' else subset
                groups[category].append(ratios)
                groups['active'].append(ratios)
                by_case[label].append((job, median(ratios)))
                if category == 'regular':
                    groups['regular/' + ('f16' if row['half'] else 'f32')].append(ratios)
                    if name.endswith('-alone'):
                        groups['regular/alone'].append(ratios)
    assert expected == {path for path in paths if path.endswith('.jsonl')}
    return dict(node=account[-1], configurations=len(expected), active=summary(active) if active else None)


def assembly(root):
    counts = Counter()
    for job in (23792697, 23792698, 23792826):
        out = root / f'{job}-offline'
        metrics = read(out / 'summary.json')
        files = sorted((root / f'{job}-events').glob('*.ll'))
        assert len(metrics) == 6 and len(files) == 3
        for raw in files:
            code = []
            fallback = job != 23792698 or 'collision' in raw.stem
            for arm in ('base', 'copy'):
                stem = raw.stem + '-' + arm
                ir = (out / (stem + '.ll')).read_text()
                assert ir in raw.read_text() and ir.count('define amdgpu_kernel') == 1
                tag = 'baseline' if arm == 'base' else 'microtile'
                serial = job == 23792697 and 'collision' not in stem and arm == 'copy'
                assert tag + '_profile_kernelENK3$_' + str(int(serial)) in ir
                asm = (out / (stem + '.s')).read_text()
                assert 'amdgcn-amd-amdhsa--gfx906' in asm and 'v_mfma' not in asm
                assert re.search(r'\.amdhsa_private_segment_fixed_size\s+0\b', asm)
                for key, value in metrics[stem].items():
                    if key.startswith(('next_free_', 'private_segment')):
                        assert int(re.search(r'\.amdhsa_' + key + r'\s+(\d+)', asm)[1]) == value
                    else:
                        assert len(re.findall(r'^\s+' + key, asm, re.M)) == value
                body = asm.split('; %bb.0:')[1].split('.amdhsa_kernel')[0]
                assert 's_endpgm' in body
                code.append(re.sub(r';[^\n]*', '', body))
            assert (code[0] == code[1]) == fallback, raw
            if fallback:
                assert metrics[raw.stem + '-base'] == metrics[raw.stem + '-copy']
            else:
                assert metrics[raw.stem + '-copy']['s_cbranch'] < metrics[raw.stem + '-base']['s_cbranch']
            counts['identical' if fallback else 'distributed'] += 1
    return counts


def diagnostic(root):
    for base, job in [(root.parent, 23792630), (root, 23792717)]:
        assert f'{job}|FAILED|6:0|' in (base / f'{job}.accounting.txt').read_text()
        assert 'smallbin double linked list corrupted' in (base / f'{job}.partial.log').read_text()
    old = root.parent
    assert '23792635|COMPLETED|0:0|' in (old / '23792635.accounting.txt').read_text()
    files = hashes(old, old / '23792635-events.sha256')
    assert len(files) == 50
    slow = []
    for path in files:
        if '-f16-' in path and path.endswith('-1x1x1-full.jsonl'):
            r = [median(json.loads(x)['samples_ns']) for x in (old / path).read_text().splitlines()]
            assert len(r) == 14
            slow.append(median(y/x for x, y in zip(r[::2], r[1::2])))
    assert len(slow) == 5 and min(slow) > 1.5
    return dict(excluded_failures=[23792630, 23792717], unguarded_half_local1_ratios=sorted(slow))


def main(root):
    suites = {s: sources(root, s, n) for s, n in [('pilot', 14), ('extended', 22), ('additional', 16)]}
    totals = Counter()
    groups, by_case = defaultdict(list), defaultdict(list)
    jobs = {}
    for name, ids in JOBS.items():
        for job in ids:
            suite = 'extended' if name == 'large' else name
            rows = suites.get(suite, suites['pilot'])
            jobs[str(job)] = measure(root, name, job, rows, totals, groups, by_case)
        assert len({jobs[str(j)]['node'] for j in ids}) == len(ids)
    stats = {k: summary(v) for k, v in groups.items()}
    for key, count in [('regular', 400), ('sparse', 240), ('boundary', 120), ('static_fallback', 120),
                       ('small_group_fallback', 80), ('regular/alone', 60), ('large_repeat', 16)]:
        assert stats[key]['pairs'] == count
    assert not stats['regular']['nonwinning_rounds'] and stats['sparse']['faster'] == 240
    assert stats['boundary']['faster'] == 119 and stats['active']['min_reduction_pct'] > -1
    assert all(stats[k]['median_reduction_pct'] == 0 for k in ('small_group_fallback', 'static_fallback', 'large_repeat'))
    assert len(by_case) == 290 and all(median(v for _, v in runs) < 1 for runs in by_case.values())
    repeats = {key: runs for key, runs in by_case.items() if any(v >= 1 for _, v in runs)}
    assert len(repeats) == 1 and len(next(iter(repeats.values()))) == 5
    variants = {r['case']: r['hashes'] for r in suites['additional']}
    for dtype in ('f16', 'f32'):
        prefix = f'1x16x8-{dtype}-reverse-padded-holes-'
        assert variants[prefix + 'alone'] == variants[prefix + 'full']
    report = dict(contract_counts=contracts(root), matrices=matrix(root), instructions=assembly(root),
                  diagnostics=diagnostic(root), jobs=jobs, totals=totals, timing=stats,
                  distinct_active_launch_labels=len(by_case), repeat_ratios=repeats,
                  compiler=hashes(root, root / 'v4.sha256', False))
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('Run without -O so the audit assertions are active')
    main(Path(sys.argv[1]) / 'guard')
