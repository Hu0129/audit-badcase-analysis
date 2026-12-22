import gzip
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import extract_task_scope as scope
from search_log_evidence import search_index

TASK, POINT = "2026AZ111610169", "识别医保声明提醒"
CALL = "a0ca4b8c828d4fe09ada18606114aaef"


def log(message, task=TASK, point=POINT, thread="worker-1", second=1, service=None):
    context = f"TaskID: {task}, Point: {point}" if task else ""
    service = f"[{service}] " if service else ""
    return f"2026-11-16 11:18:{second:02d}.000 {service}INFO [{context}] [{thread}] c.n.Adapter :12 : {message}\n"


def ai(call=CALL, **kwargs):
    return log(f"\n===== GPT START =========\nrequest id: {call}\nuser message: sample\nassistant message: result\n===== GPT END =========\n", task=None, **kwargs)


class TaskScopeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def collect(self, text):
        source = self.root / "source.out"
        source.write_bytes(text.encode("utf8"))
        out = self.root / "package"
        summary = scope.collect(source, TASK, out)
        owned = [json.loads(x) for x in (out/"task.ndjson").read_text(encoding="utf8").splitlines()]
        candidates = [json.loads(x) for x in (out/"unresolved.ndjson").read_text(encoding="utf8").splitlines()]
        return source, out, summary, owned, candidates

    def test_multiline_bodies_kept_foreign_headers_stop_ownership(self):
        _, _, _, owned, _ = self.collect(log("第4页, 全文本:\n医保声明正文\nexception stack\n")
                                          + log("other task\nforeign body\n", task=TASK+"9"))
        self.assertEqual(len(owned), 1)
        self.assertIn("医保声明正文", owned[0]["text"])
        self.assertIn("exception stack", owned[0]["text"])
        self.assertNotIn("foreign body", owned[0]["text"])
        self.assertEqual(owned[0]["end_line"], 4)

    def test_forward_join_untagged_ai_by_later_tagged_error(self):
        _, _, summary, owned, _ = self.collect(ai(thread="ai-228")
            + log(f"completable futures request error: {CALL}", second=2))
        self.assertEqual(len(owned), 2)
        self.assertEqual(summary["counts"]["correlated_task_records"], 1)
        self.assertEqual(owned[0]["ownership"], "correlated_call_id")
        self.assertEqual(owned[0]["point"], POINT)
        self.assertEqual(owned[0]["thread"], "ai-228")
        self.assertEqual(owned[0]["ownership_evidence_lines"], [8])

    def test_call_id_collision_with_foreign_task_is_unresolved(self):
        _, _, summary, owned, candidates = self.collect(
            log(f"completable futures request error: {CALL}", task="OTHER_TASK", second=0)
            + ai() + log(f"completable futures request error: {CALL}", second=2))
        self.assertEqual(summary["call_id_conflicts"], 1)
        self.assertEqual(len(owned), 1)
        self.assertEqual(len(candidates), 1)
        self.assertIsNone(candidates[0]["task"])

    def test_prompt_ids_and_task_mentions_are_not_ownership(self):
        prompt = log(f"\n===== GPT START =========\nrequest id: unknown_call\nuser message: sample\nrequest id: {CALL}\nTaskID: {TASK}\n", task=None)
        _, _, _, owned, candidates = self.collect(prompt + log(f"completable futures request error: {CALL}", second=2))
        self.assertEqual(len(owned), 1)
        self.assertEqual(len(candidates), 1)

    def test_nearby_ai_on_same_thread_remains_candidate(self):
        _, _, _, owned, candidates = self.collect(log("start") + ai(call="unknown_call", second=2))
        self.assertEqual(len(owned), 1)
        self.assertEqual(len(candidates), 1)
        self.assertTrue(candidates[0]["same_thread_hint"])
        self.assertIsNone(candidates[0]["task"])

    def test_http_payload_and_untagged_record_body(self):
        payload = {"data": {"task_id": TASK, "request_id": CALL, "auditPoint": {"name": POINT}}}
        text = log("\n>>> RESPONSE <<<\nStatus: 200\n"+json.dumps(payload,ensure_ascii=False)+"\n", task=None)
        _, _, _, owned, _ = self.collect(text)
        self.assertEqual(len(owned), 1)
        self.assertEqual(owned[0]["ownership"], "http_payload_task")
        self.assertEqual(owned[0]["point"], POINT)
        self.assertIn("Status: 200", owned[0]["text"])

    def test_shared_call_id_does_not_invent_one_point(self):
        _, out, _, owned, _ = self.collect(ai() + log(f"completable futures request error: {CALL}")
            + log(f"completable futures request error: {CALL}", point="识别AE报告声明提醒"))
        self.assertEqual(owned[0]["ownership"], "correlated_call_id")
        self.assertIsNone(owned[0]["point"])
        self.assertEqual(len(owned[0]["possible_points"]), 2)
        self.assertTrue((out/"point-unassigned.ndjson").read_text(encoding="utf8"))

    def test_explicit_other_point_conflict_is_candidate(self):
        untagged = ai().replace("INFO []", "INFO [Point: 其他审核点]")
        _, _, _, owned, candidates = self.collect(untagged + log(f"completable futures request error: {CALL}"))
        self.assertEqual(len(owned), 1)
        self.assertEqual(len(candidates), 1)

    def test_second_stage_only_reads_task_package_and_keeps_bodies(self):
        source, out, _, _, _ = self.collect(log("第4页:\n医保声明正文\n") + log("AE正文",point="识别AE报告声明提醒"))
        source.unlink()
        result = search_index(out/"task.ndjson", TASK, POINT)
        self.assertEqual(result["counts"]["matched_records"], 1)
        self.assertIn("医保声明正文", result["matches"][0]["text"])

    def test_credentials_are_redacted_in_bodies(self):
        _, out, _, owned, _ = self.collect(log("\nAuthorization: Bearer private.secret.value\n"))
        self.assertNotIn("private.secret.value", json.dumps(owned))
        self.assertNotIn("private.secret.value", (out/"task.log").read_text(encoding="utf8"))

    def test_budget_and_record_omissions_are_reported(self):
        with patch.object(scope,"TASK_BUDGET",10):
            _, _, summary, owned, _ = self.collect(log("body"))
        self.assertEqual(owned,[])
        self.assertEqual(summary["task_output_omitted"],1)

    def test_export_gzip_lines_and_child_context(self):
        source = self.root/"source.out.gz"
        with gzip.open(source,"wb") as handle:
            handle.write(("line 77 : "+log("body\ncontinuation\n",task=TASK+"->child",point=POINT+"->child")).encode("utf8"))
        out = self.root/"package"
        scope.collect(source,TASK,out)
        item=json.loads((out/"task.ndjson").read_text(encoding="utf8"))
        self.assertIsNone(item["byte_offset"])
        self.assertEqual(item["export_line_hint"],77)
        self.assertEqual(item["point"],POINT)

    def test_existing_output_is_not_overwritten(self):
        source, out, _, _, _ = self.collect(log("body"))
        with self.assertRaises(ValueError):
            scope.collect(source,TASK,out)

    def test_cross_file_forward_join_preserves_both_source_locations(self):
        first, second = self.root / "first.out", self.root / "second.out"
        first.write_text(ai(thread="ai-worker"), encoding="utf8")
        second.write_text(log(f"completable futures request error: {CALL}", second=2), encoding="utf8")
        out = self.root / "package"
        summary = scope.collect([second, first, first], TASK, out)
        owned = [json.loads(line) for line in (out / "task.ndjson").read_text(encoding="utf8").splitlines()]
        self.assertEqual(len(owned), 2)
        self.assertEqual(len(summary["inputs"]), 2)
        self.assertEqual(owned[0]["file"], str(first.resolve()))
        self.assertEqual(owned[0]["ownership_evidence_locations"],
                         [{"file": str(second.resolve()), "physical_line": 1}])
        self.assertEqual(summary["counts"]["correlated_task_records"], 1)

    def test_foreign_task_collision_in_another_file_stays_unresolved(self):
        first, second = self.root / "first.out", self.root / "second.out"
        first.write_text(ai() + log(f"retry request: {CALL}", second=2), encoding="utf8")
        second.write_text(log(f"retry request: {CALL}", task="OTHER_TASK"), encoding="utf8")
        out = self.root / "package"
        summary = scope.collect([first, second], TASK, out)
        self.assertEqual(summary["call_id_conflicts"], 1)
        self.assertEqual(summary["task_records_written"], 1)
        self.assertEqual(summary["unresolved_records_written"], 1)
        self.assertTrue(summary["integrity"]["negative_conclusion_blocked"])


if __name__ == "__main__":
    unittest.main()
