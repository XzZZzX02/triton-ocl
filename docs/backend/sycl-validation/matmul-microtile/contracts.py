"""Check the microtile legality boundary and its pipeline position."""
import argparse
import itertools
import json
from pathlib import Path
import re

from triton._C.libtriton import ir, passes, sycl
from triton.backends.sycl.compiler import SYCLBackend, SYCLOptions
from two_column_contracts import source


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('out', type=Path)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    fixture = args.out / 'microtile.mlir'
    ctx = ir.context()
    ir.load_dialects(ctx)
    sycl.load_dialects(ctx)
    rows = []

    def run(text, order=()):
        fixture.write_text(text)
        mod = ir.parse_mlir_module(str(fixture), ctx)
        pm = ir.pass_manager(ctx)
        for name in order:
            if name == 'tile':
                sycl.passes.memir.matmul_register_tiling(pm, True)
            elif name == 'unroll':
                sycl.passes.memir.ordered_reduction_unroll(pm, 4)
            elif name == 'cse':
                passes.common.add_cse(pm)
            else:
                getattr(sycl.passes.memir, name)(pm)
        pm.run(mod)
        return mod

    def paired(m, n, k, batches, dtype, promote, init):
        head = ['work_distribution'] + (['register_accumulator'] if promote else [])
        head += ['tile', 'cse'] + (['accumulator_init_forwarding'] if init else [])
        tail = ['unroll', 'cse', 'local_memory_reuse', 'two_column_launch_guard',
                'unroll', 'cse', 'fp_contract_guard']
        text = source(m,n,k,dtype=dtype,batches=batches)
        before = str(run(text, head))
        off = run(before, tail)
        on = run(before, ['matmul_microtile'] + tail)
        four = dtype == 'f16' and m >= 8 and n >= 16 and n % 4 == 0 and k >= 16 and m*(n//4)*(batches or 1) >= 64
        active = four and m % 2 == 0
        body = str(on)
        marker = 'sycl.register_tile_rows = 2 : i64'
        assert body.count(marker) == int(active), (before, body)
        for name in ('sycl.accumulator_init_forwarded', 'sycl.ordered_reduction_unroll',
                     'sycl.two_column_launch_guard', 'sycl.register_tile_composed_accumulator'):
            assert str(off).count(name) == body.count(name), (name, body)
        if active:
            assert before != str(run(before, ['matmul_microtile']))
            assert body == str(run(before, ['matmul_microtile'] * 2 + tail)), body
            assert body == str(run(body, ['matmul_microtile'])), body
        else:
            assert body == str(off), body
            if 'sycl.two_column_launch_guard' in body:
                code = SYCLBackend.emit_sycl(on, {}, None)
                assert code == SYCLBackend.emit_sycl(off, {}, None)
                assert code.count('blockX * blockY * blockZ == 64ULL') == 2
        rows.append(dict(shape=[m,n,k], batches=batches, dtype=dtype,
                         promote=promote, init=init, active=active, status='PASS'))

    cases = [(16,16,32,None,'f16'), (8,32,16,None,'f16'),
             (8,16,32,2,'f16'), (16,16,31,None,'f16'),
             (10,28,24,None,'f16'), (17,16,32,None,'f16'),
             (8,16,32,None,'f16'), (8,16,32,1,'f16'),
             (8,8,32,None,'f16'), (16,16,8,None,'f16'),
             (16,16,32,None,'f32')]
    for case, promote, init in itertools.product(cases, (False,True), (False,True)):
        paired(*case, promote, init)

    prefix = ['work_distribution', 'register_accumulator', 'tile', 'cse']
    good = str(run(source(16,16,32), prefix))
    assert 'sycl.register_tile = 4' in good
    assert 'sycl.register_tile_rows' in str(run(good, ['matmul_microtile']))
    wrong = {
        'column_offsets': good.replace('d0 + 4)', 'd0 + 5)', 1),
        'distribution_depth': good.replace('sycl.distribution_depth = 2', 'sycl.distribution_depth = 1'),
        'unrolled_first': str(run(good, ['unroll', 'cse'])),
    }
    # Swap the products used by two different carries without changing the
    # number of operations. A tile marker alone cannot prove a contraction.
    adds = list(re.finditer(r'(?m)(arith\.addf %arg\d+, )(%\d+)( : f32)', good))
    assert len(adds) == 4, good
    first, second = adds[:2]
    # Use an earlier product in the second add so the malformed contraction
    # still obeys SSA dominance.
    wrong['wrong_product'] = good[:second.start(2)] + first[2] + good[second.end(2):]
    for case, text in wrong.items():
        assert text != good, case
        assert str(run(text)) == str(run(text, ['matmul_microtile'])), case
        rows.append(dict(case=case, active=False, status='PASS'))
    assert not SYCLOptions().matmul_microtile
    assert SYCLOptions().hash() != SYCLOptions(matmul_microtile=True).hash()
    rows.append(dict(case='independent_cache_key', status='PASS'))
    (args.out / 'contracts.json').write_text(json.dumps(rows, indent=2) + '\n')
    print(f'{len(rows)} microtile contracts passed')


if __name__ == '__main__':
    main()
