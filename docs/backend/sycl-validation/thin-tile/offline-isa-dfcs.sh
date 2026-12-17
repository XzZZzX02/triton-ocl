#!/usr/bin/env bash
set -eo pipefail
test "$(hostname -s)" = login10
source /public/home/dtune/zzx/triton/env.sh
unset LD_PRELOAD
cd "$1"
job=$2
out=$job-offline
mkdir -p "$out"
llc --version > "$out/llc-version.txt"
python3 - "$job" <<'PY'
from pathlib import Path
import re
import sys

job = sys.argv[1]
files = sorted(Path(job + '-events').glob('*.ll'))
assert len(files) in (2, 4, 8)
variants = [('baseline', 'base'), ('microtile', 'thin')]
if len(files) == 2:
    variants += [('v2', 'v2'), ('v3', 'v3')]
for path in files:
    modules = re.split(r'(?m)(?=^source_filename = )', path.read_text())
    for label, variant in variants:
        matches = [m for m in modules if re.search(r'^define amdgpu_kernel .*' + label + '_profile_kernel', m, re.M)]
        assert len(matches) == 1 and len(re.findall(r'^define amdgpu_kernel', matches[0], re.M)) == 1
        (Path(job + '-offline') / f'{path.stem}-{variant}.ll').write_text(matches[0])
PY
for ir in "$out"/*.ll; do
  llc -mtriple=amdgcn-amd-amdhsa -mcpu=gfx906 -O2 -verify-machineinstrs "$ir" -o "${ir%.ll}.s"
done
python3 - "$out" <<'PY' | tee "$out/summary.json"
import json
from pathlib import Path
import re
import sys

result = {}
for path in sorted(Path(sys.argv[1]).glob('*.s')):
    asm = path.read_text()
    counts = {item: int(re.search(r'\.amdhsa_' + item + r'\s+(\d+)', asm)[1])
              for item in ('next_free_vgpr', 'next_free_sgpr', 'private_segment_fixed_size')}
    for opcode in ('s_barrier', 's_cbranch', 'ds_read', 'ds_read_u16', 'v_cvt', 'global_store', 'v_mfma'):
        counts[opcode] = len(re.findall(r'^\s+' + opcode, asm, re.M))
    assert not counts['v_mfma'] and not counts['private_segment_fixed_size']
    result[path.stem] = counts
assert len(result) in (8, 16)
print(json.dumps(result, indent=2))
PY
