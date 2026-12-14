"""Pair each actually active pass with itself disabled, at both microtiles."""
import argparse
from pathlib import Path
import json
import re

from prepare import fingerprint, pair_header


def read_manifest(directory):
    return {row['case']: row for row in json.loads((directory/'manifest.json').read_text())}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('out', type=Path)
    parser.add_argument('extended', type=Path)
    parser.add_argument('layouts', type=Path)
    args = parser.parse_args()
    contexts = []
    for shape, layout in (('16x32x32','NN'),('16x32x32','TT'),
                          ('32x64x64','NN'),('32x64x64','TT')):
        for name, marker in (('init','sycl.accumulator_init_forwarded'),
                             ('unroll','sycl.ordered_reduction_unroll'),
                             ('staging','sycl.cooperative_load_staging'),
                             ('store','sycl.terminal_store_distribution')):
            case = f'{shape}-{layout}-f16'
            contexts.append((args.extended, f'{case}-no-{name}', f'{case}-full', name, marker))
    contexts.append((args.layouts, 'reuse-off', 'reuse-on', 'reuse', None))
    manifests = {d: read_manifest(d) for d in (args.extended, args.layouts)}
    rows = []
    for directory, off, on, axis, marker in contexts:
        original, optimized = (manifests[directory][name] for name in (off, on))
        for enabled, schedule in enumerate(('baseline', 'microtile')):
            pair = [(directory/name/f'{schedule}.sycl').read_text() for name in (off, on)]
            variants = [row['variants'][enabled] for row in (original, optimized)]
            assert all(fingerprint(src) == stats['source_sha256']
                       for src, stats in zip(pair, variants, strict=True)), (off, schedule)
            if marker:
                assert variants[0]['markers'][marker] == 0 < variants[1]['markers'][marker]
            else:
                assert variants[0]['reused'] == 0 < variants[1]['reused']
                assert variants[0]['lds'][1] > variants[1]['lds'][1]
            m, n, k = original['shape']
            ta, tb = (axis == 'T' for axis in original['layout'])
            geometry = ''
            if 'geometry' in original:
                assert original['geometry'] == optimized['geometry']
                header = (directory/off/'kernel_pair.h').read_text()
                geometry = header[header.index('#define LAYOUT_GEOMETRY'):]
            entry = re.search(r'extern "C" void profile_(\w+)\(', pair[0])[1]
            case = f'{off}-{schedule}'
            target = args.out / case
            target.mkdir(parents=True, exist_ok=True)
            for tag, base in (('baseline', off), ('microtile', on)):
                for ext in ('memir', 'sycl'):
                    (target/f'{tag}.{ext}').write_bytes((directory/base/f'{schedule}.{ext}').read_bytes())
            (target/'kernel_pair.h').write_text(pair_header(pair,m,n,k,ta,tb,True,geometry,entry))
            rows.append(dict(case=case, shape=original['shape'], axis=axis,
                             schedule=schedule, layout=original['layout'],
                             variants=variants, geometry=original.get('geometry'),
                             stages=original.get('stages',1), batches=original.get('batches',1)))
            print(case, flush=True)
    (args.out/'manifest.json').write_text(json.dumps(rows, indent=2) + '\n')


if __name__ == '__main__':
    main()
