"""Check paired dfcs output coverage, source provenance and timing."""
import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path
from statistics import median


def checksums(path):
    pairs = [line.split("  ", 1) for line in path.read_text().splitlines()]
    result = {name: digest for digest, name in pairs}
    assert len(result) == len(pairs), path
    return result


def verify(root, hashes):
    for name, digest in hashes.items():
        assert hashlib.sha256((root / name).read_bytes()).hexdigest() == digest, name


def launches(block, stress):
    grid = 65536 // block
    yield grid, (4, 4, 3), "full", 5, 63
    yield grid, (64, 1, 1), "full", 5, 63
    yield grid, (128, 1, 1), "full", 5, 63
    yield grid, (256, 1, 1), "full", 5, 63
    if stress:
        yield grid * 8, (64, 1, 1), "full", 5, 63
    yield 3, (4, 4, 4), "tail", 1, 0
    yield 3, (1, 1, 1), "unit", 1, 0
    yield 3, (3, 5, 1), "empty", 1, 0


def summary(contexts):
    medians = [row["median_ratio"] for row in contexts]
    return dict(contexts=len(medians), faster=sum(x < 1 for x in medians),
                equal=sum(x == 1 for x in medians), slower=sum(x > 1 for x in medians),
                min_ratio=min(medians), median_ratio=median(medians), max_ratio=max(medians))


def audit_job(root, suite, job, count, flip):
    root /= job
    accounting = (root / f"{job}.accounting.txt").read_text().strip().split("|")
    assert accounting[:3] == [job, "COMPLETED", "0:0"], accounting
    log = (root / f"{job}.log").read_text()
    assert "gfx906:" in log and "COUNT=1" in log and "Mismatch at" not in log

    manifests = list(root.glob("SHA256SUMS-*"))
    assert manifests
    for manifest in manifests:
        verify(root, checksums(manifest))
    sources = checksums(root / suite / "sources.sha256")
    binaries = checksums(root / suite / "binaries.sha256")
    metadata = {name: sources[name] for name in (f"{suite}/manifest.json", f"{suite}/contracts.json")}
    verify(root, metadata)
    contracts = json.loads((root / suite / "contracts.json").read_text())
    rows = json.loads((root / suite / "manifest.json").read_text())
    assert len(rows) == count
    assert len(contracts) == 46 and all(row["status"] == "PASS" for row in contracts)
    expected_dots = {(layout, tile, factor) for layout in ("NN", "NT", "TN", "TT")
                     for tile in (0, 1, 2) for factor in (1, 4)}
    assert {(r["layout"], r["tile"], r["factor"]) for r in contracts
            if r["case"] == "dot_fallback"} == expected_dots
    assert binaries.keys() == {f"{suite}/{row['case']}/run" for row in rows}

    event_dir = root / f"{job}-events"
    event_hashes = checksums(root / f"{job}-events.sha256")
    verify(root, event_hashes)
    found = set()
    groups = defaultdict(list)
    checks = events = 0
    for row in rows:
        case, axis = row["case"], row["axis"]
        before, after = row["variants"]
        assert len(before["flags"]) == len(after["flags"]) == 3
        assert [i for i, (a, b) in enumerate(zip(before["flags"], after["flags"])) if a != b] == [
            ("widen", "staging", "store").index(axis)
        ]
        for label, variant in zip(("baseline", "candidate"), row["variants"], strict=True):
            path = f"{suite}/{case}/{label}.sycl"
            assert sources[path] == variant["source_sha256"], case
            if (root / path).exists():
                verify(root, {path: sources[path]})
            marks = variant["markers"]
            assert marks["widen"] == int(bool(variant["flags"][0] and marks["staging"] and marks["store"])), case
        assert before["markers"][axis] == 0
        active = after["markers"][axis] > 0
        assert (after["source_sha256"] != before["source_sha256"]) == active, case
        if axis == "widen":
            for other in ("staging", "store"):
                assert after["markers"][other] == before["markers"][other]
            if not active:
                assert sources[f"{suite}/{case}/baseline.memir"] == sources[f"{suite}/{case}/candidate.memir"], case
            key = "widen" if active else "widen/fallback"
        else:
            assert active and before["markers"]["widen"] == 0
            assert after["markers"]["widen"] == int(row["context"][1])
            key = f"{axis}/{row['context']}"
        m, n = row["tile"]
        for grid, local, bounds, rounds, samples in launches(m * n, axis == "widen" and row["context"] == "full"):
            local_name = "x".join(map(str, local))
            path = event_dir / f"{case}-g{grid}-{local_name}-{bounds}.jsonl"
            found.add(str(path.relative_to(root)))
            pair = [json.loads(line) for line in path.read_text().splitlines()]
            assert len(pair) == 2 * rounds, path
            elements = grid * m * n
            checked = elements * abs(row["output_stride"]) + 7
            encodings = {"full": elements, "tail": elements - 3, "unit": 1, "empty": 0}[bounds]
            if row["input_stride"] == 0:
                encodings = int(encodings > 0)
            encodings = min(65536, encodings)
            for i, result in enumerate(pair):
                assert (result["round"], result["enabled"]) == divmod(i, 2), path
                assert result["first"] == ((i // 2 + flip) & 1), path
                assert result["grid"] == grid and tuple(result["local"]) == local, path
                assert result["bounds"] == bounds, path
                assert result["elements_checked"] == checked and result["encodings_checked"] == encodings, path
                times = result["samples_ns"]
                assert len(times) == samples and all(type(t) is int and t > 0 for t in times), path
                checks += checked
                events += samples
            if not samples:
                continue
            ratios = [median(b["samples_ns"]) / median(a["samples_ns"])
                      for a, b in zip(pair[::2], pair[1::2], strict=True)]
            groups[key].append(dict(case=case, grid=grid, local=list(local), ratios=ratios, median_ratio=median(ratios)))
    assert found == set(event_hashes) == {str(p.relative_to(root)) for p in event_dir.glob("*.jsonl")}
    return dict(job=job, suite=suite, node=accounting[4], initial_pair_order=flip, pairs=len(rows),
                launches=len(found), comparisons=checks, timed_events=events,
                summaries={k: summary(v) for k, v in groups.items()}, timings=dict(groups))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path, help="Parent of the directories named by job ID")
    p.add_argument("runs", nargs="+", help="Each run: SUITE:JOB:PAIRS:FLIP")
    a = p.parse_args()
    jobs = []
    for item in a.runs:
        suite, job, count, flip = item.split(":")
        jobs.append(audit_job(a.root, suite, job, int(count), int(flip)))
    print(json.dumps(jobs, indent=2))


if __name__ == "__main__":
    main()
