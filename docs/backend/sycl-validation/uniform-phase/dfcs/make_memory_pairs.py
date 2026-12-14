import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil

parser = argparse.ArgumentParser()
parser.add_argument("sources", type=Path)
parser.add_argument("output", type=Path)
parser.add_argument("driver", type=Path)
parser.add_argument("--all", action="store_true")
parser.add_argument("--plans", nargs="+")
args = parser.parse_args()

manifest = []
for record in sorted(args.sources.glob("*.json")):
    rows = json.loads(record.read_text())
    for off, on in zip(rows[::2], rows[1::2], strict=True):
        assert off["plan"] == on["plan"] and not off["enabled"] and on["enabled"]
        kind, plan = off["kind"], off["plan"]
        if args.plans and plan not in args.plans:
            continue
        if not args.all and not on["selected"]:
            continue
        entry = args.output / f"{kind}-{plan}"
        entry.mkdir(parents=True, exist_ok=True)
        includes = set()
        sources = []
        for cfg, namespace, suffix in ((off, "baseline", "original"), (on, "candidate", "specialized")):
            path = args.sources / kind / f"{plan}-enabled{cfg['enabled']}.sycl"
            source = path.read_text()
            assert hashlib.sha256(source.encode()).hexdigest() == cfg["source_sha256"]
            includes.update(re.findall(r"(?m)^#include[^\n]*", source))
            renamed = source.replace("launch_uniform_memory(", f"launch_{suffix}(")
            renamed = renamed.replace("profile_uniform_memory(", f"profile_{suffix}(")
            assert f"profile_{suffix}(" in renamed, path
            body = re.sub(r"(?m)^#include[^\n]*\n", "", renamed)
            sources.append(f"namespace {namespace} {{\n{body}\n}}")
        (entry / "kernel_pair.h").write_text("\n".join([*sorted(includes), *sources]) + "\n")
        shutil.copy(args.driver, entry / "main.cpp")
        manifest.append(dict(directory=entry.name, baseline=off, candidate=on))
if not manifest:
    raise ValueError("No benchmark pairs")
(args.output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
