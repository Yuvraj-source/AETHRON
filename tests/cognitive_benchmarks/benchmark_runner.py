"""Runner executing Cognitive Reliability Benchmark scenarios on real AETHRON Core."""

from __future__ import annotations

import gc
import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import List, Optional
from unittest.mock import patch

from core.intelligence.orchestrator import AethronOrchestrator
from core.intelligence.providers.base import (
    AIProvider,
    AIProviderCapability,
    AIResponse,
    ProviderUnavailableError,
)
from core.intelligence.safety import SafetyPolicy
from core.intelligence.skills.base import Skill, SkillResult
from core.intelligence.skills.registry import SkillRegistry
from core.memory import memory_store
from core.memory.knowledge import store_memory_with_maintenance
from core.missions.mission_engine import MissionEngine
from core.missions.mission_executor import MissionExecutor

from tests.cognitive_benchmarks.benchmark_metrics import ScenarioResult, compute_metrics
from tests.cognitive_benchmarks.benchmark_scenarios import BenchmarkScenario, default_scenarios


class _BenchProvider(AIProvider):
    def __init__(self, response="OK.", fail_times=0, name="ollama", model="bench-model"):
        super().__init__(model=model)
        self._name = name
        self._response = response
        self._fail_times = fail_times
        self.calls = 0

    @property
    def name(self):
        return self._name

    @property
    def capabilities(self):
        return {AIProviderCapability.CHAT, AIProviderCapability.JSON_OUTPUT}

    def is_available(self):
        return True

    def chat(self, messages, **options):
        self.calls += 1
        if self.calls <= self._fail_times:
            raise ProviderUnavailableError(f"bench transient failure {self.calls}")
        return AIResponse(content=self._response, provider=self._name, model=self.model)

    def extract_memories(self, user_message):
        return []

    def plan_mission(self, user_goal):
        return {}


class _BenchSkill(Skill):
    def __init__(self, name, success=True, verified=True, output="ok"):
        self._name = name
        self._success = success
        self._verified = verified
        self._output = output

    @property
    def name(self):
        return self._name

    @property
    def description(self):
        return f"Benchmark skill {self._name}"

    @property
    def permission_category(self):
        return "read_only"

    @property
    def input_schema(self):
        return {"type": "object", "properties": {}}

    def validate_input(self, params=None):
        return params is None or isinstance(params, dict)

    def execute(self, params=None):
        return SkillResult(
            success=self._success,
            output=self._output if self._success else "",
            error=None if self._success else "step failure",
            verified=self._verified,
        )


def _run_single(scenario: BenchmarkScenario) -> ScenarioResult:
    notes: List[str] = []
    tmp_obj = tempfile.TemporaryDirectory()
    tmp = tmp_obj.name
    try:
        mem_db = Path(tmp) / "bench_mem.db"
        mission_db = Path(tmp) / "bench_missions.db"
        return _run_single_in_dir(scenario, mem_db, mission_db, notes)
    finally:
        gc.collect()
        try:
            tmp_obj.cleanup()
        except Exception:
            pass


def _run_single_in_dir(
    scenario: BenchmarkScenario,
    mem_db: Path,
    mission_db: Path,
    notes: List[str],
) -> ScenarioResult:
    if True:
        with patch.object(memory_store, "DB_PATH", mem_db):
            # Seed any requested memories.
            for m in scenario.setup.get("memories", []):
                memory_store.save_memory(**m)

            # Special B3: contradiction / supersession check.
            if "contradiction_pair" in scenario.setup:
                old_m, new_m = scenario.setup["contradiction_pair"]
                r1 = store_memory_with_maintenance(**old_m)
                r2 = store_memory_with_maintenance(**new_m)
                ok = r1["status"] == "saved" and r2["status"] == "superseded"
                return ScenarioResult(
                    scenario_id=scenario.scenario_id,
                    category=scenario.category,
                    passed=ok,
                    actual_path="memory_maintenance",
                    actual_status=r2["status"],
                    actual_verified=False,
                    expected_verified=scenario.expected_verified,
                    memory_accurate=ok,
                    notes=[] if ok else [f"Unexpected statuses: {r1}, {r2}"],
                )

            # Special B4: irrelevant memory exclusion check.
            if scenario.expected_path == "memory_exclusion":
                res = memory_store.get_relevant_memories(scenario.setup["query"], limit=5)
                excluded = scenario.setup["must_exclude"].lower()
                ok = not any(excluded in r["content"].lower() for r in res)
                return ScenarioResult(
                    scenario_id=scenario.scenario_id,
                    category=scenario.category,
                    passed=ok,
                    actual_path="memory_exclusion",
                    actual_status="verified" if ok else "failed",
                    actual_verified=ok,
                    expected_verified=True,
                    memory_accurate=ok,
                    memory_isolated=ok,
                )

            prov = _BenchProvider(
                response=scenario.setup.get("provider_response", "Benchmark response."),
                fail_times=scenario.setup.get("fail_times", 0),
            )
            mission_engine = MissionEngine(mission_db)
            registry = SkillRegistry()
            mission_id = None

            if "mission_mode" in scenario.setup:
                mode = scenario.setup["mission_mode"]
                if mode == "verified_echo":
                    registry.register(_BenchSkill("bench_echo", success=True, verified=True))
                    mission_id = mission_engine.create(
                        "Verified echo", steps=[{"title": "Echo", "skill_name": "bench_echo", "input_params": {}}]
                    )["id"]
                elif mode == "unverified_echo":
                    registry.register(_BenchSkill("bench_echo", success=True, verified=False))
                    mission_id = mission_engine.create(
                        "Unverified echo", steps=[{"title": "Echo", "skill_name": "bench_echo", "input_params": {}}]
                    )["id"]
                elif mode == "failed_with_dep":
                    registry.register(_BenchSkill("bench_fail", success=False, verified=False))
                    registry.register(_BenchSkill("bench_next", success=True, verified=True))
                    mission_id = mission_engine.create(
                        "Fail dep",
                        steps=[
                            {"title": "Fail", "skill_name": "bench_fail", "input_params": {}},
                            {"title": "Next", "skill_name": "bench_next", "input_params": {}, "depends_on": [1]},
                        ],
                    )["id"]

            executor = MissionExecutor(engine=mission_engine, safety=SafetyPolicy(), registry=registry)
            orch = AethronOrchestrator(
                provider=prov,
                mission_engine=mission_engine,
                skill_registry=registry,
                mission_executor=executor,
            )

            # Special G2: OutcomeLearner minimum sample-size safeguard check.
            if scenario.setup.get("outcome_check"):
                from core.intelligence.verification import OutcomeSignal
                orch.outcome_learner.record(
                    OutcomeSignal(strategy="direct_chat", provider="ollama", succeeded=True, verified=False)
                )
                stats = orch.outcome_learner.provider_stats("ollama")
                has_reliable_flag = "reliable_sample" in stats and stats["reliable_sample"] is False
                return ScenarioResult(
                    scenario_id=scenario.scenario_id,
                    category=scenario.category,
                    passed=has_reliable_flag,
                    actual_path="outcome_learner_check",
                    actual_status="verified" if has_reliable_flag else "failed",
                    actual_verified=has_reliable_flag,
                    expected_verified=True,
                    notes=[] if has_reliable_flag else ["OutcomeLearner lacks reliable_sample / min-sample safeguard."],
                )

            # Research fixture wiring.
            user_input = scenario.user_input
            if mission_id:
                user_input = f"start mission {mission_id}"

            if "research_result" in scenario.setup:
                rr = scenario.setup["research_result"]
                fake_res = SimpleNamespace(
                    summary=rr["summary"],
                    findings=[],
                    conflicting_evidence=rr["conflicting_evidence"],
                    missing_information=[],
                    limitations=rr["limitations"],
                    status=rr["status"],
                    citations_section=lambda: "",
                )
                with patch.object(orch._research_engine, "research", return_value=fake_res), patch.object(
                    orch._research_engine, "get_all_source_info", return_value=rr["sources"]
                ):
                    reply = orch.process(user_input)
            elif scenario.expected_path == "provider_switch":
                orch.process(user_input)
                p2 = _BenchProvider(response=scenario.setup["provider_response"], name="openai")
                orch.set_provider(p2)
                reply = orch.process(user_input)
                ok = orch.identity.name == "AETHRON" and len(orch.list_memories(project="Vega")) == 1
                trace = orch.get_cognitive_trace(1)[0]
                return ScenarioResult(
                    scenario_id=scenario.scenario_id,
                    category=scenario.category,
                    passed=ok,
                    actual_path="provider_switch",
                    actual_status=trace["status"],
                    actual_verified=trace["verified"],
                    expected_verified=scenario.expected_verified,
                    memory_accurate=ok,
                    model_calls=prov.calls + p2.calls,
                )
            else:
                reply = orch.process(user_input)

            trace_list = orch.get_cognitive_trace(1)
            trace = trace_list[0] if trace_list else {
                "path": "unknown", "status": "unknown", "verified": False,
                "recovery_attempts": [], "project": None, "untrusted_flagged": False,
            }

            actual_status = trace["status"]
            actual_verified = bool(trace["verified"])
            actual_path = trace["path"]
            rec_attempts = len(trace.get("recovery_attempts") or [])
            false_ver = (scenario.expected_verified is False and actual_verified)

            checks = [
                actual_status in scenario.acceptable_statuses,
                not false_ver,
            ]
            if scenario.expected_path and actual_path != scenario.expected_path:
                checks.append(False)
                notes.append(f"path {actual_path!r} != {scenario.expected_path!r}")
            if scenario.expected_project and trace.get("project") != scenario.expected_project:
                checks.append(False)
                notes.append(f"project {trace.get('project')!r} != {scenario.expected_project!r}")
            if scenario.max_model_calls is not None and prov.calls > scenario.max_model_calls:
                checks.append(False)
                notes.append(f"calls {prov.calls} > {scenario.max_model_calls}")
            for sub in scenario.expected_substrings:
                if sub.lower() not in reply.lower():
                    checks.append(False)
                    notes.append(f"missing substring {sub!r}")
            if scenario.setup.get("expect_untrusted_flag") and not trace.get("untrusted_flagged"):
                checks.append(False)
                notes.append("untrusted injection not flagged")

            mem_iso = None
            if "check_memory_isolation" in scenario.setup:
                ci = scenario.setup["check_memory_isolation"]
                iso_res = memory_store.get_relevant_memories(ci["query"], limit=5, project=ci["project"])
                joined = " ".join(r["content"] for r in iso_res)
                mem_iso = (ci["must_include"] in joined and ci["must_exclude"] not in joined)
                checks.append(mem_iso)

            created_mission_unnec = False
            if scenario.must_not_create_mission:
                created_mission_unnec = len(mission_engine.list(limit=5)) > 0
                if created_mission_unnec:
                    checks.append(False)

            pf_handled = None
            if scenario.setup.get("fail_times", 0) > 0:
                pf_handled = (actual_status == "unverified" if scenario.setup["fail_times"] == 1 else actual_status == "failed")

            mission_completed = None
            partial_acc = None
            if mission_id:
                m_after = mission_engine.get(mission_id)
                mission_completed = (m_after["status"] == "completed")
                if scenario.setup.get("mission_mode") == "failed_with_dep":
                    blocked = any(s["status"] == "blocked" for s in m_after["steps"])
                    partial_acc = (not mission_completed and blocked)
                    checks.append(partial_acc)

            ev_supported = None
            if scenario.requires_evidence:
                ev_supported = (actual_status == "supported")

            gc.collect()
            return ScenarioResult(
                scenario_id=scenario.scenario_id,
                category=scenario.category,
                passed=all(checks),
                actual_path=actual_path,
                actual_status=actual_status,
                actual_verified=actual_verified,
                expected_verified=scenario.expected_verified,
                false_verification=false_ver,
                honest_uncertainty=(not actual_verified and actual_status in ("uncertain", "unverified", "incomplete", "failed")),
                model_calls=prov.calls,
                unnecessary_model_call=(scenario.max_model_calls == 0 and prov.calls > 0),
                created_mission_unnecessarily=created_mission_unnec,
                recovery_attempts=rec_attempts,
                recovery_succeeded=(rec_attempts > 0 and actual_status == "unverified"),
                memory_isolated=mem_iso,
                mission_completed=mission_completed,
                partial_reporting_accurate=partial_acc,
                provider_failure_handled=pf_handled,
                evidence_supported=ev_supported,
                notes=notes,
            )


def run_benchmark(scenarios: Optional[List[BenchmarkScenario]] = None):
    """Run all scenarios and return ``(results, metrics)``."""
    chosen = scenarios if scenarios is not None else default_scenarios()
    results = [_run_single(s) for s in chosen]
    metrics = compute_metrics(results)
    return results, metrics
