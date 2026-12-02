import io
import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from job_search import fit_hermes


def write_hermes_session(path, attempt, entries):
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE messages(id INTEGER PRIMARY KEY, session_id, role, content)")
        db.execute("""CREATE TABLE sessions(id, api_call_count, input_tokens, output_tokens,
                   cache_read_tokens, cache_write_tokens)""")
        db.executemany("INSERT INTO messages(session_id,role,content) VALUES(?,?,?)", [
            (attempt, "assistant", "[]"),
            (attempt, "assistant", json.dumps(entries)),
            (attempt, "user", "[]"),
            ("another-session", "assistant", "[]"),
        ])
        db.execute("INSERT INTO sessions VALUES(?,1,15,40,2,3)", (attempt,))


class HermesSessionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)

    def run_adapter_main(self, attempt, private=False):
        def open_session(path):
            self.assertEqual(path, self.directory / attempt / "state.db")
            self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
            return Mock()

        session_db = Mock(side_effect=open_session)
        agent = SimpleNamespace(tools=[], session_api_calls=1)

        def reply(message):
            self.assertTrue((self.directory / (attempt + ".submitted")).is_file())
            if private:
                self.assertTrue(agent._persist_disabled)
            return {"final_response": "[]"}

        agent.run_conversation = Mock(side_effect=reply)
        agent_class = Mock(return_value=agent)
        modules = {
            "hermes_cli.env_loader": SimpleNamespace(load_hermes_dotenv=Mock()),
            "hermes_cli.config": SimpleNamespace(load_config_readonly=lambda: {}),
            "hermes_cli.runtime_provider": SimpleNamespace(resolve_runtime_provider=lambda **kwargs: {}),
            "hermes_state": SimpleNamespace(SessionDB=session_db),
            "run_agent": SimpleNamespace(AIAgent=agent_class),
        }
        argv = ["fit_hermes.py", str(self.directory), attempt]
        payload = "synthetic job"
        if private:
            argv.append("--private")
            payload = json.dumps([{}, [{"id": 1, "lines": ["job"], "answer_facts": {"A1": "private fact"}}]])
        with (
            patch.dict(sys.modules, modules),
            patch.dict("os.environ", HERMES_HOME=str(self.directory)),
            patch.object(sys, "argv", argv),
            patch.object(sys, "stdin", io.StringIO(payload)),
        ):
            fit_hermes.main()
        agent.run_conversation.assert_called_once()
        self.assertEqual(agent_class.call_args.kwargs["session_id"], attempt)
        if private:
            session_db.assert_not_called()
            self.assertIsNone(agent_class.call_args.kwargs["session_db"])
            self.assertFalse((self.directory / attempt).exists())
        else:
            session_db.assert_called_once()

    def test_prompt_shows_a_grounded_unknown_and_validator_rejects_an_unlisted_requirement(self):
        from job_search.job_fit import assess_model_entry

        doc = {"id": 1, "version": "jd", "lines": ["Records management experience."]}
        objects = [json.loads(line) for line in fit_hermes.prompt({}, [doc]).splitlines() if line.startswith("{")]
        example, = [obj for obj in objects if obj.get("status") == "unknown"]
        item = dict(example, key="records", label="기록 관리 경험", category="required", evidence="")
        review = dict(version=1, complete=True, preference="preferred", eligibility="eligible",
                      question="기록 관리 경험이 있나요?", criteria=[item])
        entry = dict(id=1, version="jd", decision="needs_review", reason="경험 확인 필요", required_summary="기록 관리 경험",
                     evidence_lines=[1], assessment=review)
        _, fit = assess_model_entry(entry, doc, {})
        self.assertEqual((fit["criteria"][0]["status"], fit["score"]), ("unknown", None))
        review["criteria"].append(dict(item, key="education", label="불명확한 학력 조건", evidence_lines=[], quotes=[]))
        with self.assertRaisesRegex(ValueError, "evidence_lines"):
            assess_model_entry(entry, doc, {})
        review.update(complete=False, criteria=[])
        _, fit = assess_model_entry(dict(entry, evidence_lines=[]), dict(doc, lines=[]), {})
        self.assertIsNone(fit["score"])
        self.assertFalse(fit["complete"])

    def test_new_evaluations_open_separate_hermes_profiles(self):
        for attempt in ("first", "second"):
            self.run_adapter_main(attempt)

    def test_private_evaluation_disables_session_storage(self):
        self.run_adapter_main("answered", private=True)

    def test_private_unknown_tenure_is_projected_without_the_submitted_answer(self):
        doc = dict(id=1, version="jd", lines=["배포 경력 2년 이상"], answer_facts={"A1": "질문\n개인 답변"})
        item = dict(key="기간", label="개인 답변", category="required", status="tenure", months=None,
                    required_months=24, evidence_lines=[1], quotes=doc["lines"], profile_ids=["A1"],
                    evidence="개인 답변")
        entry = dict(id=1, version="jd", decision="needs_review", reason="개인 답변",
                     required_summary="개인 답변", evidence_lines=[1], assessment=dict(
                         version=1, complete=True, eligibility="eligible", preference="unknown", criteria=[item]))
        receipt = fit_hermes.private_receipt({"entries": [entry], "calls": 1}, {}, doc)
        self.assertEqual(len(receipt["entries"]), 1)
        self.assertNotIn("개인 답변", json.dumps(receipt, ensure_ascii=False))
        safe, = receipt["entries"][0]["assessment"]["criteria"]
        self.assertEqual((safe["status"], safe["quotes"], safe["profile_ids"]), ("unknown", doc["lines"], ["A1"]))
        self.assertNotIn("months", safe)

    def test_recovery_prefers_receipt_then_profile_then_legacy_database(self):
        attempt = "evaluation"

        def recover():
            return fit_hermes.recover(self.directory, attempt)

        self.assertIsNone(recover())
        self.assertEqual(list(self.directory.iterdir()), [])
        legacy = self.directory / (attempt + ".sqlite")
        write_hermes_session(legacy, attempt, [{"id": 1}])
        self.assertEqual(recover()["entries"], [{"id": 1}])
        write_hermes_session(self.directory / attempt / "state.db", attempt, [{"id": 2}])
        self.assertEqual(recover(), {
            "entries": [{"id": 2}], "calls": 1, "input_tokens": 20, "output_tokens": 40,
            "cache_read_tokens": 2, "cache_write_tokens": 3,
        })
        fit_hermes.atomic_json(self.directory / (attempt + ".json"), {"entries": [{"id": 3}]})
        self.assertEqual(recover(), {"entries": [{"id": 3}]})
