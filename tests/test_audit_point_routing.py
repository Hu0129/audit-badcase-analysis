import json
import tempfile
import unittest
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import learn_audit_point
import select_audit_point


class AuditPointRoutingTests(unittest.TestCase):
    def test_known_point_resolves_dedicated_skill(self):
        registry = select_audit_point.load_registry(ROOT / "audit_points" / "registry.json")
        result = select_audit_point.resolve(registry, "特殊用语提醒")
        self.assertEqual(result["id"], "special-terms")
        self.assertEqual(result["branch"], "audit-point/special-terms")

    def test_unknown_point_uses_generic_fallback(self):
        registry = select_audit_point.load_registry(ROOT / "audit_points" / "registry.json")
        result = select_audit_point.resolve(registry, "未注册审核点")
        self.assertEqual(result["id"], "generic")

    def test_learning_creates_reviewable_draft_without_registry_mutation(self):
        with tempfile.TemporaryDirectory() as tmp:
            evidence = Path(tmp) / "evidence"
            evidence.mkdir()
            (evidence / "diagnosis.md").write_text("# 证据\n实际日志证据", encoding="utf-8")
            output = Path(tmp) / "learned"
            status = learn_audit_point.main([
                "--point", "新审核点",
                "--evidence-dir", str(evidence),
                "--output-dir", str(output),
            ])
            self.assertEqual(status, 0)
            draft = output / "新审核点" / "SKILL.draft.md"
            self.assertTrue(draft.is_file())
            self.assertIn("待人工确认", draft.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
