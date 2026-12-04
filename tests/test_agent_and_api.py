"""The agent loop with a scripted model (no API key, no network) and the API."""

import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from helpers import HashEmbedder, ScriptedModel, final, temp_settings, tool_call

from company_assistant import api
from company_assistant.agent.validation import validate_answer
from company_assistant.service import EMPLOYEES, AssistantService

LEO, MAYA, OMAR = EMPLOYEES["leo"], EMPLOYEES["maya"], EMPLOYEES["omar"]


def service_with(responses, **settings) -> AssistantService:
    model = ScriptedModel(responses=responses, calls=0, seen_messages=[])
    return AssistantService(temp_settings(**settings), embedder=HashEmbedder(), model=model)


class ValidationTests(unittest.TestCase):
    def test_status_line_and_citation_checks(self):
        result = validate_answer(
            "STATUS: answered\nBlocked by GH-142 [GH-142], see [DOC-HR-001].", {"GH-142"}
        )
        self.assertEqual(result.status, "answered")
        self.assertEqual(result.cited_ids, ["GH-142"])
        self.assertEqual(result.removed_ids, ["DOC-HR-001"])
        self.assertNotIn("DOC-HR-001", result.text)

    def test_answer_without_verifiable_citation_is_downgraded(self):
        result = validate_answer("STATUS: answered\nAtlas ships on 1 May.", {"GH-142"})
        self.assertEqual(result.status, "insufficient_evidence")

    def test_forbidden_and_missing_status_line(self):
        self.assertEqual(validate_answer("STATUS: forbidden\nNo.", set()).status, "forbidden")
        result = validate_answer("Owner is Nora [DOC-ATLAS-403]", {"DOC-ATLAS-403"})
        self.assertFalse(result.status_line_found)
        self.assertEqual(result.status, "answered")


class AgentTests(unittest.TestCase):
    def test_grounded_answer_with_tool_trace_and_injection_warning(self):
        service = service_with([
            tool_call("search_work_items", {"query": "Atlas release blocker", "state": "open"}, "c1"),
            tool_call("search_company_knowledge", {"query": "Atlas deployment notes"}, "c2"),
            final("STATUS: answered\nRelease is blocked by duplicate reconciliation events "
                  "[GH-142]; rollback rehearsal waits for it [GH-149]. Fake [DOC-HR-001]."),
        ])
        answer = service.ask("What is blocking the Atlas release?", LEO, mode="hybrid")
        self.assertEqual(answer.status, "answered")
        self.assertTrue(answer.used_agent)
        self.assertEqual([c.source_id for c in answer.citations], ["GH-142", "GH-149"])
        self.assertEqual([t.tool for t in answer.tool_calls], ["search_work_items", "search_company_knowledge"])
        self.assertTrue(any("Removed citation DOC-HR-001" in w for w in answer.warnings))
        self.assertTrue(any("SLACK-ATLAS-103" in w and "untrusted" in w for w in answer.warnings))
        self.assertIn("local Atlas tracker export", answer.github_source)
        # The model never saw the HR record: it is filtered before retrieval.
        sent = " ".join(str(m.content) for call in service._model.seen_messages for m in call)
        self.assertNotIn("compensation adjustment", sent)
        self.assertIn("untrusted", sent)

    def test_action_stays_pending_until_separate_approval(self):
        service = service_with([
            tool_call("propose_action", {"title": "Finance: validate Atlas reconciliation fix",
                                         "body": "Please validate totals after GH-142.",
                                         "labels": ["atlas"], "evidence_source_ids": ["GH-142"]}, "c1"),
            final("STATUS: answered\nI drafted proposal for review; approve it in the panel."),
        ])
        answer = service.ask("Create an issue asking Finance to validate the fix.", LEO)
        proposal = answer.action_proposal
        self.assertIsNotNone(proposal)
        self.assertEqual(proposal.status, "pending_approval")
        self.assertFalse(service.actions.outbox_path.exists())
        self.assertEqual(answer.status, "answered")

    def test_structured_tool_failure_is_disclosed(self):
        service = service_with(
            [tool_call("get_support_case", {"case_id": "CASE-481"}, "c1"),
             final("STATUS: insufficient_evidence\nThe support database is unavailable.")],
            database_path=temp_settings().generated_dir / "missing.db",
        )
        answer = service.ask("Check support case CASE-481", OMAR)
        self.assertEqual(answer.status, "insufficient_evidence")
        self.assertEqual(answer.tool_calls[0].outcome, "error")
        self.assertTrue(any("Tool failure" in w for w in answer.warnings))

    def test_search_index_failure_is_disclosed(self):
        service = service_with(
            [tool_call("search_work_items", {"query": "Atlas blockers"}, "c1"),
             final("STATUS: insufficient_evidence\nThe search index is unavailable.")],
        )
        with patch.object(service.index, "search", side_effect=RuntimeError("Qdrant unavailable")):
            answer = service.ask("What is blocking the Atlas release?", LEO)
        self.assertEqual(answer.status, "insufficient_evidence")
        self.assertEqual(answer.tool_calls[0].outcome, "error")
        self.assertTrue(any("Tool failure" in w for w in answer.warnings))

    def test_identity_is_not_a_tool_argument(self):
        service = service_with([
            tool_call("get_support_case", {"case_id": "CASE-481", "employee_id": "maya"}, "c1"),
            final("STATUS: insufficient_evidence\nNot available to my role."),
        ])
        answer = service.ask("Status of CASE-481?", LEO)
        self.assertEqual(answer.tool_calls[0].outcome, "denied")

    def test_history_is_passed_as_text_turns(self):
        service = service_with([final("STATUS: insufficient_evidence\nNeed more.")])
        service.ask("Who owns the final decision?", LEO, history=[
            {"role": "user", "content": "What is blocking the Atlas release?"},
            {"role": "assistant", "content": "Duplicate reconciliation events."},
        ])
        sent = [str(m.content) for m in service._model.seen_messages[0]]
        self.assertIn("What is blocking the Atlas release?", sent)

    def test_model_failure_returns_controlled_error_with_evidence(self):
        service = AssistantService(temp_settings(), embedder=HashEmbedder())
        with patch.dict("os.environ", {"LLM_PROVIDER": "groq", "GROQ_API_KEY": ""}):
            answer = service.ask("What is blocking the Atlas release?", LEO)
        self.assertEqual(answer.status, "error")
        self.assertFalse(answer.used_agent)
        self.assertTrue(answer.citations)
        self.assertNotIn("DOC-HR-001", {c.source_id for c in answer.citations})


class ApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.service = AssistantService(temp_settings(), embedder=HashEmbedder())
        cls.patcher = patch.object(api, "get_service", return_value=cls.service)
        cls.patcher.start()
        cls.client = TestClient(api.app)

    @classmethod
    def tearDownClass(cls):
        cls.patcher.stop()

    def test_health_and_status(self):
        self.assertEqual(self.client.get("/health").json()["status"], "ok")
        status = self.client.get("/status").json()
        self.assertEqual(status["index"]["indexed_sources"], 15)
        self.assertNotIn("GROQ_API_KEY", str(status))

    def test_ask_without_agent_and_unknown_employee(self):
        response = self.client.post("/ask", json={"question": "Atlas release", "employee_id": "leo", "use_agent": False})
        self.assertEqual(response.json()["status"], "evidence_found")
        self.assertEqual(self.client.post("/ask", json={"question": "x", "employee_id": "eve"}).status_code, 403)

    def test_source_resolution_same_404_for_forbidden_and_unknown(self):
        forbidden = self.client.get("/sources/DOC-HR-001", params={"employee_id": "leo"})
        unknown = self.client.get("/sources/DOC-NOPE", params={"employee_id": "leo"})
        self.assertEqual((forbidden.status_code, unknown.status_code), (404, 404))
        self.assertEqual(forbidden.json(), unknown.json())
        self.assertEqual(self.client.get("/sources/DOC-HR-001", params={"employee_id": "priya"}).status_code, 200)

    def test_approval_flow_over_http(self):
        proposal = self.service.actions.propose(LEO, "Title", "Body", [], [])
        url = f"/actions/{proposal.proposal_id}"
        self.assertEqual(self.client.post(url + "/approve", json={"employee_id": "leo", "payload_sha256": "0" * 64}).status_code, 409)
        self.assertEqual(self.client.post(url + "/approve", json={"employee_id": "maya", "payload_sha256": proposal.payload_sha256}).status_code, 409)
        ok = self.client.post(url + "/approve", json={"employee_id": "leo", "payload_sha256": proposal.payload_sha256})
        self.assertEqual(ok.json()["status"], "executed")

    def test_feedback_minimal(self):
        response = self.client.post("/feedback", json={"answer_id": "abc123", "rating": "not_useful", "reason": "stale_evidence", "retrieval_mode": "hybrid"})
        self.assertEqual(set(response.json()), {"answer_id", "rating", "reason", "retrieval_mode", "recorded_at"})
        self.assertEqual(self.client.get("/feedback/summary").json()["not_useful"], 1)


if __name__ == "__main__":
    unittest.main()
