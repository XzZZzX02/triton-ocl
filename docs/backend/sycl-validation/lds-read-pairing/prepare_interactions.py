"""Compare each existing optimization at both LDS pairing settings."""
import argparse
import json
from pathlib import Path
import re

from prepare import fingerprint, pair_header


def contexts():
    tile = '16x32x32-{layout}-f16-'
    for layout in ('NN', 'NT', 'TN', 'TT'):
        p = tile.format(layout=layout)
        yield 'pilot', p + 'tile', p + 'micro', 'microtile', 'sycl.register_tile_rows'
    p = tile.format(layout='NN')
    yield 'pilot', p + 'no-unroll', p + 'micro', 'unroll', 'sycl.ordered_reduction_unroll'
    for layout in ('NN', 'TT'):
        p = f'16x32x64-{layout}-f16-'
        for axis, marker in (
            ('staging', 'sycl.cooperative_load_staging'),
            ('store', 'sycl.terminal_store_distribution'),
            ('init', 'sycl.accumulator_init_forwarded'),
        ):
            yield 'extended', p + 'no-' + axis, p + 'micro', axis, marker
    yield 'layouts', 'reuse-off', 'reuse-on', 'reuse', None


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('out', type=Path)
    a = p.parse_args()
    manifests = {
        suite: {r['case']: r for r in json.loads((Path(suite)/'manifest.json').read_text())}
        for suite in ('pilot', 'extended', 'layouts')
    }
    rows = []
    for suite, disabled, enabled, axis, marker in contexts():
        a0, a1 = (manifests[suite][key] for key in (disabled, enabled))
        assert a0['shape'] == a1['shape'] and a0['layout'] == a1['layout']
        geom = ''
        if suite == 'layouts':
            header = (Path(suite)/disabled/'kernel_pair.h').read_text()
            geom = header[header.index('#define LAYOUT_GEOMETRY'):]
            other_header = (Path(suite)/enabled/'kernel_pair.h').read_text()
            assert other_header.endswith(geom), (disabled, enabled)
        for flag, mode in enumerate(('baseline', 'candidate')):
            before, after = (entry['variants'][flag] for entry in (a0, a1))
            if marker:
                assert before['markers'][marker] == 0 < after['markers'][marker], axis
            else:
                assert before['lds'][1] > after['lds'][1], (before, after)
            if flag:
                assert after['packed'] and (bool(before['packed']) == (axis != 'unroll'))
            case = f'{disabled}-{axis}-packing{flag}'
            dest = a.out/case
            dest.mkdir(parents=True)
            sources = []
            for tag, context, row in zip(('baseline','candidate'), (disabled,enabled),
                                          (before,after), strict=True):
                for ext in ('sycl','memir'):
                    data = (Path(suite)/context/f'{mode}.{ext}').read_bytes()
                    (dest/f'{tag}.{ext}').write_bytes(data)
                    if ext == 'sycl':
                        assert fingerprint(data.decode()) == row['sha256']
                        sources.append(data.decode())
            assert sources[0] != sources[1], case
            entry = re.search(r'extern "C" void profile_(\w+)\(', sources[0])[1]
            ta, tb = (c.upper() == 'T' for c in a0['layout'])
            (dest/'kernel_pair.h').write_text(pair_header(sources, *a0['shape'], ta, tb,
                                                        True, geom, entry=entry))
            rows.append(dict(case=case, shape=a0['shape'], layout=a0['layout'],
                             axis=axis, packing=flag, batches=a0['batches'],
                             stages=a0['stages'], variants=[before,after]))
            print(case, flush=True)
    (a.out/'manifest.json').write_text(json.dumps(rows, indent=2) + '\n')


if __name__ == '__main__':
    main()
