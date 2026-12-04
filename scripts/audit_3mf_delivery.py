"""Read-only static 3MF delivery check; not a slicer or print release."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import posixpath
from urllib.parse import unquote
import xml.etree.ElementTree as ET
from zipfile import BadZipFile, ZipFile

CFG = "Metadata/model_settings.config"
PRODUCTION_PATH = "{http://schemas.microsoft.com/3dmanufacturing/production/2015/06}path"


def attr(parent, key):
    return next(
        (m.get("value") for m in parent.findall("metadata") if m.get("key") == key), None
    )


def target(source, ref):
    ref = unquote(ref)
    if not ref or "\\" in ref or ":" in ref or "?" in ref or "#" in ref:
        raise ValueError(f"unsupported internal target: {ref!r}")
    path = posixpath.normpath(ref.lstrip("/") if ref.startswith("/") else
                             posixpath.join(posixpath.dirname(source), ref))
    if path in {".", ".."} or path.startswith("../"):
        raise ValueError(f"target outside package: {ref!r}")
    return path


def xml(z, name):
    raw = z.read(name)
    if b"<!DOCTYPE" in raw.upper().replace(b"\x00", b""):
        raise ValueError(f"DOCTYPE is not supported: {name}")
    return ET.fromstring(raw)


def signature(e):
    return (e.tag, sorted(e.attrib.items()), (e.text or "").strip(),
            tuple((signature(c), (c.tail or "").strip()) for c in e))


def bmeta(z):
    if CFG not in z.namelist():
        return None, None, {}, []
    settings = xml(z, CFG)
    records, order, plates, instances = {}, [], 0, 0
    for child in settings:
        if child.tag == "plate":
            key = "plate:" + (attr(child, "plater_id") or "")
            plates += 1
            instances += len(child.findall("model_instance"))
        elif child.tag == "object":
            key = "object:" + (child.get("id") or "")
        else:
            key = "other:" + child.tag
        if key.endswith(":") or key in records:
            raise ValueError(f"ambiguous Bambu top-level record: {key}")
        order.append(key)
        records[key] = signature(child)
    records["other:@root"] = (settings.tag, sorted(settings.attrib.items()), (settings.text or "").strip())
    return plates, instances, records, order


def inspect_package(path):
    with ZipFile(path) as z:
        files = [f for f in z.infolist() if not f.is_dir()]
        names = {f.filename for f in files}
        if len(files) != len(names):
            raise ValueError("duplicate ZIP member")
        if len(files) > 10000 or sum(f.file_size for f in files) > 1024**3:
            raise ValueError("package exceeds static check size limit")
        xml(z, "[Content_Types].xml")
        rel = xml(z, "_rels/.rels")
        roots = [target("", x.get("Target", "")) for x in rel
                 if x.get("Type", "").endswith("/3dmodel") and x.get("TargetMode") != "External"]
        if len(roots) != 1:
            raise ValueError("expected one internal root model relationship")
        models = {name: xml(z, name) for name in names if name.lower().endswith(".model")}
        if roots[0] not in models:
            raise ValueError("missing root model")
        objects = {}
        for name, doc in models.items():
            ids = [o.get("id") for o in doc.findall("./{*}resources/{*}object")]
            if not all(ids) or len(ids) != len(set(ids)):
                raise ValueError(f"missing or duplicate object id: {name}")
            objects[name] = set(ids)
        for name, doc in models.items():
            refs = doc.findall("./{*}build/{*}item")
            refs += doc.findall("./{*}resources/{*}object/{*}components/{*}component")
            for e in refs:
                ext = e.get(PRODUCTION_PATH)
                dest = target(name, ext) if ext is not None else name
                if e.get("objectid") not in objects.get(dest, set()):
                    raise ValueError(f"dangling object reference: {name} -> {dest}#{e.get('objectid')}")
        plates, instances, records, order = bmeta(z)
        digests = {}
        for f in files:  # Reading fully also checks member CRC.
            h = hashlib.sha256()
            with z.open(f) as data:
                for block in iter(lambda: data.read(1024 * 1024), b""):
                    h.update(block)
            digests[f.filename] = h.hexdigest()
        return ({"plates": plates, "plate_instances": instances,
                 "build_items": len(models[roots[0]].findall("./{*}build/{*}item")),
                 "zip_members": len(files)}, digests, records, order)


def changed(left, right):
    return sorted(k for k in left.keys() | right.keys() if left.get(k) != right.get(k))


def audit(args):
    values, digests, records, order = inspect_package(args.file)
    errors = []
    result = {"check_scope": "static_only", "metrics": values, "errors": errors,
              "not_verified": ["target_app_reopen", "slicing", "manufacturability", "physical_fit"]}
    for key in ("plates", "plate_instances", "build_items"):
        expected = getattr(args, key)
        if expected is not None and expected != values[key]:
            errors.append(f"{key}: expected {expected}, got {values[key]}")
    if args.root_3mf is not None:
        actual = Counter(p.name for p in args.file.parent.iterdir() if p.is_file() and p.suffix.lower() == ".3mf")
        if actual != Counter(args.root_3mf):
            errors.append(f"root 3MF names differ: {sorted(actual.elements())}")
    if args.before:
        old, old_digests, old_records, old_order = inspect_package(args.before)
        delta = changed(old_digests, digests)
        meta_delta = changed(old_records, records)
        result["baseline_metrics"] = old
        result["changed_members"] = delta
        result["changed_bambu_records"] = meta_delta
        result["bambu_record_order_changed"] = old_order != order
        if args.expect_member is not None and sorted(set(args.expect_member)) != delta:
            errors.append("ZIP member delta differs from declared set")
        if args.expect_record is not None:
            if not old_records or not records:
                errors.append("record comparison requested without Bambu metadata in both packages")
            if sorted(set(args.expect_record)) != meta_delta:
                errors.append("Bambu record delta differs from declared set")
            if old_order != order and not args.allow_record_reorder:
                errors.append("Bambu record order changed")
    result["ok"] = not errors
    return result


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("file", type=Path)
    p.add_argument("--before", type=Path)
    p.add_argument("--plates", type=int)
    p.add_argument("--plate-instances", type=int)
    p.add_argument("--build-items", type=int)
    p.add_argument("--root-3mf", action="append", metavar="NAME")
    p.add_argument("--expect-member", nargs="*", metavar="ZIP_PATH", help="Exact changed-member set; empty means no changes.")
    p.add_argument("--expect-record", nargs="*", metavar="KEY", help="Exact Bambu record delta, e.g. plate:19 object:2700.")
    p.add_argument("--allow-record-reorder", action="store_true")
    args = p.parse_args(argv)
    if not args.before and (args.expect_member is not None or args.expect_record is not None or args.allow_record_reorder):
        p.error("delta expectations require --before")
    try:
        result = audit(args)
    except (OSError, KeyError, RuntimeError, ValueError, ET.ParseError, BadZipFile) as e:
        result = {"check_scope": "static_only", "ok": False, "errors": [str(e)]}
    print(json.dumps(result, ensure_ascii=True, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
