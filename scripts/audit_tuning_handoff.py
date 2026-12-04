"""Fail-closed static handoff for a process-only Bambu tuner candidate."""
import argparse
import hashlib
import json
from pathlib import Path
import re
from zipfile import BadZipFile, ZipFile

CFG = "Metadata/project_settings.config"
DECL = "different_settings_to_system"
STALE = re.compile(r"Metadata/(?:plate_\d+\.gcode(?:\.md5)?|slice_info\.config)", re.I)
MAX_BYTES = 512 * 1024 * 1024


def unique_pairs(pairs):
    result = {}
    for key, val in pairs:
        if key in result:
            raise ValueError(f"duplicate setting key: {key}")
        result[key] = val
    return result


def inspect(path):
    with ZipFile(path) as z:
        files = [i for i in z.infolist() if not i.is_dir()]
        if len(files) > 10000 or sum(i.file_size for i in files) > MAX_BYTES:
            raise ValueError("archive exceeds static check limits")
        names = [i.filename for i in files]
        if len(names) != len({n.casefold() for n in names}):
            raise ValueError("duplicate or case-colliding package member")
        if CFG not in names:
            raise ValueError("not an editable Bambu project: missing project settings")
        if z.getinfo(CFG).file_size > 8 * 1024 * 1024:
            raise ValueError("project settings exceed static check limits")
        settings = json.loads(z.read(CFG), object_pairs_hook=unique_pairs)
        if not isinstance(settings, dict):
            raise ValueError("project settings must be an object")
        hashes = {}
        for item in files:
            h = hashlib.sha256()
            with z.open(item) as stream:
                for block in iter(lambda: stream.read(1048576), b""):
                    h.update(block)
            hashes[item.filename] = h.hexdigest()
    return settings, hashes


def audit(before, after, allowed):
    a, ah = inspect(before)
    b, bh = inspect(after)
    sentinel = object()
    keys = {k for k in a.keys() | b.keys() if a.get(k, sentinel) != b.get(k, sentinel)}
    errors = []
    if before.resolve() == after.resolve():
        errors.append("candidate path equals baseline")
    if DECL in allowed:
        errors.append("override declaration cannot be excepted by allow-list")
    unsupported = keys - allowed - {DECL}
    missing = allowed - (keys - {DECL})
    if unsupported or missing:
        errors.append("settings delta is not the approved exact set")
    for k in sorted(allowed):
        if k not in a or k not in b:
            errors.append(f"approved process key must exist on both sides: {k}")
    x, y = a.get(DECL), b.get(DECL)
    if not all(isinstance(v, list) and len(v) == 3 and all(isinstance(i, str) for i in v) for v in (x, y)):
        errors.append("unsupported override declaration layout")
    else:
        split = lambda v: set(v.split(";")) - {""}
        ax, bx = split(x[0]), split(y[0])
        if x[1:] != y[1:] or ax - bx or (bx - ax) - allowed or not allowed <= bx:
            errors.append("override declarations change outside approved process keys")
    changed = {n for n in ah.keys() | bh.keys() if ah.get(n) != bh.get(n)}
    unexpected = changed - {CFG} - {n for n in ah.keys() - bh.keys() if STALE.fullmatch(n)}
    if unexpected:
        errors.append("package delta contains unexpected member changes")
    if any(STALE.fullmatch(n) for n in bh):
        errors.append("candidate retains stale sliced data")
    return {"ok": not errors, "scope": "process_only_static_handoff", "settings_delta": sorted(keys),
            "unapproved_settings": sorted(unsupported), "missing_expected_changes": sorted(missing),
            "member_delta": sorted(changed), "unexpected_members": sorted(unexpected),
            "errors": errors, "not_verified": ["target_app_reopen", "reslice", "physical_print"]}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("baseline", type=Path)
    p.add_argument("candidate", type=Path)
    p.add_argument("--expect-key", required=True, action="append")
    args = p.parse_args()
    try:
        report = audit(args.baseline, args.candidate, set(args.expect_key))
    except (OSError, ValueError, KeyError, BadZipFile, RuntimeError) as e:
        report = {"ok": False, "errors": [str(e)], "scope": "process_only_static_handoff"}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
