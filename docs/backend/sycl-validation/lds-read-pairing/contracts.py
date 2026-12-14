"""Exercise LDS pairing and reject invalid address/control-flow proofs."""
import argparse
import json
from pathlib import Path

from triton._C.libtriton import ir, passes, sycl
from triton.backends.sycl.compiler import SYCLBackend, SYCLOptions
from two_column_contracts import source as dot


def fixture(width=32, upper=32, rows=8, offset=0, delta=1, extra_body='',
            extra_phase='', copy_view='', out_of_order=False, external=False,
            memory_space='', allocation_attrs='', load_attrs='', loop_tags=None):
    type_ = f'memref<8x{width}xf16{memory_space}>'
    lo = '%r' if offset == 0 else '%row'
    row = f'%row = affine.apply affine_map<(d0) -> (d0 + {offset})>(%r)' if offset else ''
    arg = f'%a: {type_}' if external else ''
    alloc = f'%a = memref.alloc() {allocation_attrs} : {type_}' if not external else ''
    a = f'%a0 = memref.load %a[{lo}, %k] {load_attrs} : {type_}'
    b = f'%a1 = memref.load %a[{lo}, %next] : {type_}'
    loads = f"{b}\n{a}" if out_of_order else f"{a}\n{b}"
    if loop_tags is None:
        loop_tags = ('sycl.thread_private, sycl.register_accumulator, '
                     'sycl.ordered_reduction_unroll = 2 : i64')
    return f'''module {{
      func.func @pairs({arg}) {{
        {alloc}
        {copy_view}
        %zero = arith.constant 0.0 : f32
        %lb = arith.constant 0 : index
        %ub = arith.constant {upper} : index
        %step = arith.constant 2 : index
        %d = arith.constant {delta} : index
        affine.for %r = 0 to {rows} {{
          {row}
          %sum = scf.for %k = %lb to %ub step %step iter_args(%c = %zero) -> f32 {{
            %next = arith.addi %k, %d : index
            {loads}
            {extra_body}
            %x = arith.extf %a0 : f16 to f32
            %y = arith.extf %a1 : f16 to f32
            %s0 = arith.addf %c, %x : f32
            %s1 = arith.addf %s0, %y : f32
            scf.yield %s1 : f32
          }} {{{loop_tags}}}
          {extra_phase}
        }} {{sycl.distribute, sycl.distribution_depth = 1 : i64, sycl.parallel}}
        return
      }}
    }}'''


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('out', type=Path)
    a = p.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    file = a.out / 'fixture.mlir'
    ctx = ir.context()
    ir.load_dialects(ctx)
    sycl.load_dialects(ctx)
    rows = []

    def run(text, *schedule):
        file.write_text(text)
        module = ir.parse_mlir_module(str(file), ctx)
        pm = ir.pass_manager(ctx)
        for item in schedule:
            if isinstance(item, int):
                sycl.passes.memir.ordered_reduction_unroll(pm, item)
            elif item == 'cse':
                passes.common.add_cse(pm)
            else:
                getattr(sycl.passes.memir, item)(pm)
        pm.run(module)
        return module

    def check(case, text, count, translate=True):
        off = run(text)
        on = run(text, 'lds_read_pairing')
        output = str(on)
        assert output.count('vector.load') == count, (case, output)
        assert output.count('vector.extract') == 2 * count, case
        if count:
            assert output == str(run(output, 'lds_read_pairing')), case
            assert output.count('memref.load') + 2 * count == str(off).count('memref.load'), case
            for op in ('arith.addf', 'arith.mulf', 'arith.extf', 'scf.yield', 'sycl.distribute'):
                assert output.count(op) == str(off).count(op), case
        else:
            assert output == str(off), case
        if translate:
            before = SYCLBackend.emit_sycl(off, {}, None)
            after = SYCLBackend.emit_sycl(on, {}, None)
            assert (after == before) == (count == 0), case
            assert after.count('= triton_sycl_read_half_pair(') == count, case
        rows.append(dict(case=case, pairs=count, status='PASS'))

    check('adjacent', fixture(), 1)
    check('row_offset', fixture(rows=4, offset=4), 1)
    check('odd_row_width', fixture(width=33), 0)
    check('odd_k', fixture(upper=31), 0)
    check('too_short', fixture(upper=2), 0)
    check('too_wide', fixture(upper=34), 0)
    check('row_overrun', fixture(rows=5, offset=4), 0)
    check('gap', fixture(delta=2), 0)
    check('swapped', fixture(out_of_order=True), 0)
    check('stale_unroll_tag', fixture(loop_tags='sycl.thread_private, sycl.register_accumulator, '
                                    'sycl.ordered_reduction_unroll = 4 : i64'), 0)
    check('undistributed', fixture().replace('sycl.distribute, ', ''), 0)
    check('external', fixture(external=True), 0, translate=False)
    check('different_space', fixture(memory_space=', 5'), 0, translate=False)
    check('private', fixture(allocation_attrs='{sycl.thread_private}'), 0)
    check('volatile_bits', fixture(load_attrs='{sycl.scalar_half_bits}'), 0)
    check('barrier_in_body', fixture(extra_body='gpu.barrier'), 0)
    check('write_in_body', fixture(extra_body='memref.store %a0, %a[%r, %k] : memref<8x32xf16>'), 0)
    check('write_in_peer_iteration', fixture(extra_phase='memref.store %peer, %a[%r, %lb] : memref<8x32xf16>')
          .replace('affine.for %r', '%peer = arith.constant 0.0 : f16\n affine.for %r'), 0)
    check('escaping_view', fixture(copy_view='%view = memref.cast %a : memref<8x32xf16> to memref<?x32xf16>'),
          0, translate=False)
    for factor in (2,4,8):
        for tile, micro in ((False,False),(True,False),(True,True)):
            for batches in (None, 2):
                for dtype in ('f16','f32'):
                    order = ['work_distribution', 'register_accumulator']
                    if tile:
                        order += ['matmul_register_tiling', 'cse']
                    if micro:
                        order += ['matmul_microtile']
                    order += [factor, 'cse', 'local_memory_reuse', 'fp_contract_guard']
                    transformed = str(run(dot(16,32,32,dtype=dtype,batches=batches), *order))
                    count = (factor if micro else factor//2) if dtype == 'f16' else 0
                    check(f'dot-{factor}-{tile}-{micro}-{batches}-{dtype}', transformed, count)
    assert not SYCLOptions().lds_read_pairing
    assert SYCLOptions().hash() != SYCLOptions(lds_read_pairing=True).hash()
    (a.out/'contracts.json').write_text(json.dumps(rows, indent=2) + '\n')
    print(f'{len(rows)} LDS pairing IR contracts passed')


if __name__ == '__main__':
    main()
