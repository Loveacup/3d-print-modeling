from contextlib import redirect_stdout
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
import warnings
from zipfile import ZipFile, ZIP_STORED

spec = importlib.util.spec_from_file_location("gate", Path(__file__).parents[1] / "audit_3mf_delivery.py")
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)

MODEL = '<model xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02"><resources><object id="1"/></resources><build><item objectid="{id}"/></build></model>'
REL = '<Relationships><Relationship Type="https://sample/3dmodel" Target="/3D/model.model"/></Relationships>'
META = '<config><object id="1"><metadata key="name" value="{name}"/></object><plate><metadata key="plater_id" value="1"/><model_instance/></plate></config>'


class GateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def make(self, name="export.3mf", label="a", ref="1", duplicate=False, extra=False):
        p = self.root / name
        with ZipFile(p, "w", compression=ZIP_STORED) as z:
            z.writestr("_rels/.rels", REL)
            z.writestr("[Content_Types].xml", "<Types/>")
            z.writestr("3D/model.model", MODEL.format(id=ref))
            z.writestr(gate.CFG, META.format(name=label))
            if extra:
                z.writestr("notes.txt", "unexpected")
            if duplicate:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore", UserWarning)
                    z.writestr("3D/model.model", MODEL.format(id=ref))
        return p

    def call(self, p, *a):
        out = io.StringIO()
        with redirect_stdout(out):
            code = gate.main([str(p), *map(str, a)])
        return code, json.loads(out.getvalue())

    def test_happy_path_and_no_write(self):
        p = self.make()
        before = p.read_bytes()
        code, j = self.call(p, "--plates", 1, "--plate-instances", 1, "--build-items", 1,
                            "--root-3mf", p.name)
        self.assertEqual(code, 0)
        self.assertEqual(j["check_scope"], "static_only")
        self.assertIn("physical_fit", j["not_verified"])
        self.assertEqual(p.read_bytes(), before)

    def test_wrong_reference(self):
        code, j = self.call(self.make(ref="7"))
        self.assertEqual(code, 1)
        self.assertIn("dangling object reference", j["errors"][0])

    def test_duplicate_member(self):
        code, j = self.call(self.make(duplicate=True))
        self.assertEqual(code, 1)
        self.assertIn("duplicate ZIP member", j["errors"][0])

    def test_crc_corruption(self):
        p = self.make(extra=True)
        blob = p.read_bytes()
        p.write_bytes(blob.replace(b"unexpected", b"incorrect!", 1))
        code, j = self.call(p)
        self.assertEqual(code, 1)
        self.assertIn("CRC", j["errors"][0])

    def test_unexpected_root_candidate_and_count(self):
        self.make("extra.3mf")
        p = self.make()
        code, j = self.call(p, "--root-3mf", p.name, "--plates", 2)
        self.assertEqual(code, 1)
        self.assertEqual(len(j["errors"]), 2)

    def test_declared_exact_delta(self):
        old = self.make("old.3mf")
        curr = self.make(label="b")
        code, j = self.call(curr, "--before", old, "--expect-member", gate.CFG,
                            "--expect-record", "object:1")
        self.assertEqual(code, 0)
        self.assertEqual(j["changed_bambu_records"], ["object:1"])

    def test_wrong_scope_rejected(self):
        old = self.make("old.3mf")
        curr = self.make(label="b", extra=True)
        code, j = self.call(curr, "--before", old, "--expect-member", gate.CFG,
                            "--expect-record", "plate:1")
        self.assertEqual(code, 1)
        self.assertIn("notes.txt", j["changed_members"])
        self.assertEqual(len(j["errors"]), 2)

    def test_expected_no_changes(self):
        old = self.make("old.3mf")
        p = self.make()
        self.assertEqual(self.call(p, "--before", old, "--expect-member", "--expect-record")[0], 0)

    def test_relative_external_model_target(self):
        p = self.root / "linked.3mf"
        m = MODEL.format(id=1).replace('xmlns="', 'xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06" xmlns="', 1)
        m = m.replace('<object id="1"/>', '<object id="1"><components><component p:path="Objects/child.model" objectid="1"/></components></object>')
        with ZipFile(p, "w") as z:
            z.writestr("_rels/.rels", REL)
            z.writestr("[Content_Types].xml", "<Types/>")
            z.writestr("3D/model.model", m)
            z.writestr("3D/Objects/child.model", MODEL.format(id=1))
        self.assertEqual(self.call(p)[0], 0)


if __name__ == "__main__":
    unittest.main()
