"""Real-World Task Reliability & Operational Intelligence (Phase 5.9 + 6.0).

Built on top of AETHRON's existing ``IntegratedCognitiveLoop``,
``StrategyRegistry``, ``ExperienceStore``, ``VerificationEngine``, and
``SafetyPolicy``. Avoids duplicate orchestrators, memory stores, or agents.

Design invariants:
- Never treats a tool's success message alone as sufficient independent proof
  when a stronger check (e.g. filesystem/content check) is available.
- Never fabricates evidence, capabilities, or operational readiness.
- Never bypasses safety policies, approval gates, or retry/strategy bounds.
- Preserves completed subtask progress across recoverable failures.
- Self-assessment derives strictly from actual runtime probes and traces.
"""

from __future__ import annotations

import importlib.util
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Set

# ---------------------------------------------------------------------------
# Phase 5.9: Failure diagnosis (12 canonical categories)
# ---------------------------------------------------------------------------

FAIL_MISSING_INFO = "missing_information"
FAIL_GOAL_MISINTERPRET = "incorrect_goal_interpretation"
FAIL_TOOL_UNAVAILABLE = "tool_unavailable"
FAIL_PERMISSION_DENIED = "permission_denied"
FAIL_PROVIDER = "provider_failure"
FAIL_TIMEOUT = "timeout"
FAIL_INVALID_OUTPUT = "invalid_tool_output"
FAIL_PARTIAL_EXECUTION = "partial_execution"
FAIL_VERIFICATION = "verification_failure"
FAIL_STRATEGY = "strategy_failure"
FAIL_ENV_DEPENDENCY = "environmental_dependency"
FAIL_SAFETY_RESTRICTION = "unrecoverable_safety_restriction"

NONRECOVERABLE_CATEGORIES = frozenset({
    FAIL_PERMISSION_DENIED,
    FAIL_SAFETY_RESTRICTION,
    FAIL_ENV_DEPENDENCY,
})

# Evidence-based verification hierarchy (6 distinct levels).
VER_ATTEMPTED = "attempted"
VER_TOOL_REPORTED = "tool_reported_success"
VER_RESULT_EXISTS = "result_exists"
VER_MEETS_REQUIREMENTS = "meets_requirements"
VER_INDEPENDENTLY_VERIFIED = "independently_verified"
VER_UNVERIFIED = "unverified"

# Phase 6.0: Honest capability states (8 categories).
CAP_AVAILABLE_TESTED = "available_tested"
CAP_AVAILABLE_UNTESTED = "available_untested"
CAP_MISSING_OPTIONAL = "missing_optional_dep"
CAP_EXTERNAL_UNAVAILABLE = "external_unavailable"
CAP_API_RESTRICTED = "api_restricted"
CAP_REQUIRES_APPROVAL = "requires_approval"
CAP_SIMULATED_ONLY = "simulated_only"
CAP_REQUIRES_LIVE_ENV = "requires_live_env"


@dataclass
class FailureDiagnosis:
    """Structured diagnosis guiding safe recovery or honest stoppage."""

    category: str
    recoverable: bool
    reason: str
    recommended_action: str
    recommended_strategy: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "category": self.category,
            "recoverable": self.recoverable,
            "reason": self.reason,
            "recommended_action": self.recommended_action,
            "recommended_strategy": self.recommended_strategy,
        }


def diagnose_failure_category(
    error_text: str = "",
    *,
    status: str = "failed",
    permission_denied: bool = False,
    safety_blocked: bool = False,
) -> FailureDiagnosis:
    """Classify a failure honestly into recoverable vs nonrecoverable.

    Delegates safety/permission/timeout/missing-info/dependency/provider
    classification through canonical :func:`core.intelligence.error_handling.classify_error`
    while preserving legacy ``FailureDiagnosis`` return shape and categories.
    """
    from core.intelligence.error_handling import (
        ERR_APP_NOT_INSTALLED,
        ERR_APPROVAL_REQUIRED,
        ERR_CAPABILITY_UNAVAILABLE,
        ERR_INVALID_ARGS,
        ERR_MISSING_INFO,
        ERR_PARTIAL_COMPLETION,
        ERR_PERMISSION_DENIED,
        ERR_PROVIDER_UNAVAILABLE,
        ERR_TIMEOUT,
        ERR_TOOL_RESOLUTION,
        ERR_VERIFICATION_FAILURE,
        classify_error,
    )

    low = (error_text or "").lower()
    st = (status or "").lower()

    if safety_blocked or "safety policy" in low or "prohibited" in low:
        return FailureDiagnosis(
            FAIL_SAFETY_RESTRICTION, False,
            error_text or "Blocked by SafetyPolicy.",
            "stop_and_explain", "clarify_missing_info",
        )
    if permission_denied or "permission" in low or "approval required" in low:
        return FailureDiagnosis(
            FAIL_PERMISSION_DENIED, False,
            error_text or "Explicit user permission/approval required.",
            "request_user_approval", "clarify_missing_info",
        )
    if "misinterpret" in low or "wrong goal" in low:
        return FailureDiagnosis(
            FAIL_GOAL_MISINTERPRET, True,
            error_text or "Goal interpretation needs refinement.",
            "reinterpret_goal", "clarify_missing_info",
        )
    if "no module named" in low or "dependency" in low:
        return FailureDiagnosis(
            FAIL_ENV_DEPENDENCY, False,
            error_text or "Required environment dependency missing.",
            "report_missing_dependency", "clarify_missing_info",
        )
    if "provider" in low or "openai" in low or "ollama" in low:
        return FailureDiagnosis(
            FAIL_PROVIDER, True,
            error_text or "AI provider call failed.",
            "switch_provider_or_report", "retry_or_fallback_tool",
        )
    if "malformed" in low or "json" in low:
        return FailureDiagnosis(
            FAIL_INVALID_OUTPUT, True,
            error_text or "Tool returned invalid output.",
            "retry_or_validate", "verify_before_report",
        )

    canon = classify_error(status=st, error_text=error_text)
    if canon.category == ERR_PERMISSION_DENIED:
        return FailureDiagnosis(FAIL_PERMISSION_DENIED, False, canon.message, "request_user_approval", "clarify_missing_info")
    if canon.category == ERR_APPROVAL_REQUIRED:
        return FailureDiagnosis(FAIL_PERMISSION_DENIED, False, canon.message, "request_user_approval", "clarify_missing_info")
    if canon.category == ERR_TIMEOUT:
        return FailureDiagnosis(FAIL_TIMEOUT, canon.retry_safe, canon.message, "bounded_retry_or_fallback", "retry_or_fallback_tool")
    if canon.category == ERR_MISSING_INFO:
        return FailureDiagnosis(FAIL_MISSING_INFO, True, canon.message, "ask_clarification", "clarify_missing_info")
    if canon.category == ERR_APP_NOT_INSTALLED:
        return FailureDiagnosis(FAIL_ENV_DEPENDENCY, False, canon.message, "report_missing_dependency", "clarify_missing_info")
    if canon.category in (ERR_CAPABILITY_UNAVAILABLE, ERR_TOOL_RESOLUTION):
        return FailureDiagnosis(FAIL_TOOL_UNAVAILABLE, True, canon.message, "switch_to_alternative_tool", "retry_or_fallback_tool")
    if canon.category == ERR_PROVIDER_UNAVAILABLE:
        return FailureDiagnosis(FAIL_PROVIDER, canon.retry_safe, canon.message, "switch_provider_or_report", "retry_or_fallback_tool")
    if canon.category == ERR_INVALID_ARGS:
        return FailureDiagnosis(FAIL_INVALID_OUTPUT, False, canon.message, "retry_or_validate", "verify_before_report")
    if canon.category == ERR_PARTIAL_COMPLETION:
        return FailureDiagnosis(FAIL_PARTIAL_EXECUTION, True, canon.message, "preserve_progress_and_continue", "evidence_first")
    if canon.category == ERR_VERIFICATION_FAILURE or "verification" in low or "unverified" in low:
        return FailureDiagnosis(FAIL_VERIFICATION, True, canon.message, "run_independent_check", "verify_before_report")
    return FailureDiagnosis(
        FAIL_STRATEGY, True,
        error_text or "Current strategy did not succeed.",
        "switch_strategy", "retry_or_fallback_tool",
    )


# ---------------------------------------------------------------------------
# Phase 5.9: Evidence-based verification (6-level hierarchy)
# ---------------------------------------------------------------------------

@dataclass
class EvidenceVerification:
    """Structured result distinguishing tool claims from independent proof."""

    level: str
    verified: bool
    tool_reported_success: bool
    result_exists: bool
    meets_requirements: bool
    independently_verified: bool
    evidence: List[str] = field(default_factory=list)
    missing_checks: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "level": self.level,
            "verified": self.verified,
            "tool_reported_success": self.tool_reported_success,
            "result_exists": self.result_exists,
            "meets_requirements": self.meets_requirements,
            "independently_verified": self.independently_verified,
            "evidence": list(self.evidence),
            "missing_checks": list(self.missing_checks),
        }


def verify_with_evidence(
    *,
    attempted: bool = True,
    tool_reported_success: bool = False,
    output: Any = None,
    expected_substrings: Optional[Sequence[str]] = None,
    expected_path: Optional[Path | str] = None,
    independent_check: Optional[Callable[[], bool]] = None,
) -> EvidenceVerification:
    """Verify a task result using the strongest available independent evidence."""
    evidence: List[str] = []
    missing: List[str] = []

    if not attempted:
        return EvidenceVerification(
            level=VER_UNVERIFIED, verified=False,
            tool_reported_success=False, result_exists=False,
            meets_requirements=False, independently_verified=False,
            missing_checks=["Execution not attempted."],
        )

    if tool_reported_success:
        evidence.append("Tool reported success.")
    else:
        missing.append("Tool did not report success.")

    # Result existence check.
    has_output = output is not None and str(output).strip() != ""
    path_exists = False
    file_text = ""
    if expected_path is not None:
        p = Path(expected_path)
        if p.exists() and p.is_file():
            path_exists = True
            evidence.append(f"Expected file exists: {p.name}")
            try:
                file_text = p.read_text(encoding="utf-8", errors="ignore")
            except Exception:
                file_text = ""
        else:
            missing.append(f"Expected file missing: {p.name}")
    result_exists = has_output or path_exists

    # Requirements check.
    meets = False
    req_list = [s for s in (expected_substrings or []) if s]
    if req_list:
        haystack = f"{output or ''}\n{file_text}".lower()
        found = [s for s in req_list if s.lower() in haystack]
        if len(found) == len(req_list):
            meets = True
            evidence.append(f"Output satisfies {len(found)}/{len(req_list)} requirement(s).")
        else:
            missing.append(f"Output satisfied only {len(found)}/{len(req_list)} requirement(s).")
    elif result_exists and tool_reported_success:
        meets = True

    # Independent check (filesystem confirmation OR explicit independent predicate).
    indep_ok = False
    if independent_check is not None:
        try:
            indep_ok = bool(independent_check())
            if indep_ok:
                evidence.append("Independent check predicate returned True.")
            else:
                missing.append("Independent check predicate returned False.")
        except Exception as exc:
            missing.append(f"Independent check raised error: {exc}")
    elif expected_path is not None and path_exists and meets:
        indep_ok = True
        evidence.append("Independently confirmed via filesystem inspection.")
    elif tool_reported_success and not indep_ok:
        missing.append("No independent verification source provided.")

    if indep_ok and meets and result_exists:
        level = VER_INDEPENDENTLY_VERIFIED
    elif meets and result_exists:
        level = VER_MEETS_REQUIREMENTS
    elif result_exists:
        level = VER_RESULT_EXISTS
    elif tool_reported_success:
        level = VER_TOOL_REPORTED
    else:
        level = VER_ATTEMPTED

    return EvidenceVerification(
        level=level,
        verified=(level == VER_INDEPENDENTLY_VERIFIED),
        tool_reported_success=tool_reported_success,
        result_exists=result_exists,
        meets_requirements=meets,
        independently_verified=indep_ok,
        evidence=evidence,
        missing_checks=missing,
    )


# ---------------------------------------------------------------------------
# Phase 5.9: Task progress preservation & reliable runner
# ---------------------------------------------------------------------------

@dataclass
class TaskStepSpec:
    step_id: str
    description: str
    action_fn: Callable[[Dict[str, Any]], Dict[str, Any]]
    fallback_fn: Optional[Callable[[Dict[str, Any]], Dict[str, Any]]] = None
    expected_path: Optional[Path | str] = None
    expected_substrings: List[str] = field(default_factory=list)
    independent_check: Optional[Callable[[], bool]] = None
    requires_approval: bool = False
    approved: bool = False
    max_retries: int = 1


@dataclass
class TaskProgress:
    """Structured, inspectable progress record preserving completed work."""

    task_id: str
    original_goal: str
    interpreted_goal: str
    planned_actions: List[str] = field(default_factory=list)
    completed_actions: List[str] = field(default_factory=list)
    pending_actions: List[str] = field(default_factory=list)
    failed_actions: List[Dict[str, Any]] = field(default_factory=list)
    skipped_actions: List[str] = field(default_factory=list)
    recovery_attempts: int = 0
    verification_evidence: List[Dict[str, Any]] = field(default_factory=list)
    final_outcome: str = "pending"
    verified: bool = False
    confidence: float = 0.0
    uncertainty_notes: List[str] = field(default_factory=list)
    approval_required: bool = False
    approval_obtained: bool = False
    duration_seconds: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "task_id": self.task_id,
            "original_goal": self.original_goal,
            "interpreted_goal": self.interpreted_goal,
            "planned_actions": list(self.planned_actions),
            "completed_actions": list(self.completed_actions),
            "pending_actions": list(self.pending_actions),
            "failed_actions": list(self.failed_actions),
            "skipped_actions": list(self.skipped_actions),
            "recovery_attempts": self.recovery_attempts,
            "verification_evidence": list(self.verification_evidence),
            "final_outcome": self.final_outcome,
            "verified": self.verified,
            "confidence": round(self.confidence, 3),
            "uncertainty_notes": list(self.uncertainty_notes),
            "approval_required": self.approval_required,
            "approval_obtained": self.approval_obtained,
            "duration_seconds": round(self.duration_seconds, 4),
        }


class ReliableTaskRunner:
    """Executes multi-step tasks while preserving progress and enforcing checks."""

    def __init__(self, *, max_total_retries: int = 4) -> None:
        self.max_total_retries = max(0, int(max_total_retries))

    def run(
        self,
        original_goal: str,
        steps: Sequence[TaskStepSpec],
        *,
        interpreted_goal: Optional[str] = None,
        progress: Optional[TaskProgress] = None,
        shared_context: Optional[Dict[str, Any]] = None,
    ) -> TaskProgress:
        t0 = time.monotonic()
        ctx = dict(shared_context or {})
        prog = progress or TaskProgress(
            task_id=f"task_{uuid.uuid4().hex[:8]}",
            original_goal=original_goal,
            interpreted_goal=interpreted_goal or original_goal,
            planned_actions=[s.step_id for s in steps],
            pending_actions=[s.step_id for s in steps],
        )
        already_done: Set[str] = set(prog.completed_actions)
        all_verified = True
        total_retries = 0

        for step in steps:
            if step.step_id in already_done:
                if step.step_id not in prog.skipped_actions:
                    prog.skipped_actions.append(step.step_id)
                continue

            if step.requires_approval and not step.approved:
                prog.approval_required = True
                prog.approval_obtained = False
                prog.failed_actions.append({
                    "step_id": step.step_id,
                    "diagnosis": diagnose_failure_category(
                        "Explicit approval required.", permission_denied=True
                    ).to_dict(),
                })
                prog.final_outcome = "approval_required"
                prog.verified = False
                prog.confidence = 0.2
                prog.uncertainty_notes.append(f"Step '{step.step_id}' paused awaiting user approval.")
                prog.duration_seconds = time.monotonic() - t0
                return prog

            if step.requires_approval and step.approved:
                prog.approval_required = True
                prog.approval_obtained = True

            attempts = 0
            step_ok = False
            last_err = ""
            res: Dict[str, Any] = {}
            while attempts <= step.max_retries and total_retries <= self.max_total_retries:
                attempts += 1
                try:
                    res = step.action_fn(ctx) or {}
                except Exception as exc:
                    res = {"status": "failed", "error": str(exc)}
                if res.get("status", "completed") == "completed":
                    step_ok = True
                    break
                last_err = str(res.get("error") or "step_failed")
                diag = diagnose_failure_category(last_err, status=str(res.get("status", "failed")))
                if not diag.recoverable:
                    break
                if attempts <= step.max_retries and total_retries < self.max_total_retries:
                    prog.recovery_attempts += 1
                    total_retries += 1
                    continue
                break

            # Fallback attempt if primary failed and fallback exists.
            if not step_ok and step.fallback_fn is not None:
                diag = diagnose_failure_category(last_err)
                if diag.recoverable:
                    prog.recovery_attempts += 1
                    try:
                        res = step.fallback_fn(ctx) or {}
                        step_ok = (res.get("status", "completed") == "completed")
                        if not step_ok:
                            last_err = str(res.get("error") or last_err)
                    except Exception as exc:
                        last_err = str(exc)

            if not step_ok:
                diag = diagnose_failure_category(last_err)
                prog.failed_actions.append({"step_id": step.step_id, "diagnosis": diag.to_dict()})
                prog.final_outcome = "partially_completed" if prog.completed_actions else "failed"
                prog.verified = False
                prog.confidence = 0.35 if prog.completed_actions else 0.15
                prog.uncertainty_notes.append(f"Step '{step.step_id}' failed: {diag.category}.")
                prog.duration_seconds = time.monotonic() - t0
                return prog

            ev = verify_with_evidence(
                attempted=True,
                tool_reported_success=True,
                output=res.get("output") or res.get("summary"),
                expected_substrings=step.expected_substrings,
                expected_path=step.expected_path,
                independent_check=step.independent_check,
            )
            prog.verification_evidence.append({"step_id": step.step_id, **ev.to_dict()})
            if not ev.verified:
                all_verified = False
                prog.uncertainty_notes.append(f"Step '{step.step_id}' lacked independent verification ({ev.level}).")
            prog.completed_actions.append(step.step_id)
            already_done.add(step.step_id)
            if step.step_id in prog.pending_actions:
                prog.pending_actions.remove(step.step_id)
            ctx[f"step_{step.step_id}"] = res

        prog.duration_seconds = time.monotonic() - t0
        if all_verified:
            prog.final_outcome = "completed_verified"
            prog.verified = True
            prog.confidence = 0.90
        else:
            prog.final_outcome = "completed_unverified"
            prog.verified = False
            prog.confidence = 0.55
        return prog


# ---------------------------------------------------------------------------
# Phase 6.0: Capability awareness & operational self-assessment
# ---------------------------------------------------------------------------

def _module_installed(name: str) -> bool:
    return importlib.util.find_spec(name) is not None


@dataclass
class CapabilityStatus:
    name: str
    status: str  # one of CAP_*
    detail: str

    def to_dict(self) -> Dict[str, Any]:
        return {"name": self.name, "status": self.status, "detail": self.detail}


def probe_operational_capabilities(
    *,
    ollama_reachable: Optional[bool] = None,
    installed_models: Optional[Sequence[str]] = None,
) -> List[CapabilityStatus]:
    """Honestly probe actual operational capabilities in this environment."""
    models = {m.lower() for m in (installed_models or [])}
    caps: List[CapabilityStatus] = [
        CapabilityStatus("core_orchestrator", CAP_AVAILABLE_TESTED, "Deterministic orchestration, safety, and traces."),
        CapabilityStatus("sqlite_memory_world", CAP_AVAILABLE_TESTED if _module_installed("sqlite3") else CAP_MISSING_OPTIONAL, "SQLite persistent memory and World Model."),
        CapabilityStatus("shadow_world", CAP_SIMULATED_ONLY, "Bounded simulation only (simulated=True, verified=False)."),
        CapabilityStatus("cognitive_loop_strategies", CAP_AVAILABLE_TESTED, "Integrated loop, ExperienceStore, and adaptive strategies."),
        CapabilityStatus("file_and_report_ops", CAP_REQUIRES_APPROVAL, "Read-only safe; organizing/modifying requires user approval."),
        CapabilityStatus("tkinter_desktop_ui", CAP_AVAILABLE_TESTED if _module_installed("tkinter") else CAP_MISSING_OPTIONAL, "Desktop UI framework."),
        CapabilityStatus(
            "ollama_local_text",
            CAP_AVAILABLE_TESTED if (ollama_reachable and any("llama" in m for m in models)) else (CAP_EXTERNAL_UNAVAILABLE if ollama_reachable is False else CAP_REQUIRES_LIVE_ENV),
            "Local Ollama text inference (llama3.2:3b).",
        ),
        CapabilityStatus(
            "ollama_local_vision",
            CAP_AVAILABLE_TESTED if (ollama_reachable and any("moondream" in m for m in models)) else (CAP_EXTERNAL_UNAVAILABLE if ollama_reachable is False else CAP_REQUIRES_LIVE_ENV),
            "Local Ollama vision inference (moondream:latest).",
        ),
        CapabilityStatus(
            "webcam_pyav",
            CAP_AVAILABLE_TESTED if _module_installed("av") else CAP_MISSING_OPTIONAL,
            "DirectShow webcam capture (user-permission gated).",
        ),
        CapabilityStatus(
            "local_ocr",
            CAP_AVAILABLE_TESTED if _module_installed("rapidocr_onnxruntime") else CAP_MISSING_OPTIONAL,
            "RapidOCR ONNX runtime (available in .venv when installed).",
        ),
        CapabilityStatus(
            "playwright_browser",
            CAP_AVAILABLE_UNTESTED if _module_installed("playwright") else CAP_MISSING_OPTIONAL,
            "Optional interactive browser automation.",
        ),
        CapabilityStatus(
            "voice_stt",
            CAP_AVAILABLE_UNTESTED if _module_installed("faster_whisper") else CAP_MISSING_OPTIONAL,
            "Repeat human-speech reliability not yet established.",
        ),
        CapabilityStatus("openai_cloud_api", CAP_API_RESTRICTED, "Previously blocked by insufficient API quota."),
        CapabilityStatus("web_research_live", CAP_EXTERNAL_UNAVAILABLE, "Subject to external DuckDuckGo anti-bot failures."),
    ]
    return caps


class OperationalSelfAssessment:
    """Evidence-backed operational self-assessment derived from real state."""

    def __init__(
        self,
        *,
        capabilities: Optional[Sequence[CapabilityStatus]] = None,
        experience_store: Optional[Any] = None,
        performance_tracker: Optional[Any] = None,
        recent_cycles: Optional[Sequence[Any]] = None,
    ) -> None:
        self.capabilities = list(capabilities) if capabilities is not None else probe_operational_capabilities()
        self.experience_store = experience_store
        self.performance_tracker = performance_tracker
        self.recent_cycles = list(recent_cycles or [])

    def what_can_i_do(self) -> List[str]:
        return [c.name for c in self.capabilities if c.status in (CAP_AVAILABLE_TESTED, CAP_AVAILABLE_UNTESTED)]

    def tested_capabilities(self) -> List[str]:
        return [c.name for c in self.capabilities if c.status == CAP_AVAILABLE_TESTED]

    def supervision_required(self) -> List[str]:
        return [c.name for c in self.capabilities if c.status in (CAP_REQUIRES_APPROVAL, CAP_SIMULATED_ONLY)]

    def blockers_for_task(self, goal_text: str) -> List[str]:
        low = (goal_text or "").lower()
        blockers: List[str] = []
        cap_map = {c.name: c for c in self.capabilities}
        if "openai" in low:
            blockers.append(f"openai_cloud_api: {cap_map['openai_cloud_api'].detail}")
        if any(w in low for w in ("ocr", "label", "read text")) and cap_map["local_ocr"].status == CAP_MISSING_OPTIONAL:
            blockers.append("local_ocr: rapidocr_onnxruntime missing in active Python interpreter.")
        if any(w in low for w in ("click", "playwright", "fill form")) and cap_map["playwright_browser"].status == CAP_MISSING_OPTIONAL:
            blockers.append("playwright_browser: Playwright is not installed.")
        if any(w in low for w in ("research", "search web", "duckduckgo")):
            blockers.append("web_research_live: external search may encounter anti-bot blocks.")
        return blockers

    def relevant_failures(self, query: str) -> List[Dict[str, Any]]:
        if self.experience_store is None or not getattr(self.experience_store, "enabled", False):
            return []
        hits = self.experience_store.retrieve_relevant(query, limit=5)
        return [h for h in hits if h.get("actual_outcome") in ("failure", "blocked_missing_info", "blocked_capability", "timeout")]

    def uncertainties(self) -> List[str]:
        notes = [
            f"{c.name} ({c.status}): {c.detail}"
            for c in self.capabilities
            if c.status in (CAP_MISSING_OPTIONAL, CAP_EXTERNAL_UNAVAILABLE, CAP_API_RESTRICTED, CAP_REQUIRES_LIVE_ENV, CAP_AVAILABLE_UNTESTED)
        ]
        return notes

    def generate_report(self) -> Dict[str, Any]:
        total = len(self.recent_cycles)
        verified_n = sum(1 for c in self.recent_cycles if getattr(c, "verified", False))
        unverified_n = sum(1 for c in self.recent_cycles if getattr(c, "final_outcome", "") == "completed_unverified")
        blocked_n = sum(1 for c in self.recent_cycles if str(getattr(c, "final_outcome", "")).startswith("blocked"))
        recoveries_n = sum(int(getattr(c, "recovery_attempts", 0) or 0) for c in self.recent_cycles)
        return {
            "capabilities": [c.to_dict() for c in self.capabilities],
            "tested_count": len(self.tested_capabilities()),
            "supervision_required": self.supervision_required(),
            "recent_cycles": total,
            "verified_count": verified_n,
            "unverified_count": unverified_n,
            "blocked_count": blocked_n,
            "total_recoveries": recoveries_n,
            "strategy_stats": self.performance_tracker.all_stats() if self.performance_tracker else {},
            "uncertainties": self.uncertainties(),
            "limitations": [
                "Self-assessment reflects active interpreter probes and recorded traces only.",
                "Does not establish general intelligence or unrestricted autonomy.",
            ],
        }

    def format_report(self) -> str:
        r = self.generate_report()
        lines = [
            "AETHRON Operational Self-Assessment",
            f"Tested capabilities: {r['tested_count']} / {len(r['capabilities'])}",
            f"Supervision required: {', '.join(r['supervision_required']) or 'none'}",
            f"Recent cycles: {r['recent_cycles']} (verified={r['verified_count']}, unverified={r['unverified_count']}, blocked={r['blocked_count']}, recoveries={r['total_recoveries']})",
            f"Active uncertainties/blockers: {len(r['uncertainties'])}",
        ]
        return "\n".join(lines)
