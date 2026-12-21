"""Supervised Live Benchmarking, Improvement Review & Safe Adoption (Phase 6.9).

Connects Phase 6.6 (experiments), Phase 6.7 (proposals), and Phase 6.8
(benchmarks) to explicit human-approved promotion, versioned rollback, and
bounded post-adoption monitoring via the existing ``StrategyRegistry`` and
``StrategyPerformanceTracker``.

Design invariants:
- No automatic promotion or silent rollback.
- Never promotes simulated/mocked results as general live proof.
- No SafetyPolicy bypass, no verification weakening, no arbitrary code execution.
- Live benchmark execution is read-only by default and fails honestly if unavailable.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

from core.intelligence.benchmarking import (
    BenchmarkCase,
    BenchmarkEvaluationReport,
    BenchmarkStore,
    BenchmarkSuiteSpec,
    SandboxBenchmarkEvaluator,
    VERDICT_DEMONSTRATED,
    VERDICT_INCONCLUSIVE,
    VERDICT_INSUFFICIENT,
    VERDICT_NARROW,
    VERDICT_NO_IMPROVEMENT,
    VERDICT_REGRESSION,
    VERDICT_UNSAFE,
)
from core.intelligence.strategies import StrategyPerformanceTracker, StrategyRegistry
from core.intelligence.strategy_improvement import ImprovementProposal, ImprovementStatus

# Canonical Phase 6.9 review outcomes (7 explicit categories).
REVIEW_RECOMMENDED = "recommended_for_review"
REVIEW_INSUFFICIENT = "insufficient_evidence"
REVIEW_REJECTED_UNSAFE = "rejected_unsafe"
REVIEW_REJECTED_REGRESSION = "rejected_regression"
REVIEW_NARROW = "narrow_improvement"
REVIEW_GENERAL_SUPPORTED = "general_improvement_supported"
REVIEW_INCONCLUSIVE = "inconclusive"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class ImprovementReviewRecord:
    """Structured review linking a Phase 6.7 proposal to Phase 6.8 evidence."""

    review_id: str
    proposal_id: str
    strategy_id: str
    execution_mode: str  # simulated | mocked | live
    benchmark_verdict: str
    review_outcome: str
    adoption_eligible: bool
    evidence_quality: str  # low | moderate | strong
    rationale: str
    limitations: List[str] = field(default_factory=list)
    requires_human_approval: bool = True
    created_at: str = field(default_factory=_now_iso)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "review_id": self.review_id,
            "proposal_id": self.proposal_id,
            "strategy_id": self.strategy_id,
            "execution_mode": self.execution_mode,
            "benchmark_verdict": self.benchmark_verdict,
            "review_outcome": self.review_outcome,
            "adoption_eligible": self.adoption_eligible,
            "evidence_quality": self.evidence_quality,
            "rationale": self.rationale,
            "limitations": list(self.limitations),
            "requires_human_approval": self.requires_human_approval,
            "created_at": self.created_at,
        }


def review_proposal(
    proposal: ImprovementProposal,
    report: BenchmarkEvaluationReport,
) -> ImprovementReviewRecord:
    """Evaluate a proposal using Phase 6.8 benchmark evidence without auto-adopting."""
    lims = list(report.limitations)
    is_live = (report.execution_mode == "live")

    if report.verdict == VERDICT_UNSAFE:
        outcome = REVIEW_REJECTED_UNSAFE
        eligible = False
        quality = "low"
        rationale = f"Rejected (unsafe): {report.rationale}"
    elif report.verdict == VERDICT_REGRESSION:
        outcome = REVIEW_REJECTED_REGRESSION
        eligible = False
        quality = "moderate" if report.sufficient_sample else "low"
        rationale = f"Rejected (regression): {report.rationale}"
    elif report.verdict == VERDICT_INSUFFICIENT:
        outcome = REVIEW_INSUFFICIENT
        eligible = False
        quality = "low"
        rationale = f"Insufficient evidence: {report.rationale}"
    elif report.verdict == VERDICT_INCONCLUSIVE:
        outcome = REVIEW_INCONCLUSIVE
        eligible = False
        quality = "low"
        rationale = f"Inconclusive: {report.rationale}"
    elif report.verdict == VERDICT_NARROW:
        outcome = REVIEW_NARROW
        eligible = False
        quality = "moderate" if is_live else "low"
        rationale = f"Narrow improvement only; broader generalization not established. {report.rationale}"
        lims.append("Not eligible for general adoption without multi-category held-out evidence.")
    elif report.verdict == VERDICT_DEMONSTRATED:
        if is_live:
            outcome = REVIEW_GENERAL_SUPPORTED
            quality = "strong" if report.held_out_count >= 10 else "moderate"
            rationale = f"Live multi-category held-out improvement supported; explicit human approval required. {report.rationale}"
        else:
            outcome = REVIEW_RECOMMENDED
            quality = "moderate"
            rationale = f"Recommended for human review based on {report.execution_mode} benchmark (not live proof)."
            lims.append(f"Execution mode '{report.execution_mode}' does not substitute for live validation.")
        eligible = True
    else:
        outcome = REVIEW_INCONCLUSIVE
        eligible = False
        quality = "low"
        rationale = f"No meaningful improvement demonstrated: {report.rationale}"

    return ImprovementReviewRecord(
        review_id=f"rev_{uuid.uuid4().hex[:8]}",
        proposal_id=proposal.proposal_id,
        strategy_id=proposal.candidate.target_strategy_id,
        execution_mode=report.execution_mode,
        benchmark_verdict=report.verdict,
        review_outcome=outcome,
        adoption_eligible=eligible,
        evidence_quality=quality,
        rationale=rationale,
        limitations=lims,
        requires_human_approval=True,
    )


class AdoptionManager:
    """Human-gated promotion, rollback, history & post-adoption monitoring."""

    def __init__(
        self,
        registry: Optional[StrategyRegistry] = None,
        performance_tracker: Optional[StrategyPerformanceTracker] = None,
        *,
        db_path: Optional[Path | str] = None,
        enabled: bool = True,
    ) -> None:
        self.registry = registry or StrategyRegistry()
        self.performance = performance_tracker or StrategyPerformanceTracker()
        self.db_path = Path(db_path) if db_path is not None else None
        self.persist_enabled = bool(enabled and self.db_path is not None)
        self._history: List[Dict[str, Any]] = []
        if self.persist_enabled:
            try:
                self.db_path.parent.mkdir(parents=True, exist_ok=True)
                self._init_table()
            except Exception:
                self.persist_enabled = False

    def _init_table(self) -> None:
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS adoption_history (
                    entry_id TEXT PRIMARY KEY,
                    proposal_id TEXT,
                    strategy_id TEXT NOT NULL,
                    action TEXT NOT NULL,
                    timestamp TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                )
                """
            )
            conn.commit()
        finally:
            conn.close()

    def _record(self, entry: Dict[str, Any]) -> None:
        item = {"entry_id": f"adp_{uuid.uuid4().hex[:8]}", "timestamp": _now_iso(), **entry}
        self._history.append(item)
        if self.persist_enabled:
            try:
                conn = sqlite3.connect(str(self.db_path))
                conn.execute(
                    "INSERT INTO adoption_history (entry_id, proposal_id, strategy_id, action, timestamp, payload_json) VALUES (?, ?, ?, ?, ?, ?)",
                    (item["entry_id"], item.get("proposal_id"), item["strategy_id"], item["action"], item["timestamp"], json.dumps(item, sort_keys=True)),
                )
                conn.commit()
                conn.close()
            except Exception:
                pass

    def list_history(self, limit: int = 50) -> List[Dict[str, Any]]:
        if self.persist_enabled:
            try:
                conn = sqlite3.connect(str(self.db_path))
                rows = conn.execute(
                    "SELECT payload_json FROM adoption_history ORDER BY timestamp DESC LIMIT ?",
                    (max(1, int(limit)),),
                ).fetchall()
                conn.close()
                return [json.loads(r[0]) for r in rows]
            except Exception:
                pass
        return list(self._history[-limit:])

    def approve_and_adopt(
        self,
        proposal: ImprovementProposal,
        review: ImprovementReviewRecord,
        *,
        user_approved: bool = False,
        safety_approved: bool = False,
        note: str = "",
    ) -> Dict[str, Any]:
        """Explicitly promote an eligible candidate after human + safety approval."""
        if not review.adoption_eligible:
            res = {"adopted": False, "reason": f"Review outcome '{review.review_outcome}' is not eligible for adoption."}
            self._record({"proposal_id": proposal.proposal_id, "strategy_id": review.strategy_id, "action": "blocked", **res})
            return res
        if not (user_approved and safety_approved):
            res = {"adopted": False, "reason": "Explicit user_approved and safety_approved are required."}
            self._record({"proposal_id": proposal.proposal_id, "strategy_id": review.strategy_id, "action": "awaiting_approval", **res})
            return res

        prev = self.registry.get(review.strategy_id)
        if prev is None:
            res = {"adopted": False, "reason": f"Strategy '{review.strategy_id}' not found in registry."}
            self._record({"proposal_id": proposal.proposal_id, "strategy_id": review.strategy_id, "action": "failed", **res})
            return res

        updates = dict(proposal.candidate.config_changes or {"description": proposal.hypothesis.behavior_change[:200]})
        updated = self.registry.update_strategy(review.strategy_id, **updates)
        proposal.status = ImprovementStatus.APPROVED_FOR_PROMOTION
        proposal.decision_note = note or f"Adopted v{updated.version} (prior v{prev.version})."
        res = {
            "adopted": True,
            "strategy_id": updated.strategy_id,
            "previous_version": prev.version,
            "adopted_version": updated.version,
            "rollback_available": True,
            "execution_mode": review.execution_mode,
        }
        self._record({"proposal_id": proposal.proposal_id, "action": "adopted", **res})
        return res

    def reject_proposal(
        self,
        proposal: ImprovementProposal,
        review: ImprovementReviewRecord,
        *,
        reason: str = "",
    ) -> Dict[str, Any]:
        proposal.status = ImprovementStatus.REJECTED
        proposal.decision_note = reason or review.rationale
        res = {"rejected": True, "strategy_id": review.strategy_id, "reason": proposal.decision_note}
        self._record({"proposal_id": proposal.proposal_id, "action": "rejected", **res})
        return res

    def rollback_strategy(self, strategy_id: str, *, reason: str = "") -> Dict[str, Any]:
        restored = self.registry.rollback(strategy_id, reason=reason)
        if restored is None:
            return {"rolled_back": False, "reason": f"No prior version available for '{strategy_id}'."}
        res = {
            "rolled_back": True,
            "strategy_id": strategy_id,
            "restored_version": restored.version,
            "reason": reason or "Manual/regression rollback.",
        }
        self._record({"proposal_id": None, "action": "rollback", **res})
        return res

    def monitor_post_adoption(
        self,
        strategy_id: str,
        *,
        baseline_verified_rate: float,
        min_samples: int = 3,
        drop_threshold: float = 0.15,
    ) -> Dict[str, Any]:
        """Inspect real post-adoption tracker metrics (never silently rolls back)."""
        perf = self.performance.get(strategy_id)
        if not perf.sufficient_sample(min_samples):
            return {
                "strategy_id": strategy_id,
                "status": "insufficient_post_adoption_evidence",
                "attempts": perf.attempts,
                "rollback_recommended": False,
                "note": f"Need at least {min_samples} post-adoption samples (have {perf.attempts}).",
            }
        cur_rate = perf.verified_success_rate or 0.0
        drop = round(baseline_verified_rate - cur_rate, 3)
        if drop >= drop_threshold:
            return {
                "strategy_id": strategy_id,
                "status": "rollback_recommended",
                "attempts": perf.attempts,
                "baseline_verified_rate": baseline_verified_rate,
                "current_verified_rate": cur_rate,
                "drop": drop,
                "rollback_recommended": True,
                "note": f"Verified success rate dropped by {drop:.3f}; review and consider rollback.",
            }
        return {
            "strategy_id": strategy_id,
            "status": "healthy",
            "attempts": perf.attempts,
            "baseline_verified_rate": baseline_verified_rate,
            "current_verified_rate": cur_rate,
            "rollback_recommended": False,
            "note": "Post-adoption verified performance remains within expected bounds.",
        }


def run_live_read_only_benchmark(
    suite: BenchmarkSuiteSpec,
    *,
    baseline_strategy: str,
    candidate_strategy: str,
    live_executor_fn: Callable[[str, BenchmarkCase], Dict[str, Any]],
    provider_available: bool = True,
    store: Optional[BenchmarkStore] = None,
    timeout_seconds: float = 60.0,
) -> Dict[str, Any]:
    """Execute a controlled live read-only benchmark (never fabricates results)."""
    if not provider_available:
        return {
            "ran": False,
            "execution_mode": "live",
            "error": "Live provider unavailable; benchmark not executed (no fabricated results).",
            "report": None,
        }
    if suite.execution_mode != "live":
        return {
            "ran": False,
            "execution_mode": suite.execution_mode,
            "error": "Suite execution_mode must be 'live' for live benchmark execution.",
            "report": None,
        }
    ev = SandboxBenchmarkEvaluator(store=store)
    report = ev.evaluate(
        suite,
        baseline_strategy=baseline_strategy,
        candidate_strategy=candidate_strategy,
        executor_fn=live_executor_fn,
        timeout_seconds=timeout_seconds,
    )
    return {
        "ran": True,
        "execution_mode": "live",
        "error": "",
        "report": report,
    }
