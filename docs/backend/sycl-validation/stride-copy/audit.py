"""Read-only audit of the dynamic-stride gfx906 experiment (standard library)."""
from collections import Counter, defaultdict
from hashlib import sha256
import json
import math
from pathlib import Path
import re
from statistics import median
import sys


JOBS = {'pilot': (23792932, 23792934), 'held': (23792943, 23792947), 'limits': (23792950, 23792952),
        'held_limits': (23792957, 23792958), 'balanced': (23792981, 23792983)}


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


def summary(ratios):
    m = [median(r) for r in ratios]
    return dict(pairs=len(m), faster=sum(x < 1 for x in m), tied=sum(x == 1 for x in m),
                rounds=sum(map(len, ratios)), nonwinning_rounds=sum(x >= 1 for r in ratios for x in r),
                median_reduction_pct=round(100 * (1 - median(m)), 4),
                min_reduction_pct=round(100 * (1 - max(m)), 4), max_reduction_pct=round(100 * (1 - min(m)), 4))


def contracts(root):
    counts = {}
    for folder, n in [('short-copy', 201), ('small-tile-staging', 51), ('small-tile-store', 83)]:
        rows = read(root / folder / 'results.json')
        assert len(rows) == n and all(x['status'] == 'PASS' for x in rows)
        counts[folder] = n
    for path in (root / 'regressions').glob('*.json'):
        rows = read(path)
        assert rows and all(x['status'] == 'PASS' for x in rows)
        counts[path.stem] = len(rows)
    assert len(counts) == 11 and sum(counts.values()) == 3270
    rows = read(root / 'contracts/results.json')
    assert len(rows) == len({r['case'] for r in rows}) == 186
    assert 'PASS 186' in (root / 'contracts.log').read_text()
    counts['strided-copy'] = len(rows)
    return counts


def replay(root):
    prior = read(root / 'prior.json')
    active = Counter()
    dots = read(root / 'dots.json')
    assert len(dots) == 132 and len({x['case'] for x in dots}) == 44
    assert [[x['case'], x['shape'], x['pair'][0]['sycl']] for x in dots] == prior['matrices']
    for x in dots:
        a, b = x['pair']
        assert a == b
        active.update(k for k, count in a['markers'].items() if count)
    assert len(active) == 8
    counts = Counter()
    for suite, rows in read(root / 'replay.json').items():
        for row, (case, old) in zip(rows, prior['copies'][suite], strict=True):
            assert case == row['case']
            a, b, c, d = row['arms']
            assert old == [a['sycl'], b['sycl']]
            if row['dynamic']:
                assert a == b != c == d
                counts['dynamic'] += 1
            else:
                assert a == c and b == d
                counts['static' if a != b else 'no_op'] += 1
    assert counts == {'static': 40, 'dynamic': 2, 'no_op': 10}
    return dict(matrices=len(dots), matrix_markers=active, short_copies=counts)


def oracle(root):
    counts = {}
    for tag, folder in [('span', root.parent), ('span_and_gcd', root)]:
        rows = read(folder / 'oracle.json')
        assert len(rows) == 12
        assert {r['bits'] for r in rows.values()} == {32, 62, 63}
        src = (folder / 'oracle.cpp').read_text()
        for path, record in rows.items():
            guard = re.findall(r'  auto disjoint_strides = .*?\n  };', (folder / path).read_text(), re.S)
            assert len(guard) == 2 and guard[0] == guard[1] and guard[0] in src
            assert 0 < record['chosen'] <= record['unique']
            assert record['unique'] + record['collisions'] == record['total']
        counts[tag] = {k: sum(r[k] for r in rows.values()) for k in ('total', 'unique', 'collisions', 'chosen')}
        assert counts[tag]['total'] == 97740 and counts[tag]['collisions'] == 41958
    assert counts['span']['chosen'] == 13713 and counts['span_and_gcd']['chosen'] == 20010
    assert 'PASS 97740 host dispatches' in (root / 'oracle.log').read_text()
    return counts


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
        enabled = (64 <= math.prod(row['shape']) < 256
                   and row['options']['distribute_work'])
        assert row['active'] is enabled
        before, after = [(f / f'v{i}.sycl').read_text() for i in range(2)]
        ir0, ir1 = [(f / f'v{i}.memir').read_text() for i in range(2)]
        assert row['hashes'] == [sha256(x.encode()).hexdigest() for x in (before, after)]
        assert (before != after) == (ir0 != ir1) == enabled
        assert 'sycl.short_copy' not in ir0 and 'triton_sycl_short_copy' not in before
        for marker in ('input', 'output', 'min_group = 32 : i64'):
            assert ir1.count('sycl.short_copy_' + marker) == enabled
        assert ir1.count('sycl.strided_copy') == enabled
        if enabled:
            assert after.count('&& disjoint_strides()') == 2
            assert (f / 'kernel_pair.h').read_text().count('selected = blockX') == 2
            assert ir1.count('sycl.scalar_half_bits') == 2 * row['half']
            assert after.count('blockX * blockY * blockZ >= 32ULL') == 2
            assert after.count('if constexpr (triton_sycl_short_copy)') == 2
            assert after.count('fence_space::global_and_local') == 1
            assert serial_source(before) == serial_source(after), name
    assert set(hashes(root, base / 'sources.sha256')) == contents
    return rows


def configurations(row, category):
    dense = (1, 1)
    if category == 'balanced':
        yield 96, (256, *dense), 'empty', 'pad', 16, 192
        yield 96, (1024, *dense), 'full', 'dense', 16, 192
        yield 96, (1024, *dense), 'empty', 'pad', 16, 192
        yield 96, (31, *dense), 'full', 'dense', 16, 192
        yield 96, (64, *dense), 'unit', 'zero', 16, 192
        if row['shape'][1] > 1:
            yield 96, (64, *dense), 'unit', 'overlap', 16, 192
        return
    if category == 'limits':
        for n in (32, 256, 512, 1024):
            yield 96, (n, *dense), 'empty', 'pad', 15, 191
            yield 96, (n, *dense), 'full', 'dense', 15, 191
        yield 1, (64, *dense), 'tail', 'dense', 15, 191
        return
    yield 3, (64, 1, 1), 'tail', 'dense', 7, 95
    yield 96, (2, 4, 4), 'full', 'pad', 7, 95
    yield 96, (64, 1, 1), 'full', 'dense', 7, 95
    yield 96, (256, 1, 1), 'empty', 'pad', 7, 95
    yield 96, (31, 1, 1), 'full', 'dense', 15, 191
    yield 96, (64, 1, 1), 'unit', 'zero', 7, 95
    yield 3, (1, 1, 1), 'full', 'dense', 1, 0
    yield 3, (4, 4, 4), 'alias', 'pad', 1, 0
    if row['shape'][1] > 1:
        yield 96, (64, 1, 1), 'unit', 'overlap', 7, 95
    if row['mode'] != 'row':
        yield 96, (48, 1, 1), 'full', 'reverse', 7, 95
        yield 96, (128, 1, 1), 'full', 'skip', 7, 95
        yield 3, (3, 5, 1), 'alias', 'reverse', 1, 0
        yield 3, (64, 1, 1), 'alias', 'reverse', 1, 0
        if row['shape'][1] > 1:
            yield 96, (64, 1, 1), 'full', 'transpose', 7, 95
            yield 96, (64, 1, 1), 'full', 'interleave', 7, 95
            yield 3, (64, 1, 1), 'alias', 'transpose', 1, 0


def events(path, flip, pitch, config, totals, parallel):
    grid, local, mode, layout, rounds, count = config
    data = [json.loads(line) for line in path.read_text().splitlines()]
    assert len(data) == rounds * 2, path
    times = []
    for i, r in enumerate(data):
        assert (r['enabled'], r['first'], r['round']) == (i % 2, (flip + i // 2) % 2, i // 2)
        assert (r['grid'], tuple(r['local']), r['bounds']) == (grid, local, mode)
        assert r['layout'] == layout and r['parallel'] == int(parallel and i % 2)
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



def measure(root, key, job, rows, totals, groups, by_case, controls):
    suite = 'pilot' if key in ('pilot', 'limits') else 'held'
    category = 'regular' if key in ('pilot', 'held') else key.split('_')[-1]
    flip = int(job == JOBS[key][-1])
    account = (root / f'{job}.accounting.txt').read_text().strip().split('|')
    assert len(account) == 5 and account[:3] == [str(job), 'COMPLETED', '0:0']
    log = (root / f'{job}.log').read_text().splitlines()
    assert account[-1] in log and 'gfx906:sramecc-:xnack-' in log
    assert any(re.search(r'\bCOUNT=1$', line) for line in log)
    args = f'suite={suite} flip={flip} gc=8192'
    if category == 'regular':
        assert args in log or args + ' subset=all' in log
    else:
        assert args + ' subset=' + category in log
    assert not any('Mismatch' in s or 'corrupted' in s or 'wrong kernel' in s for s in log)
    assert {line for line in log if line.endswith('/run: OK')} == {f"{suite}/{r['case']}/run: OK" for r in rows}
    paths = hashes(root, root / f'{job}-events.sha256')
    assert set(paths) == {str(f.relative_to(root)) for f in (root / f'{job}-events').iterdir()}
    expected = set()
    active = []
    for row in rows:
        name = row['case']
        for config in configurations(row, category):
            grid, local, mode, layout, _, _ = config
            small = math.prod(local) < 32
            conflict = layout in ('zero', 'overlap')
            parallel = row['active'] and not small and not conflict
            block = 'x'.join(map(str, local))
            label = f'{name}-g{grid}-{block}-{mode}-{layout}'
            assert label in log
            path = f'{job}-events/{label}.jsonl'
            expected.add(path)
            ratios = events(root / path, flip, row['pitch'], config, totals, parallel)
            if not ratios:
                totals['parallel_aliases'] += parallel and mode == 'alias'
                continue
            if not parallel:
                reason = ('static_fallback' if not row['active'] else
                          'small_group_fallback' if small else 'collision_fallback')
                groups[reason].append(ratios)
                groups[category + '/' + reason].append(ratios)
                controls[label].append((job, median(ratios)))
                continue
            active.append(ratios)
            groups[category].append(ratios)
            groups['active'].append(ratios)
            by_case[label].append((job, median(ratios)))
            if category == 'regular':
                groups['regular/' + ('f16' if row['half'] else 'f32')].append(ratios)
                groups['regular/' + ('alone' if name.endswith('-alone') else 'full')].append(ratios)
                if layout == 'interleave':
                    groups['interleave'].append(ratios)
    assert expected == {path for path in paths if path.endswith('.jsonl')}
    return dict(node=account[-1], configurations=len(expected), active=summary(active))

def assembly(root):
    counts = Counter()
    for job in (23792932, 23792981):
        out = root / f'{job}-offline'
        metrics = read(out / 'summary.json')
        files = sorted((root / f'{job}-events').glob('*.ll'))
        assert len(metrics) == 12 and len(files) == 6
        for raw in files:
            code = []
            fallback = job == 23792981 or raw.stem.endswith(('-dense', '-overlap'))
            for arm in ('base', 'copy'):
                stem = raw.stem + '-' + arm
                ir = (out / (stem + '.ll')).read_text()
                assert ir in raw.read_text() and ir.count('define amdgpu_kernel') == 1
                tag = 'baseline' if arm == 'base' else 'microtile'
                index = 0 if arm == 'base' else (2 if fallback else 1)
                assert tag + '_profile_kernelENK3$_' + str(index) in ir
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
                assert metrics[raw.stem + '-copy']['next_free_vgpr'] < metrics[raw.stem + '-base']['next_free_vgpr']
                assert metrics[raw.stem + '-copy']['s_cbranch'] < metrics[raw.stem + '-base']['s_cbranch']
            counts['identical' if fallback else 'distributed'] += 1
    return counts


def provenance(root):
    # Earlier span-only builds and unsuccessful runs are not timing inputs.
    initial = root.parent
    for job in (23792883, 23792887, 23792894, 23792896):
        status = (initial / f'{job}.accounting.txt').read_text().split('|')
        assert status[0] == str(job)
        if job < 23792894:
            assert status[1:3] == ['COMPLETED', '0:0']
            hashes(initial, initial / f'{job}-events.sha256')
            interleaved = list((initial / f'{job}-events').glob('*-interleave.jsonl'))
            assert len(interleaved) == 4
            assert all(not json.loads(line)['parallel'] for f in interleaved for line in f.read_text().splitlines())
        else:
            assert status[1:3] == ['FAILED', '6:0']
            log = (initial / f'{job}.log').read_text()
            assert '1x16x4-f16-broadcast-holes-full-g96-64x1x1-full-interleave' in log
            assert 'std::out_of_range' in log and 'vector::_M_range_check' in log
    for suite in ('pilot', 'held'):
        hashes(initial, initial / suite / 'sources.sha256')
    a, b = [hashes(initial, initial / f'v{n}.sha256', False) for n in (1, 2)]
    assert len(b) == 7 and a.keys() == b.keys()
    assert [p for p in b if b[p] != a[p]] == ['third_party/sycl/tool/triton-sycl-translate/EmitSYCL.cpp']
    harness = hashes(root, root / 'harness.sha256', False)
    assert len(harness) == 9
    for suite in ('pilot', 'held'):
        for row in read(root / suite / 'manifest.json'):
            path = root / suite / row['case'] / 'main.cpp'
            assert sha256(path.read_bytes()).hexdigest() == harness['driver.cpp']
    return dict(compiler=b, harness=harness, binaries=hashes(initial, initial / 'build-v2.sha256', False))


def main(root):
    groups, by_case, controls = defaultdict(list), defaultdict(list), defaultdict(list)
    totals, jobs = Counter(), {}
    suites = {'pilot': sources(root, 'pilot', 8), 'held': sources(root, 'held', 20)}
    variants = {r['case']: r['hashes'] for r in suites['held']}
    for dtype in ('f16', 'f32'):
        prefix = f'1x8x8-{dtype}-negative-all-'
        assert variants[prefix + 'alone'] == variants[prefix + 'full']
    for key, ids in JOBS.items():
        rows = suites['pilot' if key in ('pilot', 'limits') else 'held']
        for job in ids:
            jobs[str(job)] = measure(root, key, job, rows, totals, groups, by_case, controls)
        assert len({jobs[str(j)]['node'] for j in ids}) == len(ids)
    stats = {k: summary(v) for k, v in groups.items()}
    for key, count in [('regular', 320), ('interleave', 32), ('regular/alone', 32), ('limits', 396),
                       ('balanced', 84), ('active', 800), ('static_fallback', 280),
                       ('small_group_fallback', 72), ('collision_fallback', 132)]:
        assert stats[key]['pairs'] == count
    assert all(stats[k]['median_reduction_pct'] == 0 for k in stats if k.endswith('_fallback'))
    assert stats['interleave']['nonwinning_rounds'] == 0
    assert len(by_case) == 336 and all(median(v for _, v in runs) < 1 for runs in by_case.values())
    nonwins = {key: runs for key, runs in by_case.items() if any(v >= 1 for _, v in runs)}
    outliers = {key: runs for key, runs in controls.items() if any(abs(v - 1) > .02 for _, v in runs)}
    report = dict(contract_counts=contracts(root), prior_replay=replay(root), dispatch=oracle(root),
                  instructions=assembly(root), jobs=jobs, totals=totals, timing=stats,
                  distinct_active_labels=len(by_case), nonwinning_active_repeats=nonwins,
                  control_repeats_over_two_percent=outliers, build=provenance(root))
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('Run without -O so the audit assertions are active')
    main(Path(sys.argv[1]) / 'release')
