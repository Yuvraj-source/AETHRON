"""Deterministic tests for Phase 3.5 mission-integrated WebResearchSkill.

Covers all 18 required scenarios using mocked SearchProvider / ResearchEngine
and temporary SQLite databases. Zero live internet calls occur here.
"""

from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from core.intelligence.providers.base import AIProvider, AIProviderCapability, AIResponse
from core.intelligence.safety import SafetyPolicy
from core.intelligence.skills.base import (
    ERROR_INVALID_INPUT,
    ERROR_TIMEOUT,
    ERROR_UNAVAILABLE,
    ERROR_VERIFICATION,
    SKILL_STATUS_FAILED,
    SKILL_STATUS_INVALID_INPUT,
    SKILL_STATUS_OK,
    SKILL_STATUS_TIMEOUT,
    SKILL_STATUS_UNAVAILABLE,
    SKILL_STATUS_UNVERIFIED,
)
from core.intelligence.skills.builtin import register_builtin_skills
from core.intelligence.skills.registry import SkillRegistry
from core.missions.mission_engine import MissionEngine
from core.missions.mission_executor import MissionExecutor
from core.missions.mission_planner import plan_mission_result
from core.research.evidence import EvidenceItem, ResearchResult, Source
from core.research.search_provider import SearchProvider, SearchResponse, SearchResult
from core.research.skill import WebResearchSkill


class _FakeAIProvider(AIProvider):
    def __init__(self, name="fake_ollama", model="fake-model", response=""):
        super().__init__(model=model)
        self._name = name
        self._response = response
        self.calls = []

    @property
    def name(self):
        return self._name

    @property
    def capabilities(self):
        return {AIProviderCapability.CHAT, AIProviderCapability.JSON_OUTPUT}

    def is_available(self):
        return True

    def chat(self, messages, **options):
        self.calls.append(list(messages))
        return AIResponse(content=self._response, provider=self._name, model=self.model)


class _FakeSearchProvider(SearchProvider):
    def __init__(self, available=True, error=None, results=None):
        self._available = available
        self._error = error
        self._results = results or []

    @property
    def name(self):
        return "fake_search"

    def is_available(self):
        return self._available

    def search(self, query, max_results=10):
        return SearchResponse(
            query=query,
            results=list(self._results[:max_results]),
            total_results=len(self._results),
            error=self._error,
            provider=self.name,
        )


def _sample_source(idx=1, ok=True):
    return Source(
        url=f"https://example.com/article-{idx}",
        title=f"Solid-State Battery Report {idx}",
        domain="example.com",
        retrieved_at="2026-12-20T00:00:00+00:00",
        status_code=200 if ok else 503,
        snippet=f"Solid-state batteries improve energy density {idx}.",
        full_text=f"Solid-state batteries offer higher energy density and safety in study {idx}." if ok else "",
        error=None if ok else "HTTP 503",
    )


def _completed_result(question="Solid-state batteries"):
    src = _sample_source(1, ok=True)
    return ResearchResult(
        question=question,
        summary="Solid-state batteries offer higher energy density [1].",
        findings=["Higher energy density [1]", "Manufacturing cost challenges [1]"],
        evidence=[
            EvidenceItem(
                claim="Solid-state batteries offer higher energy density.",
                source_index=0,
                confidence="medium",
                quoted_text="higher energy density",
            )
        ],
        sources=[src],
        conflicting_evidence=[],
        missing_information=["Long-term mass production yields"],
        limitations=["Single cited source"],
        confidence="medium",
        status="completed",
        model_used="fake_ollama",
    )


class WebResearchSkillTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "missions.db"
        self.engine = MissionEngine(self.db_path)
        self.safety = SafetyPolicy()

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_01_research_skill_registered_in_builtin(self):
        reg = register_builtin_skills()
        self.assertTrue(reg.has("web_research"))
        skill = reg.get("web_research")
        self.assertEqual(skill.permission_category, "read_only")

    def test_02_discovery_exposes_research_capability(self):
        reg = register_builtin_skills()
        info = reg.describe_skill("web_research")
        self.assertEqual(info["name"], "web_research")
        self.assertEqual(info["required_params"], ["question"])
        self.assertIn("max_sources", info["optional_params"])
        self.assertEqual(info["defaults"]["max_sources"], 5)
        found = reg.find_skills("web research citations")
        self.assertEqual(found[0]["name"], "web_research")

    def test_03_input_schema_validates_valid_params_and_defaults(self):
        reg = register_builtin_skills()
        ok, norm, err = reg.validate_params(
            "web_research", {"question": "Solid-state battery progress"}
        )
        self.assertTrue(ok)
        self.assertIsNone(err)
        self.assertEqual(norm["max_sources"], 5)

    def test_04_invalid_input_rejected(self):
        reg = register_builtin_skills()
        for bad in (
            {},
            {"question": "   "},
            {"question": "ok", "max_sources": 0},
            {"question": "ok", "max_sources": 99},
            {"question": "ok", "max_sources": True},
            {"question": "ok", "extra": "nope"},
            {"question": "ok", "context": ""},
        ):
            res = reg.execute("web_research", bad)
            self.assertEqual(res.status, SKILL_STATUS_INVALID_INPUT, msg=bad)
            self.assertEqual(res.error_category, ERROR_INVALID_INPUT, msg=bad)

    def test_05_skill_invokes_existing_research_engine(self):
        mock_engine = MagicMock()
        mock_engine.search_provider = _FakeSearchProvider()
        mock_engine.max_pages_to_retrieve = 5
        mock_engine.research.return_value = _completed_result()

        skill = WebResearchSkill(research_engine=mock_engine)
        res = skill.execute({"question": "Solid-state batteries", "max_sources": 3, "context": "EV focus"})
        mock_engine.research.assert_called_once_with(
            "Solid-state batteries", conversation_context=["EV focus"]
        )
        self.assertEqual(mock_engine.max_pages_to_retrieve, 5)  # restored!
        self.assertTrue(res.success)

    def test_06_successful_research_preserves_evidence_and_citations(self):
        mock_engine = MagicMock()
        mock_engine.search_provider = _FakeSearchProvider()
        mock_engine.max_pages_to_retrieve = 5
        mock_engine.research.return_value = _completed_result()

        skill = WebResearchSkill(research_engine=mock_engine)
        res = skill.execute({"question": "Solid-state batteries"})
        self.assertEqual(res.status, SKILL_STATUS_OK)
        self.assertTrue(res.verified)
        self.assertIn("https://example.com/article-1", res.output)
        self.assertIn("Solid-State Battery Report 1", res.output)
        self.assertIn("Evidence:", res.output)
        self.assertIn("Limitations:", res.output)
        self.assertEqual(len(res.data["sources"]), 1)
        self.assertEqual(len(res.data["evidence"]), 1)

    def test_07_no_result_research_reports_failure_honestly(self):
        mock_engine = MagicMock()
        mock_engine.search_provider = _FakeSearchProvider()
        mock_engine.max_pages_to_retrieve = 5
        mock_engine.research.return_value = ResearchResult(
            question="Obscure topic",
            summary="No web results found.",
            status="empty",
            confidence="uncertain",
            limitations=["No search results found."],
        )
        skill = WebResearchSkill(research_engine=mock_engine)
        res = skill.execute({"question": "Obscure topic"})
        self.assertFalse(res.success)
        self.assertFalse(res.verified)
        self.assertEqual(res.status, SKILL_STATUS_FAILED)

    def test_08_partial_research_preserves_limitations_as_unverified(self):
        mock_engine = MagicMock()
        mock_engine.search_provider = _FakeSearchProvider()
        mock_engine.max_pages_to_retrieve = 5
        partial = _completed_result()
        partial.status = "partial"
        partial.sources.append(_sample_source(2, ok=False))
        partial.limitations.append("Source 2 failed with HTTP 503.")
        mock_engine.research.return_value = partial

        reg = SkillRegistry()
        reg.register(WebResearchSkill(research_engine=mock_engine))
        res = reg.execute("web_research", {"question": "Solid-state batteries"}, verify=True)
        self.assertTrue(res.success)
        self.assertFalse(res.verified)  # NOT upgraded to verified!
        self.assertEqual(res.status, SKILL_STATUS_UNVERIFIED)
        self.assertEqual(res.error_category, ERROR_VERIFICATION)
        self.assertIn("HTTP 503", res.output)
        self.assertIn("https://example.com/article-1", res.output)

    def test_09_research_timeout_handled(self):
        mock_engine = MagicMock()
        mock_engine.search_provider = _FakeSearchProvider()
        mock_engine.max_pages_to_retrieve = 5

        def _slow(*a, **kw):
            time.sleep(0.4)
            return _completed_result()

        mock_engine.research.side_effect = _slow
        skill = WebResearchSkill(research_engine=mock_engine)
        reg = SkillRegistry()
        reg.register(skill)
        res = reg.execute("web_research", {"question": "Slow topic"}, timeout=0.05)
        self.assertFalse(res.success)
        self.assertEqual(res.status, SKILL_STATUS_TIMEOUT)
        self.assertEqual(res.error_category, ERROR_TIMEOUT)

    def test_10_network_or_provider_failure_reports_unavailable(self):
        mock_engine = MagicMock()
        mock_engine.search_provider = _FakeSearchProvider(available=False)
        reg = SkillRegistry()
        reg.register(WebResearchSkill(research_engine=mock_engine))
        res = reg.execute("web_research", {"question": "Test"})
        self.assertFalse(res.success)
        self.assertEqual(res.status, SKILL_STATUS_UNAVAILABLE)
        self.assertEqual(res.error_category, ERROR_UNAVAILABLE)

        mock_engine2 = MagicMock()
        mock_engine2.search_provider = _FakeSearchProvider(available=True)
        mock_engine2.max_pages_to_retrieve = 5
        mock_engine2.research.return_value = ResearchResult(
            question="Test", status="failed", error="Connection timed out reaching search host."
        )
        skill2 = WebResearchSkill(research_engine=mock_engine2)
        res2 = skill2.execute({"question": "Test"})
        self.assertEqual(res2.status, SKILL_STATUS_UNAVAILABLE)
        self.assertEqual(res2.error_category, ERROR_UNAVAILABLE)

    def test_11_truthful_verification_policy(self):
        skill = WebResearchSkill(research_engine=MagicMock())
        unv = MagicMock(success=True, verified=False)
        ok = MagicMock(success=True, verified=True)
        fail = MagicMock(success=False, verified=False)
        self.assertFalse(skill.verify({}, unv))
        self.assertTrue(skill.verify({}, ok))
        self.assertFalse(skill.verify({}, fail))

    def test_12_planner_creates_research_mission(self):
        raw = json.dumps({
            "title": "Battery Research",
            "description": "Research solid-state batteries",
            "steps": [{
                "title": "Research solid-state batteries",
                "skill_name": "web_research",
                "input_params": {"question": "Solid-state battery advantages and challenges"},
                "requires_approval": False,
            }],
        })
        reg = register_builtin_skills()
        res = plan_mission_result(
            "Research solid-state batteries",
            engine=self.engine,
            provider=_FakeAIProvider(response=raw),
            registry=reg,
            safety=self.safety,
            require_executable_skills=True,
        )
        self.assertIsNotNone(res.mission)
        self.assertEqual(res.unexecutable_steps, [])
        self.assertEqual(res.mission["steps"][0]["skill_name"], "web_research")
        self.assertFalse(res.mission["requires_approval"])

    def test_13_missing_or_invalid_research_skill_rejected_before_execution(self):
        raw = json.dumps({
            "title": "Bad skill plan",
            "steps": [{"title": "Search", "skill_name": "magic_web_browser"}],
        })
        reg = register_builtin_skills()
        res = plan_mission_result(
            "Search something",
            engine=self.engine,
            provider=_FakeAIProvider(response=raw),
            registry=reg,
            safety=self.safety,
            require_executable_skills=True,
        )
        self.assertIsNone(res.mission)
        self.assertIn("rejected before execution", res.error.lower())

    def test_14_and_15_executor_runs_research_and_preserves_full_report(self):
        long_summary = "Solid-state battery summary. " * 25 + "[1]"
        mock_engine = MagicMock()
        mock_engine.search_provider = _FakeSearchProvider()
        mock_engine.max_pages_to_retrieve = 5
        rr = _completed_result()
        rr.summary = long_summary
        mock_engine.research.return_value = rr

        reg = SkillRegistry()
        reg.register(WebResearchSkill(research_engine=mock_engine))
        executor = MissionExecutor(
            engine=self.engine, safety=self.safety, registry=reg
        )
        mission = self.engine.create(
            "Battery mission",
            steps=[{
                "title": "Research batteries",
                "skill_name": "web_research",
                "input_params": {"question": "Solid-state batteries"},
            }],
        )
        out = executor.execute_mission(mission["id"])
        self.assertEqual(out["status"], "completed")
        report = executor.format_final_report(mission["id"])
        # Verify full long research output & citations are NOT truncated!
        self.assertIn(long_summary, report)
        self.assertIn("https://example.com/article-1", report)
        self.assertIn("verified", report)

    def test_16_research_respects_read_only_safety_and_lifecycle(self):
        check = self.safety.validate_tool_execution(
            "web_research", user_approved=False, declared_category="read_only"
        )
        self.assertTrue(check["allowed"])
        self.assertFalse(check["approval_required"])

    def test_17_non_research_missions_still_work(self):
        reg = register_builtin_skills()
        executor = MissionExecutor(
            engine=self.engine, safety=self.safety, registry=reg
        )
        mission = self.engine.create(
            "Check time",
            steps=[{"title": "Read time", "skill_name": "date_time", "input_params": {"kind": "time"}}],
        )
        out = executor.execute_mission(mission["id"])
        self.assertEqual(out["status"], "completed")

    def test_18_provider_switching_wires_active_provider_to_research(self):
        seen_providers = []

        class _CapturingEngine:
            def __init__(self):
                self.search_provider = _FakeSearchProvider()
                self.max_pages_to_retrieve = 5
                self.ai_provider = None

            def research(self, question, conversation_context=None):
                seen_providers.append(getattr(self.ai_provider, "name", None))
                return _completed_result(question)

        reg = SkillRegistry()
        reg.register(WebResearchSkill(research_engine=_CapturingEngine()))
        executor = MissionExecutor(
            engine=self.engine, safety=self.safety, registry=reg,
            provider=_FakeAIProvider(name="ollama"),
        )
        m1 = self.engine.create(
            "R1", steps=[{"title": "Research 1", "skill_name": "web_research", "input_params": {"question": "Topic A"}}]
        )
        executor.execute_mission(m1["id"])

        executor.provider = _FakeAIProvider(name="openai")
        m2 = self.engine.create(
            "R2", steps=[{"title": "Research 2", "skill_name": "web_research", "input_params": {"question": "Topic B"}}]
        )
        executor.execute_mission(m2["id"])
        self.assertEqual(seen_providers, ["ollama", "openai"])


if __name__ == "__main__":
    unittest.main()
