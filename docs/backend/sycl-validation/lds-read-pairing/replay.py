"""Verify that saved MEMIR parses and emits the same source in a fresh context."""
import argparse
import hashlib
import json
from pathlib import Path

from triton._C.libtriton import ir, sycl
from triton.backends.sycl.compiler import SYCLBackend


def replay(run, suite):
    rows = json.loads((run / suite / 'manifest.json').read_text())
    counts = dict(sha256_matched=0, paired=0, mismatches=[])
    for row in rows:
        for name, variant in zip(('baseline', 'candidate'), row['variants'], strict=True):
            path = run / suite / row['case'] / f'{name}.memir'
            reference = path.with_suffix('.sycl').read_bytes()
            assert hashlib.sha256(reference).hexdigest() == variant['sha256'], path
            ctx = ir.context()
            ir.load_dialects(ctx)
            sycl.load_dialects(ctx)
            mod = ir.parse_mlir_module(str(path), ctx)
            assert str(mod).count('vector.load') == variant['packed'], path
            observed = SYCLBackend.emit_sycl(mod, {}, None).encode()
            if observed == reference:
                counts['sha256_matched'] += 1
                counts['paired'] += int(variant['packed'] > 0)
            else:
                counts['mismatches'].append(str(path))
    return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run', type=Path)
    args = parser.parse_args()
    results = {suite: replay(args.run, suite)
               for suite in ('pilot', 'extended', 'layouts', 'interactions')}
    print(json.dumps(results, indent=2))
    if any(item['mismatches'] for item in results.values()):
        raise SystemExit(1)


if __name__ == '__main__':
    main()
