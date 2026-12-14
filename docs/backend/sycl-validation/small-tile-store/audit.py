"""Audit matched whole programs, all device runs, controls and conditional schedules."""
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import re
from statistics import median
import sys

SUITES = {
    'pilot': (14, ['23791896', '23791899']),
    'layouts': (44, ['23791933']),
    'cross': (16, ['23791905', '23791907']),
    'confirm': (12, ['23791940', '23791942']),
    'heldout': (27, ['23791959', '23791962']),
    'ablate': (20, ['23792028', '23792029']),
    'precision': (10, ['23792312', '23792314']),
    'varied': (22, ['23792324']),
    'long': (20, ['23792333', '23792336']),
    'staged': (8, ['23792367', '23792368']),
    'coverage': (44, ['23792376']),
    'extra': (24, ['23792381', '23792383']),
    'factors': (4, ['23792389', '23792392']),
}
AXES = {'large': 'sycl.cooperative_load_staging', 'init': 'sycl.accumulator_init_forwarded',
        'unroll': 'sycl.ordered_reduction_unroll', 'promotion': 'sycl.register_accumulator',
        'narrow': 'sycl.two_column_launch_guard'}
FOUR_WAY = ('cross', 'confirm', 'ablate', 'precision', 'long', 'staged', 'factors')
REPEATS = ('23792008', '23792009')
LONG_REPEATS = ('23792409', '23792415')


def read(path):
    return json.loads(path.read_text())


def hashes(path, root=None):
    rows = [line.split('  ', 1) for line in path.read_text().splitlines()]
    values = {name: sha for sha, name in rows}
    assert len(values) == len(rows) > 0
    if root:
        for name, sha in values.items():
            assert hashlib.sha256((root / name).read_bytes()).hexdigest() == sha, name
    return values


def verify_sources(directory, final, suite, n, counts):
    manifest = suite + '/manifest.json'
    rows = read(directory / manifest)
    checked = read(final / manifest)
    assert len(rows) == len(checked) == len({r['case'] for r in rows}) == n
    source = hashes(directory / suite / 'sources.sha256', directory)
    replay = hashes(final / 'replay.sha256') if directory != final else source
    assert hashlib.sha256((final / manifest).read_bytes()).hexdigest() == replay[manifest]
    binary = hashes(directory / suite / 'binaries.sha256')
    assert set(binary) == {suite + '/' + row['case'] + '/run' for row in rows}
    result = []
    for earlier, current in zip(rows, checked, strict=True):
        assert {k: v for k, v in earlier.items() if k != 'variants'} == {
            k: v for k, v in current.items() if k != 'variants'}
        case = earlier['case']
        prefix = f'{suite}/{case}/'
        step = 2 if earlier['axis'] else 1
        assert step == (2 if suite in FOUR_WAY else 1)
        assert len(earlier['variants']) == 2 * step
        for i, (old, new) in enumerate(zip(earlier['variants'], current['variants'], strict=True)):
            base = earlier['variants'][i % step]
            name = prefix + f'v{i}'
            ir = (directory / (name + '.memir')).read_text()
            assert old['active'] == ir.count('sycl.small_tile_store')
            assert old['sha256'] == source[name + '.sycl']
            assert old['distribution'] == ir.count('sycl.distribution_depth') == base['distribution'] + old['active']
            assert old['barriers'] == ir.count('gpu.barrier') == base['barriers'] + old['active']
            assert old['lds'] == base['lds'] and old['markers'] == base['markers']
            assert all(ir.count(key) == value for key, value in old['markers'].items())
            assert (old['sha256'] != base['sha256']) == bool(old['active'])
            if earlier['axis'] == 'reuse':
                assert (old['lds'][0] > old['lds'][1]) == bool(i % 2)
            elif step == 2:
                assert bool(old['markers'][AXES[earlier['axis']]]) == bool(i % 2)
                if earlier['axis'] == 'unroll' and i % 2:
                    factor = earlier['options']['reduction_unroll']
                    assert f'sycl.ordered_reduction_unroll = {factor} : i64' in ir
                if earlier['axis'] == 'narrow' and i % 2:
                    assert 'sycl.two_column_launch_guard = 64 : i64' in ir
            target = i if new['active'] else i % step
            assert new == earlier['variants'][target]
            if new['active']:
                assert i >= step and old['markers']['sycl.accumulator_init_forwarded']
                assert current['shape'][2] >= 64 and current['dtype'] == 'f16'
                assert old['markers']['sycl.cooperative_load_staging'] == 2
            if source is not replay:
                counts['off' if i < step else 'kept' if new['active'] else 'fallback'] += 1
            for suffix in ('.memir', '.sycl'):
                assert replay[name + suffix] == source[prefix + f'v{target}' + suffix]
        if earlier == current:
            for f in ('main.cpp', 'kernel_pair.h'):
                assert replay[prefix + f] == source[prefix + f]
            kind = 'active' if earlier['variants'][-1]['active'] else 'control'
            if earlier['axis'] in ('init', 'large') and kind == 'active':
                assert earlier['variants'][0] == earlier['variants'][2]
                assert earlier['variants'][3]['active']
                kind = 'conditional'
            elif step == 2 and kind == 'active':
                assert len({v['sha256'] for v in earlier['variants']}) == 4
        else:
            kind = 'withdrawn'
        result.append(dict(earlier, kind=kind))
    return result, binary


def configurations(suite, probe):
    if probe:
        yield 3, (64, 1, 1), 'tail', 'ieee'
        return
    yield 3, (64, 1, 1), 'tail', 'finite'
    if suite == 'repeat':
        yield 96, (48, 1, 1), 'full', 'finite'
        return
    for size in ((48, 64, 128, 256) if suite in ('heldout', 'varied', 'extra') else (64, 128)):
        yield 96, (size, 1, 1), 'full', 'finite'
    yield 3, (4, 4, 4), 'tail', 'ieee'
    if suite in ('pilot', 'heldout', 'varied', 'extra'):
        yield 3, (3, 5, 1), 'unit', 'ieee'
        yield 3, (64, 1, 1), 'empty', 'ieee'
        yield 3, (1, 1, 1), 'full', 'ieee'


def stats(series):
    values = list(map(median, series))
    return dict(count=len(series), faster=sum(v < 1 for v in values),
                every_round_faster=sum(max(r) < 1 for r in series),
                ratio=[min(values), median(values), max(values)])


def job_results(root, suite, job, flip, rows, binaries, pooled):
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
    variants = 4 if suite in FOUR_WAY else 2
    probe = job == '23792327'
    repeat = job in LONG_REPEATS
    if probe:
        assert 'subset=ir' in log
        rows = [row for row in rows if row['axis'] == 'unroll']
        assert len(rows) == 8
    elif repeat:
        assert 'subset=repeat' in log
        rows = [row for row in rows if row['shape'][2] == 128]
        assert len(rows) == 8 and all(r['kind'] == 'active' for r in rows)
    elif job in REPEATS:
        assert 'subset=unroll' in log
        rows = [row for row in rows if row['axis'] == 'unroll']
        assert len(rows) == 4
    for row in rows:
        case = row['case']
        for grid, local, bounds, data in configurations('repeat' if repeat else suite, probe):
            key = f'{case}-g{grid}-' + 'x'.join(map(str, local)) + f'-{bounds}-{data}'
            path = f'{job}-events/{key}.jsonl'
            assert path in files, path
            events = [json.loads(line) for line in (root / path).read_text().splitlines()]
            rounds, samples = (6, 80) if variants == 4 else (5, 63)
            if repeat:
                rounds, samples = 11, 255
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
            kind = row['kind']
            if variants == 2:
                if repeat:
                    kind = 'repeat'
                ratios = [b / a for a, b in rounds]
                if kind in ('active', 'repeat') and max(ratios) >= 1:
                    configs[key] = dict(kind=kind, median_ns=rounds)
                groups[kind].append(ratios)
                pooled[kind].append(ratios)
            else:
                if kind == 'active' and row['axis'] == 'narrow' and local[0] != 64:
                    kind = 'untiled'
                result = dict(kind=kind, axis=row['axis'])
                for tag, num, den in (('existing_without', 1, 0), ('existing_with', 3, 2),
                                      ('store_without', 2, 0), ('store_with', 3, 1)):
                    ratios = [r[num] / r[den] for r in rounds]
                    result[tag] = median(ratios)
                    pooled[f"{kind}/{row['axis']}/{tag}"].append(ratios)
                configs[key] = result
    expected = {f'{job}-events/{path.name}' for path in (root / f'{job}-events').glob('*.jsonl')}
    assert {p for p in files if p.endswith('.jsonl')} == expected and len(expected) == count['files']
    return dict(suite=suite, node=completed[4], flip=flip, counts=dict(count),
                timing={k: stats(v) for k, v in groups.items()}, interactions=configs)


def verify_isa(directory, job, expected):
    offline = directory / f'{job}-offline'
    isa = read(offline / 'summary.json')
    assert len(isa) == expected
    instructions = {}
    for name, info in isa.items():
        asm = (offline / f'{name}.s').read_text()
        assert 'amdgcn-amd-amdhsa--gfx906' in asm
        for opcode in ('global_store', 'ds_read', 'v_mfma', 's_cbranch', 's_barrier'):
            assert len(re.findall(r'^\s+' + opcode, asm, re.M)) == info[opcode]
        for attr in ('next_free_vgpr', 'next_free_sgpr', 'private_segment_fixed_size'):
            assert int(re.search(r'\.amdhsa_' + attr + r'\s+(\d+)', asm)[1]) == info[attr]
        assert info['private_segment_fixed_size'] == info['v_mfma'] == 0
        instructions[name] = [s.split(';')[0].strip() for s in asm.splitlines() if re.match(r'^\s+[a-z]', s)]
        assert instructions[name]
    for name in isa:
        if not name.endswith('-base'):
            continue
        key = name[:-4]
        for before, after in ([('base', 'v2'), ('small', 'v3')] if expected == 32 else [('base', 'small')]):
            a, b = key + before, key + after
            if key.endswith('-short-'):
                assert instructions[a] == instructions[b]
            else:
                assert isa[b]['global_store'] < isa[a]['global_store']
    return isa


def check_coverage(folder, rows, binaries):
    earlier = hashes(folder / 'sources.sha256')
    built = hashes(folder / 'binaries.sha256')
    current = hashes(folder / 'coverage/sources.sha256')
    assert Counter((r['dtype'], r['kind']) for r in rows) == {('f16', 'active'): 22, ('f32', 'control'): 22}
    for row in rows:
        prefix = 'coverage/' + row['case'] + '/'
        if row['kind'] == 'active':
            assert built[prefix + 'run'] == binaries[prefix + 'run']
            assert all(earlier[k] == sha for k, sha in current.items() if k.startswith(prefix))


def main(root):
    if not __debug__:
        raise RuntimeError('Run without -O')
    final = root / 'release'
    guarded = root / 'guarded'
    for folder, n in [(root, 51), (root / 'final', 55), (guarded, 75), (final, 83)]:
        contracts = read(folder / 'contracts/results.json')
        staging = read(folder / 'staging/results.json')
        prior = [row for p in (folder / 'regressions').glob('*.json') for row in read(p)]
        assert len(contracts) == n and len(staging) == 51 and len(prior) == 1579
        assert all(r['status'] == 'PASS' for r in contracts + staging + prior)
    replay, totals, pooled, jobs = Counter(), Counter(), defaultdict(list), {}
    for suite, (size, ids) in SUITES.items():
        if suite in ('pilot', 'layouts', 'cross'):
            folder = root
        elif suite in ('confirm', 'heldout'):
            folder = root / 'final'
        elif suite in ('ablate', 'precision', 'long', 'varied'):
            folder = guarded
        else:
            folder = final
        rows, binaries = verify_sources(folder, final, suite, size, replay)
        if suite == 'coverage':
            check_coverage(folder, rows, binaries)
        orders = list(enumerate(ids))
        if suite == 'cross':
            orders.extend(enumerate(REPEATS))
        if suite == 'extra':
            orders.extend(enumerate(LONG_REPEATS))
        if suite == 'precision':
            orders.append((0, '23792327'))
        for flip, job in orders:
            jobs[job] = job_results(folder, suite, job, flip, rows, binaries, pooled)
            totals.update(jobs[job]['counts'])
        assert len({jobs[job]['node'] for job in ids}) == len(ids)
    for pair in (REPEATS, LONG_REPEATS):
        assert len({jobs[job]['node'] for job in pair}) == 2
    assert replay == {'off': 263, 'kept': 48, 'fallback': 215}
    summaries = {k: stats(v) for k, v in sorted(pooled.items())}
    for key, s in summaries.items():
        # Require both store marginals and the old pass with stores enabled.
        # The old pass alone measures baseline behavior, including losses.
        if key in ('active', 'repeat'):
            assert s['faster'] == s['count'], (key, s)
        if ((key.startswith('active/') and not key.endswith('/existing_without'))
                or (key.startswith('conditional/') and key.endswith('_with'))
                or key.startswith('untiled/narrow/store_')):
            assert s['every_round_faster'] == s['count'], (key, s)
    for axis, count in [('unroll', 96), ('narrow', 16)]:
        for tag in ('existing_without', 'existing_with', 'store_without', 'store_with'):
            assert summaries[f'active/{axis}/{tag}']['count'] == count
    assert summaries['active']['count'] == 326 and summaries['repeat']['count'] == 32
    assert summaries['conditional/init/store_with']['count'] == 24
    assert summaries['conditional/large/store_with']['count'] == 48
    isa = {job: verify_isa(folder, job, n) for folder, job, n in (
        (root, '23791896', 6), (guarded, '23792327', 32), (guarded, '23792324', 6),
        (final, '23792381', 6),
    )}
    print(json.dumps(dict(replay=replay, totals=totals, pooled=summaries, jobs=jobs, isa=isa), indent=2))


if __name__ == '__main__':
    main(Path(sys.argv[1]))
