"""Interleave four schedules in one executable and one queue for each axis."""
import json
from pathlib import Path
import re
import sys

from cases import FULL, prepare_case
from prepare_factorial import driver

AXES = {
    'microtile': ('matmul_microtile', 'sycl.register_tile_rows'),
    'tiling': ('matmul_register_tiling', 'sycl.register_tile = 4'),
    'init': ('accumulator_init_forwarding', 'sycl.accumulator_init_forwarded'),
    'large': ('cooperative_load_staging', 'sycl.cooperative_load_staging'),
    'store': ('terminal_store_distribution', 'sycl.terminal_store_distribution'),
    'unroll': ('reduction_unroll', 'sycl.ordered_reduction_unroll'),
    'narrow': ('matmul_register_tiling_2col', 'sycl.two_column_launch_guard'),
    'reuse': ('reuse_local_memory', None),
    'promotion': ('register_accumulator', 'sycl.register_accumulator'),
}


def contexts():
    for layout in ('NN', 'TT'):
        for axis in ('microtile', 'tiling', 'init', 'large', 'store'):
            # Hold unroll off because short K is ineligible in the tiled arm.
            opts = FULL | dict(reduction_unroll=1) if axis == 'tiling' else FULL
            yield axis, (8, 32, 16), layout, opts, None
        for axis in ('unroll', 'promotion', 'init'):
            opts = FULL
            if axis == 'promotion':
                opts = FULL | dict(reduction_unroll=1, accumulator_init_forwarding=False)
            yield axis, (16, 16, 8), layout, opts, None
        yield 'narrow', (8, 16, 16), layout, FULL | dict(matmul_register_tiling_2col=True), None
        yield 'reuse', (8, 16, 16), layout, FULL, ('none', '', 1, 2)


def mixed_contexts():
    for shape, layout in (((4, 64, 32), 'NN'), ((4, 64, 32), 'TT'),
                          ((16, 8, 16), 'NN'), ((16, 8, 16), 'TT')):
        for axis in ('unroll', 'promotion', 'init'):
            opts = FULL
            if axis == 'promotion':
                opts = FULL | dict(reduction_unroll=1, accumulator_init_forwarding=False)
            yield axis, shape, layout, opts, None


def heldout_contexts():
    for layout in ('NN', 'TT'):
        for shape in ((8, 64, 16), (64, 8, 16), (4, 128, 32)):
            yield 'init', shape, layout, FULL, None
            axis = 'microtile' if shape[0] == 8 else 'unroll'
            yield axis, shape, layout, FULL, None


def confirm_contexts():
    # Repeat every previously active initialization comparison with the
    # constant-seed requirement. Add both operand orientations on new sizes.
    for layout in ('NN', 'TT'):
        for shape in ((8, 32, 16), (4, 64, 32), (8, 64, 16), (64, 8, 16), (4, 128, 32)):
            yield 'init', shape, layout, FULL, None
    for layout in ('NT', 'TN'):
        for shape in ((128, 4, 16), (8, 128, 16)):
            yield 'init', shape, layout, FULL, None
            yield 'store', shape, layout, FULL, None


def combine(sources, geometry, m, n, k, layout):
    includes = set()
    bodies = []
    for ns, source in zip(('baseline', 'microtile', 'v2', 'v3'), sources, strict=True):
        includes.update(re.findall(r'^#include[^\n]*', source, re.M))
        body = re.sub(r'^#include[^\n]*\n', '', source, flags=re.M)
        entry = re.search(r'extern "C" void profile_(\w+)\(', body)[1]
        for prefix in ('launch_', 'profile_'):
            body = body.replace(prefix + entry + '(', ns + '_' + prefix + 'kernel(')
        bodies.append(f'namespace {ns} {{\n{body}\nusing Input = triton_sycl_float16;\n}}')
    ta, tb = (str(c == 'T').lower() for c in layout)
    return '\n'.join([*sorted(includes), *bodies, f'constexpr int M = {m}, N = {n}, K = {k};',
                      f'constexpr bool TA = {ta}, TB = {tb}, Half = true;', geometry])


def main():
    root = Path(sys.argv[1])
    src = driver(Path(__file__).resolve().parent.parent / 'matmul-microtile/paired_driver.cpp')
    results = []
    suites = {'interactions': contexts, 'mixed': mixed_contexts, 'cross': heldout_contexts,
              'confirm': confirm_contexts}
    for axis, shape, layout, options, physical in suites[root.name]():
        key, marker = AXES[axis]
        name = 'x'.join(map(str, shape)) + '-' + layout + '-' + axis
        dest = root / name
        dest.mkdir(parents=True)
        rows = []
        for active in (False, True):
            opts = options if active else options | {key: 1 if axis == 'unroll' else False}
            rows.append(prepare_case(Path(root.name + '-inputs'), shape, layout, 'f16', axis + str(int(active)),
                                     opts, physical))
        a, b = rows
        assert a['group_span'] == b['group_span'] and a['group_stride'] == b['group_stride']
        programs, variants = [], []
        for index in range(4):
            active, small = index % 2, index // 2
            version = rows[active]['variants'][small]
            if marker:
                assert bool(version['markers'][marker]) == bool(active), name
            else:
                assert (version['lds'][0] > version['lds'][1]) == bool(active), name
            if axis != 'init':
                assert version['small'] == a['variants'][small]['small'], name
            elif not active:
                assert not version['small'], name
            base = Path(root.name + '-inputs') / rows[active]['case']
            for ext in ('memir', 'sycl'):
                data = (base / f'{("base", "small")[small]}.{ext}').read_text()
                (dest / f'v{index}.{ext}').write_text(data)
            programs.append(data)
            variants.append(version)
        assert len(set(programs)) == 2 + sum(v['small'] for v in variants), name
        geom = ''
        if physical:
            header = (base / 'kernel_pair.h').read_text()
            geom = header[header.index('#define LAYOUT_GEOMETRY'):]
        (dest / 'main.cpp').write_text(src)
        (dest / 'kernel_pair.h').write_text(combine(programs, geom, *shape, layout))
        results.append(dict(case=name, axis=axis, marker=marker, options=[a['options'], b['options']],
                            shape=shape, layout=layout, group_stride=a['group_stride'],
                            group_span=a['group_span'], variants=variants))
    (root / 'manifest.json').write_text(json.dumps(results, indent=2) + '\n')


if __name__ == '__main__':
    main()
