#!/usr/bin/env bash
# Run on the dfcs login node after the measurement job.
set -eo pipefail
test "$(hostname -s)" = login10
base=/public/home/dtune/zzx/triton
run=$1
job=$2
source "$base/env.sh"
unset LD_PRELOAD
cd "$run"
out=$job-offline
mkdir -p "$out"
llc --version > "$out/llc-version.txt"
python3 - "$job" <<'PY'
from pathlib import Path
import re,sys
job=sys.argv[1]
out=Path(job+'-offline')
for kind in ('cast','transpose'):
    tir=(Path(job+'-events')/(kind+'.ll')).read_text()
    modules=re.split(r'(?m)(?=^source_filename = )', tir)
    for label, variant in [('baseline','baseline'),('microtile','candidate')]:
        matches=[m for m in modules if re.search(r'^define amdgpu_kernel .*'+label+r'_profile_kernel', m, re.M)]
        assert len(matches)==1 and len(re.findall(r'^define amdgpu_kernel',matches[0],re.M))==1, (kind,label)
        (out/f'{kind}-{variant}.ll').write_text(matches[0])
PY
for ir in "$out"/*.ll; do
  llc -mtriple=amdgcn-amd-amdhsa -mcpu=gfx906 -O2 -verify-machineinstrs "$ir" -o "${ir%.ll}.s"
done
python3 - "$out" <<'PY' > "$out/summary.txt"
from pathlib import Path
import re,sys
for p in sorted(Path(sys.argv[1]).glob('*.s')):
    s = p.read_text()
    ll = p.with_suffix('.ll').read_text()
    stats={item:int(re.search(r'\.'+item+r'\s+(\d+)', s)[1])
           for item in ('amdhsa_next_free_vgpr','amdhsa_next_free_sgpr','amdhsa_private_segment_fixed_size')}
    stats['ocml_ldexp_calls'] = len(re.findall(r'\bcall float @__ocml_ldexp_f32\(', ll))
    stats['lds_reads'] = len(re.findall(r'^\s+ds_read', s, re.M))
    stats['mfma'] = len(re.findall(r'^\s+v_mfma', s, re.M))
    print(p.stem,stats)
PY
cat "$out/summary.txt"
