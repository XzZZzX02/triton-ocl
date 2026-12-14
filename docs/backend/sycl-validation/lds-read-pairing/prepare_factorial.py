"""Put all four initialization/packing combinations on one queue."""
import argparse
import itertools
import json
from pathlib import Path
import re

from full_stack_ablation import ALL
from prepare_pairing import compile_variants
from prepare import pair_header


def once(text, before, after):
    assert text.count(before) == 1, before
    return text.replace(before, after)


def driver(path):
    text = path.read_text()
    text = once(text, 'sizeof(Input) == sizeof(microtile::Input));',
                'sizeof(Input) == sizeof(microtile::Input) &&\n'
                '                sizeof(Input) == sizeof(v2::Input) &&\n'
                '                sizeof(Input) == sizeof(v3::Input));')
    first = text.index('    if (variant)\n')
    end = text.index('    if (!ns)\n', first)
    variants = ('baseline', 'microtile', 'v2', 'v3')
    arms = [
        f'''      case {i}:
        {ns}::{ns}_profile_kernel(
            &queue, grid, 1, 1, x, y, z,
            reinterpret_cast<{ns}::Input *>(devA.get()),
            reinterpret_cast<{ns}::Input *>(devB.get()), devC.get(), m, n, k,
            &ns);
        break;\n'''
        for i, ns in enumerate(variants)
    ]
    text = text[:first] + '    switch (variant) {\n' + ''.join(arms) + '    }\n' + text[end:]
    text = once(text, 'for (int i = 0; i < 2; ++i) {', 'for (int i = 0; i < 4; ++i) {')
    text = once(text, 'i ^ ((round + int(flip)) % 2)', '(i + round + int(flip) * 2) % 4')
    text = once(text, 'std::array<std::vector<uint64_t>, 2>', 'std::array<std::vector<uint64_t>, 4>')
    text = once(text, 'j < 2;', 'j < 4;')
    text = once(text, 'int variant = j ^ ((i + 16 + round + int(flip)) % 2);',
                '''constexpr std::array<int, 4> order{0, 1, 3, 2};
        int variant = (order[j] + i + 16 + round + int(flip) * 2) % 4;''')
    return once(text, 'variant < 2;', 'variant < 4;')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run', type=Path)
    args = parser.parse_args()
    tag = 'sycl.accumulator_init_forwarded'
    run = args.run
    root = run / 'factorial'
    prepared = root / 'generated'
    full = ALL | dict(matmul_microtile=True)
    src = driver(Path(__file__).resolve().parent.parent / 'matmul-microtile/paired_driver.cpp')
    rows = []
    for shape, layout in itertools.product(((16, 32, 32), (16, 32, 64), (32, 64, 64)), ('NN', 'TT')):
        case = 'x'.join(map(str, shape)) + '-' + layout
        dest = root / 'cases' / case
        dest.mkdir(parents=True)
        if shape == (16,32,64):
            pairs = [
                run/'extended'/f'{case}-f16-{plan}'
                for plan in ('no-init','micro')
            ]
        else:
            pairs = []
            for forward in (False, True):
                name=f'{case}-init{int(forward)}'
                compile_variants(prepared, name, shape, layout, 'f16',
                                 full | dict(accumulator_init_forwarding=forward), 4)
                pairs.append(prepared/name)
        sources=[]
        variants=[]
        for packing, forward in itertools.product((False, True), repeat=2):
            tag_file = 'candidate' if packing else 'baseline'
            src_path = pairs[forward]/f'{tag_file}.sycl'
            memir = src_path.with_suffix('.memir').read_text()
            assert bool(memir.count('vector.load')) == packing
            assert bool(memir.count(tag)) == forward
            program = src_path.read_text()
            variant = f'i{int(forward)}-p{int(packing)}'
            (dest/f'{variant}.sycl').write_text(program)
            (dest/f'{variant}.memir').write_text(memir)
            variants.append(dict(initializer=int(forward), packing=int(packing)))
            sources.append(program)
        ta, tb = (v == 'T' for v in layout)
        entry = re.search(r'extern "C" void profile_(\w+)\(', sources[0])[1]
        geom = (pair_header(sources[:2], *shape, ta, tb, True, entry=entry)
                .rsplit('constexpr int M = ', 1))
        more = pair_header(sources[2:], *shape, ta, tb, True, entry=entry)
        more = more.rsplit('constexpr int M = ', 1)[0]
        more = re.sub(r'^#include[^\n]*\n', '', more, flags=re.M)
        for old, new in (('baseline','v2'), ('microtile','v3')):
            more = more.replace('namespace '+old+' {', 'namespace '+new+' {')
            more = more.replace(old+'_launch_kernel', new+'_launch_kernel')
            more = more.replace(old+'_profile_kernel', new+'_profile_kernel')
        header = geom[0] + more + 'constexpr int M = ' + geom[1]
        (dest/'kernel_pair.h').write_text(header)
        (dest/'main.cpp').write_text(src)
        rows.append(dict(case=case, shape=shape, layout=layout, variants=variants))
    (root/'manifest.json').write_text(json.dumps(rows, indent=2) + '\n')


if __name__ == '__main__':
    main()
