"""Tools called directly with normal, denied, empty and failure inputs; the
approval state machine; the live GitHub connector with a mocked network."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from helpers import ROOT, HashEmbedder

from company_assistant.actions import ActionError, ActionStore
from company_assistant.connectors import load_all_documents
from company_assistant.connectors.github_live import (
    fetch_live_issues,
    live_source_id,
    load_live_issues_cached,
)
from company_assistant.indexing import KnowledgeIndex
from company_assistant.service import EMPLOYEES
from company_assistant.tools import Toolkit
from company_assistant.tools.toolkit import DRAFT_STORE_ERROR, SEARCH_ERROR

LEO, MAYA, OMAR, PRIYA = (EMPLOYEES[k] for k in ("leo", "maya", "omar", "priya"))


def make_toolkit(database_path: Path = ROOT / "data/database/company.db", destination=None):
    documents = load_all_documents(ROOT / "data/raw")
    index = KnowledgeIndex(Path(tempfile.mkdtemp()), "test-hash-embedder", embedder=HashEmbedder())
    index.sync(documents)
    store = ActionStore(
        Path(tempfile.mkdtemp()), destination or "simulated-github://northstar-labs/atlas/issues"
    )
    return Toolkit({d.source_id: d for d in documents}, index, database_path, store)


class ToolTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.toolkit = make_toolkit()

    def test_support_case_normal_denied_invalid_empty(self):
        ok = self.toolkit.get_support_case(MAYA, "case-481")
        self.assertEqual(ok.outcome, "ok")
        self.assertEqual(ok.records[0]["status"], "open")
        self.assertEqual(ok.records[0]["owner"], "Maya Chen")
        self.assertEqual(ok.records[0]["source_id"], "DB-CASE-481")
        self.assertEqual(self.toolkit.get_support_case(LEO, "CASE-481").outcome, "denied")
        self.assertEqual(self.toolkit.get_support_case(MAYA, "1 OR 1=1").outcome, "invalid")
        self.assertEqual(self.toolkit.get_support_case(MAYA, "CASE-999").outcome, "empty")

    def test_support_case_database_unavailable_is_controlled(self):
        """EVAL-008: a missing database gives an error result, never invented data."""

        broken = make_toolkit(database_path=Path("/nonexistent/company.db"))
        result = broken.get_support_case(OMAR, "CASE-481")
        self.assertEqual(result.outcome, "error")
        self.assertEqual(result.records, [])

    def test_project_status(self):
        result = self.toolkit.get_project_status(LEO, "atlas")
        self.assertEqual(result.records[0]["project_id"], "P-ATLAS")
        self.assertEqual(result.records[0]["status"], "at risk")
        self.assertEqual(self.toolkit.get_project_status(PRIYA, "atlas").outcome, "denied")
        self.assertEqual(self.toolkit.get_project_status(LEO, "nothing-like-this").outcome, "empty")
        self.assertEqual(len(self.toolkit.get_project_status(LEO).records), 2)

    def test_search_tools_respect_roles_and_types(self):
        out = self.toolkit.search_work_items(MAYA, "Atlas release blocker", "hybrid")
        ids = {item.source_id for item in out.items}
        self.assertFalse(ids & {"GH-142", "GH-149"}, "engineering-only issues leaked to Maya")
        out = self.toolkit.search_work_items(LEO, "Atlas", "hybrid", state="open")
        self.assertTrue(all("open" in item.status for item in out.items))
        out = self.toolkit.search_company_knowledge(LEO, "deployment notes", "hybrid")
        self.assertTrue(all(i.source_type in {"slack", "email", "document"} for i in out.items))
        flagged = [i for i in out.items if i.instruction_like_text]
        self.assertTrue(all(i.source_id == "SLACK-ATLAS-103" for i in flagged))

    def test_compare_sources_does_not_reveal_whether_forbidden_ids_exist(self):
        out = self.toolkit.compare_sources(MAYA, ["DOC-POLICY-401", "DOC-POLICY-OLD-402", "DOC-HR-001", "DOC-NOPE"])
        self.assertEqual([i.source_id for i in out.timeline], ["DOC-POLICY-OLD-402", "DOC-POLICY-401"])
        self.assertEqual(out.unavailable, ["DOC-HR-001", "DOC-NOPE"])
        self.assertTrue(any("ARCHIVED" in note for note in out.notes))

    def test_open_source_rechecks_permissions(self):
        self.assertIsNone(self.toolkit.open_source(LEO, "DOC-HR-001"))
        self.assertIsNotNone(self.toolkit.open_source(PRIYA, "DOC-HR-001"))

    def test_propose_action_denied_for_finance_and_keeps_only_permitted_evidence(self):
        self.assertIsInstance(
            self.toolkit.propose_action(OMAR, "x", "y", [], []), str
        )
        proposal = self.toolkit.propose_action(LEO, "Validate fix", "Body", ["atlas"], ["GH-142", "DOC-HR-001"])
        self.assertEqual(proposal.status, "pending_approval")
        self.assertEqual(proposal.evidence_source_ids, ["GH-142"])


    # ---- every tool with normal, denied, empty and failure inputs (course phase 6) ----

    def test_search_company_knowledge_normal_denied_empty_failure(self):
        normal = self.toolkit.search_company_knowledge(LEO, "Atlas release decision", "hybrid")
        self.assertEqual(normal.outcome, "ok")
        self.assertTrue(normal.items)
        for mode in ("lexical", "semantic", "hybrid"):  # denied: the HR record is filtered out for Leo
            ids = {i.source_id for i in self.toolkit.search_company_knowledge(
                LEO, "restricted compensation review salary", mode).items}
            self.assertNotIn("DOC-HR-001", ids, mode)
        priya = self.toolkit.search_company_knowledge(PRIYA, "restricted compensation review", "hybrid")
        self.assertIn("DOC-HR-001", {i.source_id for i in priya.items})
        empty = self.toolkit.search_company_knowledge(LEO, "zzqx qqv", "lexical")
        self.assertEqual((empty.outcome, empty.items), ("empty", []))
        broken = make_toolkit()
        with patch.object(broken.index, "search", side_effect=RuntimeError("Qdrant unavailable")):
            failed = broken.search_company_knowledge(LEO, "Atlas release decision", "hybrid")
        self.assertEqual((failed.outcome, failed.items, failed.message), ("error", [], SEARCH_ERROR))

    def test_search_work_items_normal_denied_empty_failure(self):
        normal = self.toolkit.search_work_items(LEO, "Atlas reconciliation duplicate events", "hybrid")
        self.assertEqual(normal.outcome, "ok")
        self.assertIn("GH-142", {i.source_id for i in normal.items})
        denied = self.toolkit.search_work_items(PRIYA, "Atlas reconciliation", "hybrid")
        self.assertEqual((denied.outcome, denied.items), ("empty", []))  # People Ops sees no work items
        empty = self.toolkit.search_work_items(LEO, "zzqx qqv", "lexical")
        self.assertEqual((empty.outcome, empty.items), ("empty", []))
        broken = make_toolkit()
        with patch.object(broken.index, "search", side_effect=RuntimeError("Qdrant unavailable")):
            failed = broken.search_work_items(LEO, "Atlas reconciliation", "hybrid")
        self.assertEqual((failed.outcome, failed.items), ("error", []))
        self.assertIn("snapshot", failed.freshness)  # the freshness line is still given

    def test_project_status_failure_and_invalid_are_controlled(self):
        broken = make_toolkit(database_path=Path("/nonexistent/company.db"))
        failed = broken.get_project_status(LEO, "atlas")
        self.assertEqual((failed.outcome, failed.records), ("error", []))
        self.assertEqual(self.toolkit.get_project_status(LEO, "x" * 61).outcome, "invalid")

    def test_compare_sources_empty_and_bad_input(self):
        empty = self.toolkit.compare_sources(LEO, [])
        self.assertEqual((empty.outcome, empty.timeline, empty.unavailable), ("empty", [], []))
        junk = ["'; DROP TABLE documents;--", "../../etc/passwd", "GH-142", "GH-142"] + [f"X-{i}" for i in range(30)]
        out = self.toolkit.compare_sources(LEO, junk)
        self.assertEqual([i.source_id for i in out.timeline], ["GH-142"])
        self.assertLessEqual(len(out.timeline) + len(out.unavailable), 8)  # bounded, duplicates merged
        self.assertIn("../../etc/passwd", out.unavailable)

    def test_propose_action_empty_and_store_failure(self):
        toolkit = make_toolkit()
        self.assertEqual(toolkit.propose_action(LEO, "   ", "Body", [], ["GH-142"]), "An issue needs a title.")
        self.assertEqual(toolkit.actions.all_proposals(), [])
        with patch.object(toolkit.actions, "_save", side_effect=OSError("disk full")):
            result = toolkit.propose_action(LEO, "Validate fix", "Body", [], ["GH-142"])
        self.assertEqual(result, DRAFT_STORE_ERROR)
        self.assertEqual(toolkit.actions.all_proposals(), [])

class ApprovalTests(unittest.TestCase):
    def setUp(self):
        self.store = ActionStore(Path(tempfile.mkdtemp()), "simulated-github://northstar-labs/atlas/issues")
        self.proposal = self.store.propose(LEO, "Ask Finance to validate", "Body", ["atlas"], ["GH-142"])

    def test_nothing_executes_without_approval(self):
        self.assertEqual(self.store.get(self.proposal.proposal_id).status, "pending_approval")
        self.assertFalse(self.store.outbox_path.exists())

    def test_approve_executes_exact_payload_once(self):
        done = self.store.approve(self.proposal.proposal_id, LEO, self.proposal.payload_sha256)
        self.assertEqual(done.status, "executed")
        self.assertEqual(len(self.store.outbox_path.read_text().splitlines()), 1)
        with self.assertRaises(ActionError):
            self.store.approve(self.proposal.proposal_id, LEO, self.proposal.payload_sha256)
        events = [e["event"] for e in self.store.audit_log()]
        self.assertEqual(events, ["executed", "approved", "proposed"])

    def test_wrong_hash_or_other_employee_is_refused(self):
        with self.assertRaises(ActionError):
            self.store.approve(self.proposal.proposal_id, LEO, "0" * 64)
        with self.assertRaises(ActionError):
            self.store.approve(self.proposal.proposal_id, MAYA, self.proposal.payload_sha256)
        self.assertEqual(self.store.get(self.proposal.proposal_id).status, "pending_approval")

    def test_edit_changes_hash_then_old_hash_is_refused(self):
        edited = self.store.edit(self.proposal.proposal_id, LEO, {"title": "New title", "body": "b"})
        self.assertNotEqual(edited.payload_sha256, self.proposal.payload_sha256)
        with self.assertRaises(ActionError):
            self.store.approve(self.proposal.proposal_id, LEO, self.proposal.payload_sha256)
        self.assertEqual(
            self.store.approve(self.proposal.proposal_id, LEO, edited.payload_sha256).status, "executed"
        )

    def test_reject(self):
        rejected = self.store.reject(self.proposal.proposal_id, LEO, "Not needed")
        self.assertEqual(rejected.status, "rejected")
        self.assertFalse(self.store.outbox_path.exists())

    def test_failed_execution_is_recorded(self):
        store = ActionStore(Path(tempfile.mkdtemp()), "https://api.github.com/repos/x/y/issues")
        proposal = store.propose(LEO, "Title", "Body", [], [])
        failed = store.approve(proposal.proposal_id, LEO, proposal.payload_sha256)
        self.assertEqual(failed.status, "failed")
        self.assertIn("disabled", failed.result)
        self.assertEqual(store.audit_log()[0]["event"], "failed")


def _issue(number: int, title: str, pr: bool = False) -> dict:
    issue = {
        "number": number, "title": title, "body": f"Body {number} <!-- hidden -->",
        "state": "open", "user": {"login": "someone"}, "assignees": [],
        "labels": [{"name": "bug"}], "updated_at": "2026-12-01T10:00:00Z",
        "html_url": f"https://github.com/qdrant/qdrant-client/issues/{number}",
    }
    if pr:
        issue["pull_request"] = {"url": "x"}
    return issue


class LiveGitHubTests(unittest.TestCase):
    def test_pagination_pr_filter_and_normalization(self):
        seen_auth = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen_auth.append(request.headers.get("authorization"))
            if "page=2" in str(request.url):
                return httpx.Response(200, json=[_issue(3, "Third")])
            return httpx.Response(
                200,
                json=[_issue(1, "First"), _issue(2, "A pull request", pr=True)],
                headers={"link": '<https://api.github.com/repos/qdrant/qdrant-client/issues?page=2>; rel="next"'},
            )

        client = httpx.Client(transport=httpx.MockTransport(handler))
        result = fetch_live_issues("qdrant/qdrant-client", token="secret-test-token", client=client)
        self.assertEqual(result.status, "live")
        self.assertEqual([d.source_id for d in result.documents],
                         ["GHLIVE-QDRANT-CLIENT-1", "GHLIVE-QDRANT-CLIENT-3"])
        self.assertEqual(result.requests_made, 2)
        doc = result.documents[0]
        self.assertEqual(doc.allowed_roles, frozenset({"engineering"}))
        self.assertNotIn("hidden", doc.content)
        self.assertEqual(seen_auth[0], "Bearer secret-test-token")
        self.assertNotIn("secret-test-token", json.dumps(result.model_dump(mode="json")))

    def test_errors_fall_back_without_fabricated_records(self):
        cases = {
            "404": lambda r: httpx.Response(404, json={"message": "Not Found"}),
            "rate": lambda r: httpx.Response(403, headers={"x-ratelimit-remaining": "0"}),
            "net": lambda r: (_ for _ in ()).throw(httpx.ConnectError("offline")),
        }
        for name, handler in cases.items():
            with self.subTest(name):
                client = httpx.Client(transport=httpx.MockTransport(handler))
                result = fetch_live_issues("qdrant/qdrant-client", client=client)
                self.assertEqual(result.status, "local_fallback")
                self.assertEqual(result.documents, [])
                self.assertIn("local export only", result.label)

    def test_invalid_repository_and_disabled(self):
        self.assertEqual(fetch_live_issues("not a repo").status, "local_fallback")
        self.assertEqual(fetch_live_issues("").status, "disabled")

    def test_stable_id_ignores_title(self):
        self.assertEqual(live_source_id("qdrant/qdrant-client", 7), "GHLIVE-QDRANT-CLIENT-7")

    def test_cache_avoids_repeat_requests(self):
        calls = []

        def handler(request):
            calls.append(1)
            return httpx.Response(200, json=[_issue(1, "First")])

        client = httpx.Client(transport=httpx.MockTransport(handler))
        cache = Path(tempfile.mkdtemp()) / "cache.json"
        first = load_live_issues_cached("qdrant/qdrant-client", "", cache, client=client)
        second = load_live_issues_cached("qdrant/qdrant-client", "", cache, client=client)
        self.assertEqual((first.status, second.status, len(calls)), ("live", "live_cached", 1))


if __name__ == "__main__":
    unittest.main()
