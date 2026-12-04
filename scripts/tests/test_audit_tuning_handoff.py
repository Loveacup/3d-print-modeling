import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from zipfile import ZipFile

spec = importlib.util.spec_from_file_location(
    "handoff", Path(__file__).parents[1] / "audit_tuning_handoff.py"
)
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)


class HandoffTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.baseline = self.root / "base.3mf"
        self.settings = {"enable_support": "0", "layer_height": "0.20",
                         "filament_type": ["PLA"], gate.DECL: ["", "", ""]}
        self.write(self.baseline, self.settings, stale=True)
        self.changed = dict(self.settings, enable_support="1",
                            different_settings_to_system=["enable_support", "", ""])

    def write(self, path, settings, *, mesh=b"unchanged", stale=False):
        with ZipFile(path, "w") as z:
            z.writestr(gate.CFG, json.dumps(settings))
            z.writestr("3D/3dmodel.model", mesh)
            if stale:
                z.writestr("Metadata/plate_1.gcode", b"old")

    def audit(self, *, mesh=b"unchanged", stale=False, allowed=None):
        p = self.root / "candidate.3mf"
        self.write(p, self.changed, mesh=mesh, stale=stale)
        return gate.audit(self.baseline, p, {"enable_support"} if allowed is None else allowed)

    def test_approved_process_only_passes(self):
        self.assertTrue(self.audit()["ok"])

    def test_broad_tuning_rejected(self):
        self.changed["layer_height"] = "0.16"
        self.assertEqual(self.audit()["unapproved_settings"], ["layer_height"])

    def test_hidden_filament_override_rejected(self):
        self.changed[gate.DECL] = ["enable_support", "filament_type", ""]
        self.assertFalse(self.audit()["ok"])

    def test_geometry_change_rejected(self):
        self.assertEqual(self.audit(mesh=b"changed")["unexpected_members"], ["3D/3dmodel.model"])

    def test_stale_toolpath_rejected(self):
        self.assertFalse(self.audit(stale=True)["ok"])

    def test_undeclared_or_missing_user_expected_key_rejected(self):
        self.assertFalse(self.audit(allowed={"enable_support", "layer_height"})["ok"])
        self.changed[gate.DECL] = ["", "", ""]
        self.assertFalse(self.audit()["ok"])


if __name__ == "__main__":
    unittest.main()
