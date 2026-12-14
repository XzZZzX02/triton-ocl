"""Lower actual JIT LLVM to gfx906 on login10 and compare the .text bytes."""
import hashlib
import json
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile

assert socket.gethostname().split('.')[0] == 'login10'
for job in sys.argv[1:]:
    folder = Path(job + '-events')
    modules = re.split(r'(?m)(?=^source_filename = )', (folder / 'kernels.ll').read_text())
    result = []
    with tempfile.TemporaryDirectory() as temp:
        for name in ('baseline', 'microtile', 'v2', 'v3'):
            module, = [m for m in modules if re.search(r'^define amdgpu_kernel .*' + name + '_profile_kernel', m, re.M)]
            assert len(re.findall(r'^define amdgpu_kernel', module, re.M)) == 1
            subprocess.run(['llc', '-mtriple=amdgcn-amd-amdhsa', '-mcpu=gfx906', '-O2',
                            '-verify-machineinstrs', '-filetype=obj', '-o', 'code.o', '-'],
                           input=module.encode(), cwd=temp, check=True)
            subprocess.run(['llvm-objcopy', '--dump-section=.text=instructions', 'code.o', 'copy.o'],
                           cwd=temp, check=True)
            data = (Path(temp) / 'instructions').read_bytes()
            assert data
            result.append(dict(name=name, bytes=len(data), sha256=hashlib.sha256(data).hexdigest()))
    Path(job + '-text.json').write_text(json.dumps(result, indent=2) + '\n')
    print(job, result)
    assert [v['sha256'] for v in result[:2]] == [v['sha256'] for v in result[2:]]
