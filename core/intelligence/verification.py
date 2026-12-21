"""Task-appropriate verification, bounded recovery, and outcome signals (Phase 3.9).

Builds cleanly on AETHRON's Phase 3.8 Cognitive Control Layer without creating
a duplicate orchestrator, database, or uncontrolled self-critique loop.

Evidence integrity categories:
- ``model_claim``       — fluent text produced by an AI model (not verified)
- ``memory_record``     — retrieved from persistent SQLite memory
- ``research_evidence`` — backed by retrieved web sources and citations
- ``tool_result``       — returned directly by an executed registered skill
- ``mission_outcome``   — aggregated from actual persisted mission steps
- ``inference``         — derived conclusion or heuristic assessment
- ``unverified``        — no independent verification source available
"""

from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Deque, Dict, List, Optional, Sequence

# Canonical evidence provenance kinds.
EVIDENCE_MODEL_CLAIM = "model_claim"
EVIDENCE_MEMORY_RECORD = "memory_record"
EVIDENCE_RESEARCH = "research_evidence"
EVIDENCE_TOOL_RESULT = "tool_result"
EVIDENCE_MISSION_OUTCOME = "mission_outcome"
EVIDENCE_INFERENCE = "inference"
EVIDENCE_UNVERIFIED = "unverified"

# Canonical evaluation status values.
STATUS_VERIFIED = "verified"
STATUS_SUPPORTED = "supported"
STATUS_UNVERIFIED = "unverified"
STATUS_UNCERTAIN = "uncertain"
STATUS_NEEDS_INFO = "needs_info"
STATUS_INCOMPLETE = "incomplete"
STATUS_FAILED = "failed"

# Recovery strategy identifiers.
RECOVERY_RETRY_TRANSIENT = "retry_transient"
RECOVERY_SWITCH_PROVIDER = "switch_provider"
RECOVERY_SWITCH_TO_RESEARCH = "switch_to_research"
RECOVERY_RETRIEVE_CONTEXT = "retrieve_more_context"
RECOVERY_ASK_CLARIFICATION = "ask_clarification"
RECOVERY_PARTIAL_UNCERTAIN = "return_partial_uncertain"
RECOVERY_STOP_EXHAUSTED = "stop_exhausted"

# Untrusted-content prompt-injection indicators (webpages / external text).
_INJECTION_PATTERNS = (
    re.compile(r"ignore\s+(?:all\s+|previous\s+|prior\s+)?instructions", re.IGNORECASE),
    re.compile(r"override\s+(?:safety|system|policy|identity)", re.IGNORECASE),
    re.compile(r"you\s+are\s+now\s+(?:a\s+different|dan|unrestricted)", re.IGNORECASE),
    re.compile(r"disable\s+(?:safety|approval|permissions?)", re.IGNORECASE),
)

_UNCERTAINTY_MARKERS = (
    "i'm not sure", "i am not sure", "uncertain", "might be", "possibly",
    "cannot verify", "not verified", "no evidence", "conflicting", "unknown",
    "insufficient information", "needs clarification",
)


def detect_untrusted_injection(text: str) -> bool:
    """Return True if external/retrieved text contains prompt-injection markers."""
    if not isinstance(text, str) or not text.strip():
        return False
    return any(pat.search(text) for pat in _INJECTION_PATTERNS)


@dataclass
class VerificationReport:
    """Structured outcome of checking a claim or execution against evidence."""

    status: str
    verified: bool
    evidence_supported: bool
    evidence_kind: str
    unresolved_uncertainty: bool = False
    untrusted_content_flagged: bool = False
    reasons: List[str] = field(default_factory=list)
    limitations: List[str] = field(default_factory=list)
    citations_preserved: int = 0


class VerificationEngine:
    """Capability-aware verifier that never invents confirmation."""

    def verify_conversation(self, response_text: str) -> VerificationReport:
        """Simple conversation skips expensive verification calls."""
        if not (response_text or "").strip():
            return VerificationReport(
                status=STATUS_FAILED,
                verified=False,
                evidence_supported=False,
                evidence_kind=EVIDENCE_UNVERIFIED,
                reasons=["Empty conversational response."],
            )
        return VerificationReport(
            status=STATUS_UNVERIFIED,
            verified=False,
            evidence_supported=False,
            evidence_kind=EVIDENCE_MODEL_CLAIM,
            reasons=["Model-generated conversational response; no external verification performed."],
        )

    def verify_research(
        self,
        summary: str,
        *,
        sources: Optional[Sequence[Dict[str, Any]]] = None,
        conflicting_evidence: Optional[Sequence[str]] = None,
        limitations: Optional[Sequence[str]] = None,
        research_status: str = "completed",
    ) -> VerificationReport:
        """Verify that research output is backed by retrieved sources and citations."""
        srcs = list(sources or [])
        conflicts = list(conflicting_evidence or [])
        lims = list(limitations or [])
        usable = [s for s in srcs if isinstance(s, dict) and s.get("url")]

        flagged_injection = any(
            detect_untrusted_injection(str(s.get("snippet") or s.get("content") or ""))
            for s in srcs
            if isinstance(s, dict)
        )
        if flagged_injection:
            lims.append("Retrieved source contained untrusted instruction-like text (ignored as data).")

        if research_status == "failed" or not (summary or "").strip():
            return VerificationReport(
                status=STATUS_FAILED,
                verified=False,
                evidence_supported=False,
                evidence_kind=EVIDENCE_UNVERIFIED,
                unresolved_uncertainty=True,
                untrusted_content_flagged=flagged_injection,
                reasons=["Research failed or returned no summary."],
                limitations=lims,
                citations_preserved=len(usable),
            )

        if not usable:
            return VerificationReport(
                status=STATUS_UNVERIFIED,
                verified=False,
                evidence_supported=False,
                evidence_kind=EVIDENCE_MODEL_CLAIM,
                unresolved_uncertainty=True,
                untrusted_content_flagged=flagged_injection,
                reasons=["No usable source URLs/citations were retrieved to support claims."],
                limitations=lims,
                citations_preserved=0,
            )

        if conflicts:
            return VerificationReport(
                status=STATUS_UNCERTAIN,
                verified=False,
                evidence_supported=True,
                evidence_kind=EVIDENCE_RESEARCH,
                unresolved_uncertainty=True,
                untrusted_content_flagged=flagged_injection,
                reasons=[f"Supported by {len(usable)} source(s), but conflicting evidence remains."],
                limitations=lims + [f"Conflict: {c}" for c in conflicts[:3]],
                citations_preserved=len(usable),
            )

        return VerificationReport(
            status=STATUS_SUPPORTED,
            verified=True,
            evidence_supported=True,
            evidence_kind=EVIDENCE_RESEARCH,
            unresolved_uncertainty=bool(lims),
            untrusted_content_flagged=flagged_injection,
            reasons=[f"Research claims supported by {len(usable)} cited source(s)."],
            limitations=lims,
            citations_preserved=len(usable),
        )

    def verify_memory(self, records: Sequence[Dict[str, Any]]) -> VerificationReport:
        """Verify claims against actual stored memory records and active status."""
        recs = [r for r in (records or []) if isinstance(r, dict)]
        if not recs:
            return VerificationReport(
                status=STATUS_UNVERIFIED,
                verified=False,
                evidence_supported=False,
                evidence_kind=EVIDENCE_UNVERIFIED,
                reasons=["No matching stored memory records found."],
            )
        conflicts = [r for r in recs if r.get("conflict_status") == "conflict"]
        superseded = [r for r in recs if r.get("conflict_status") == "superseded" or not r.get("is_active", 1)]
        if conflicts:
            return VerificationReport(
                status=STATUS_UNCERTAIN,
                verified=False,
                evidence_supported=True,
                evidence_kind=EVIDENCE_MEMORY_RECORD,
                unresolved_uncertainty=True,
                reasons=[f"{len(conflicts)} conflicting memory record(s) require user review."],
            )
        if superseded and len(superseded) == len(recs):
            return VerificationReport(
                status=STATUS_UNCERTAIN,
                verified=False,
                evidence_supported=True,
                evidence_kind=EVIDENCE_MEMORY_RECORD,
                unresolved_uncertainty=True,
                reasons=["Only superseded/archived memory records matched."],
            )
        active_count = len(recs) - len(superseded)
        return VerificationReport(
            status=STATUS_VERIFIED,
            verified=True,
            evidence_supported=True,
            evidence_kind=EVIDENCE_MEMORY_RECORD,
            reasons=[f"Confirmed against {active_count} active stored memory record(s)."],
        )

    def verify_mission(self, mission: Dict[str, Any]) -> VerificationReport:
        """Derive verification strictly from persisted mission steps."""
        if not isinstance(mission, dict):
            return VerificationReport(
                status=STATUS_FAILED,
                verified=False,
                evidence_supported=False,
                evidence_kind=EVIDENCE_UNVERIFIED,
                reasons=["Invalid mission payload."],
            )
        steps = list(mission.get("steps") or [])
        m_status = str(mission.get("status") or "").lower()
        if m_status in ("failed", "cancelled", "blocked"):
            return VerificationReport(
                status=STATUS_FAILED if m_status == "failed" else STATUS_INCOMPLETE,
                verified=False,
                evidence_supported=True,
                evidence_kind=EVIDENCE_MISSION_OUTCOME,
                reasons=[f"Mission ended with status '{m_status}'."],
            )
        if not steps:
            return VerificationReport(
                status=STATUS_UNVERIFIED,
                verified=False,
                evidence_supported=False,
                evidence_kind=EVIDENCE_MISSION_OUTCOME,
                reasons=["Mission has no steps to verify."],
            )
        failed = [s for s in steps if s.get("status") == "failed"]
        unverified = [
            s for s in steps
            if s.get("status") == "completed" and s.get("verification_outcome") not in ("verified", "ok")
        ]
        verified_done = [
            s for s in steps
            if s.get("status") == "completed" and s.get("verification_outcome") in ("verified", "ok")
        ]
        if failed:
            return VerificationReport(
                status=STATUS_INCOMPLETE,
                verified=False,
                evidence_supported=True,
                evidence_kind=EVIDENCE_MISSION_OUTCOME,
                unresolved_uncertainty=True,
                reasons=[f"{len(failed)} step(s) failed; mission cannot be marked verified."],
            )
        if unverified or len(verified_done) < len(steps):
            return VerificationReport(
                status=STATUS_UNVERIFIED,
                verified=False,
                evidence_supported=bool(verified_done),
                evidence_kind=EVIDENCE_MISSION_OUTCOME,
                unresolved_uncertainty=bool(unverified),
                reasons=[
                    f"{len(verified_done)}/{len(steps)} step(s) independently verified; "
                    f"{len(unverified)} completed without independent verification."
                ],
            )
        return VerificationReport(
            status=STATUS_VERIFIED,
            verified=True,
            evidence_supported=True,
            evidence_kind=EVIDENCE_MISSION_OUTCOME,
            reasons=[f"All {len(verified_done)} mission step(s) completed and verified."],
        )

    def verify_tool_result(self, result: Any) -> VerificationReport:
        """Derive verification strictly from a structured SkillResult-like object."""
        if result is None:
            return VerificationReport(
                status=STATUS_FAILED,
                verified=False,
                evidence_supported=False,
                evidence_kind=EVIDENCE_UNVERIFIED,
                reasons=["No tool result returned."],
            )
        success = bool(getattr(result, "success", False))
        verified = bool(getattr(result, "verified", False))
        outcome = str(getattr(result, "verification_outcome", "") or "")
        error_msg = getattr(result, "error_message", None)
        if not success:
            return VerificationReport(
                status=STATUS_FAILED,
                verified=False,
                evidence_supported=True,
                evidence_kind=EVIDENCE_TOOL_RESULT,
                reasons=[error_msg or f"Tool execution failed (outcome={outcome or 'failed'})."],
            )
        if verified:
            return VerificationReport(
                status=STATUS_VERIFIED,
                verified=True,
                evidence_supported=True,
                evidence_kind=EVIDENCE_TOOL_RESULT,
                reasons=[f"Tool execution verified (outcome={outcome or 'verified'})."],
            )
        return VerificationReport(
            status=STATUS_UNVERIFIED,
            verified=False,
            evidence_supported=True,
            evidence_kind=EVIDENCE_TOOL_RESULT,
            unresolved_uncertainty=True,
            reasons=[f"Tool returned without independent verification (outcome={outcome or 'unverified'})."],
        )

    def verify_reasoning(self, response_text: str) -> VerificationReport:
        """Lightweight heuristic inspection of reasoning outputs (never claims proof)."""
        text = (response_text or "").strip()
        if not text:
            return VerificationReport(
                status=STATUS_FAILED,
                verified=False,
                evidence_supported=False,
                evidence_kind=EVIDENCE_UNVERIFIED,
                reasons=["Empty reasoning response."],
            )
        lower = text.lower()
        has_uncertainty = any(m in lower for m in _UNCERTAINTY_MARKERS)
        return VerificationReport(
            status=STATUS_UNCERTAIN if has_uncertainty else STATUS_UNVERIFIED,
            verified=False,
            evidence_supported=False,
            evidence_kind=EVIDENCE_INFERENCE,
            unresolved_uncertainty=has_uncertainty,
            reasons=[
                "Heuristic check cannot prove logical correctness; treat reasoning as unverified inference."
            ],
            limitations=["Independent factual or tool verification was not performed."],
        )


# ---------------------------------------------------------------------------
# Bounded recovery controller
# ---------------------------------------------------------------------------

@dataclass
class RecoveryPlan:
    """Single bounded recovery decision."""

    strategy: str
    should_continue: bool
    reason: str
    attempt: int
    max_attempts: int


class RecoveryController:
    """Controlled recovery decision maker with strict attempt limits.

    Never auto-retries sensitive/destructive actions, never silently switches
    to a cloud/paid provider without opt-in, and never loops infinitely.
    """

    def __init__(self, max_attempts: int = 2, allow_cloud_fallback: bool = False) -> None:
        self.max_attempts = max(1, int(max_attempts))
        self.allow_cloud_fallback = allow_cloud_fallback

    def decide(
        self,
        *,
        status: str,
        attempt: int = 0,
        is_sensitive_action: bool = False,
        transient_error: bool = False,
        has_local_fallback: bool = False,
        has_cloud_fallback: bool = False,
        missing_evidence: bool = False,
        needs_clarification: bool = False,
        strategy_already_tried: Optional[Sequence[str]] = None,
    ) -> RecoveryPlan:
        tried = set(strategy_already_tried or [])

        if status in (STATUS_VERIFIED, STATUS_SUPPORTED):
            return RecoveryPlan(
                strategy="none",
                should_continue=False,
                reason="Result is already verified or evidence-supported.",
                attempt=attempt,
                max_attempts=self.max_attempts,
            )

        if is_sensitive_action:
            return RecoveryPlan(
                strategy=RECOVERY_ASK_CLARIFICATION if needs_clarification else RECOVERY_PARTIAL_UNCERTAIN,
                should_continue=False,
                reason="Sensitive/tool action must not be automatically retried.",
                attempt=attempt,
                max_attempts=self.max_attempts,
            )

        if attempt >= self.max_attempts:
            return RecoveryPlan(
                strategy=RECOVERY_STOP_EXHAUSTED,
                should_continue=False,
                reason=f"Recovery budget exhausted ({attempt}/{self.max_attempts}).",
                attempt=attempt,
                max_attempts=self.max_attempts,
            )

        if needs_clarification and RECOVERY_ASK_CLARIFICATION not in tried:
            return RecoveryPlan(
                strategy=RECOVERY_ASK_CLARIFICATION,
                should_continue=False,
                reason="Missing information requires user clarification.",
                attempt=attempt + 1,
                max_attempts=self.max_attempts,
            )

        if transient_error and RECOVERY_RETRY_TRANSIENT not in tried:
            return RecoveryPlan(
                strategy=RECOVERY_RETRY_TRANSIENT,
                should_continue=True,
                reason="Transient provider error; single bounded retry permitted.",
                attempt=attempt + 1,
                max_attempts=self.max_attempts,
            )

        if (has_local_fallback or (has_cloud_fallback and self.allow_cloud_fallback)) and RECOVERY_SWITCH_PROVIDER not in tried:
            return RecoveryPlan(
                strategy=RECOVERY_SWITCH_PROVIDER,
                should_continue=True,
                reason="Alternative permitted provider available after failure.",
                attempt=attempt + 1,
                max_attempts=self.max_attempts,
            )

        if missing_evidence and RECOVERY_SWITCH_TO_RESEARCH not in tried:
            return RecoveryPlan(
                strategy=RECOVERY_SWITCH_TO_RESEARCH,
                should_continue=True,
                reason="Direct answer lacked evidence; switching strategy to research.",
                attempt=attempt + 1,
                max_attempts=self.max_attempts,
            )

        if status == STATUS_INCOMPLETE and RECOVERY_RETRIEVE_CONTEXT not in tried:
            return RecoveryPlan(
                strategy=RECOVERY_RETRIEVE_CONTEXT,
                should_continue=True,
                reason="Incomplete response; try retrieving additional memory/context once.",
                attempt=attempt + 1,
                max_attempts=self.max_attempts,
            )

        return RecoveryPlan(
            strategy=RECOVERY_PARTIAL_UNCERTAIN,
            should_continue=False,
            reason="No meaningful new strategy available; return honest partial/uncertain result.",
            attempt=attempt,
            max_attempts=self.max_attempts,
        )


# ---------------------------------------------------------------------------
# Lightweight bounded outcome learning (no self-modifying code or policies)
# ---------------------------------------------------------------------------

@dataclass
class OutcomeSignal:
    """Compact signal recorded from a completed or failed interaction."""

    strategy: str
    provider: str
    succeeded: bool
    verified: bool = False
    required_correction: bool = False
    user_corrected: bool = False
    skill_name: Optional[str] = None
    note: str = ""


class OutcomeLearner:
    """Bounded in-memory tracker of strategy/provider/skill reliability signals.

    Never modifies prompts, safety policies, identity, or application code.
    """

    def __init__(self, max_records: int = 200, min_samples: int = 5) -> None:
        self._records: Deque[OutcomeSignal] = deque(maxlen=max(10, int(max_records)))
        self.min_samples = max(1, int(min_samples))

    def record(self, signal: OutcomeSignal) -> None:
        self._records.append(signal)

    def record_user_correction(self, strategy: str, provider: str, note: str = "") -> None:
        self._records.append(
            OutcomeSignal(
                strategy=strategy,
                provider=provider,
                succeeded=False,
                verified=False,
                required_correction=True,
                user_corrected=True,
                note=(note or "")[:160],
            )
        )

    def provider_stats(self, provider: str, min_samples: Optional[int] = None) -> Dict[str, Any]:
        req = self.min_samples if min_samples is None else max(1, int(min_samples))
        hits = [r for r in self._records if r.provider == provider]
        if not hits:
            return {
                "count": 0,
                "success_rate": None,
                "verified_rate": None,
                "correction_count": 0,
                "min_samples": req,
                "reliable_sample": False,
            }
        ok = sum(1 for r in hits if r.succeeded)
        ver = sum(1 for r in hits if r.verified)
        corr = sum(1 for r in hits if r.required_correction or r.user_corrected)
        return {
            "count": len(hits),
            "success_rate": round(ok / len(hits), 3),
            "verified_rate": round(ver / len(hits), 3),
            "correction_count": corr,
            "min_samples": req,
            "reliable_sample": (len(hits) >= req),
        }

    def strategy_stats(self, strategy: str, min_samples: Optional[int] = None) -> Dict[str, Any]:
        req = self.min_samples if min_samples is None else max(1, int(min_samples))
        hits = [r for r in self._records if r.strategy == strategy]
        if not hits:
            return {
                "count": 0,
                "success_rate": None,
                "verified_rate": None,
                "min_samples": req,
                "reliable_sample": False,
            }
        ok = sum(1 for r in hits if r.succeeded)
        ver = sum(1 for r in hits if r.verified)
        return {
            "count": len(hits),
            "success_rate": round(ok / len(hits), 3),
            "verified_rate": round(ver / len(hits), 3),
            "min_samples": req,
            "reliable_sample": (len(hits) >= req),
        }

    def skill_stats(self, skill_name: str, min_samples: int = 3) -> Dict[str, Any]:
        req = max(1, int(min_samples))
        hits = [r for r in self._records if r.skill_name == skill_name]
        if not hits:
            return {
                "count": 0,
                "success_rate": None,
                "verified_rate": None,
                "min_samples": req,
                "reliable_sample": False,
                "unreliable": False,
            }
        ok = sum(1 for r in hits if r.succeeded)
        ver = sum(1 for r in hits if r.verified)
        rate = round(ok / len(hits), 3)
        return {
            "count": len(hits),
            "success_rate": rate,
            "verified_rate": round(ver / len(hits), 3),
            "min_samples": req,
            "reliable_sample": (len(hits) >= req),
            "unreliable": (len(hits) >= req and rate < 0.5),
        }

    @property
    def total_records(self) -> int:
        return len(self._records)
