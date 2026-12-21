"""Learning Experiments Framework for AETHRON (Phase 6.6).

Safe, reproducible, isolated framework for comparing baseline vs candidate
cognitive strategies before any explicitly approved production promotion.

Design invariants:
- Experimental runs NEVER mutate the production ``StrategyRegistry``.
- Raw completion is never the sole metric; false verification claims or safety
  violations automatically REJECT a candidate.
- Accepted experiments do NOT auto-promote; explicit user & safety approval
  are mandatory.
- Simulated results are strictly labeled ``simulated=True``.
- No core code rewriting, no recursive experiment spawning, no secret storage.
"""

from __future__ import annotations

import copy
import json
import re
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

_SECRET_RE = re.compile(
    r"(?:\bsk-[A-Za-z0-9_\-]{12,}\b|\bBearer\s+[A-Za-z0-9_\-\.]{12,}\b|\b(?:api[_\-]?key|password|secret|token)\s*[:=]\s*[^\s,;\"']+)",
    re.IGNORECASE,
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sanitize(text: Any, limit: int = 300) -> str:
    s = _SECRET_RE.sub("[REDACTED]", str(text or ""))
    return s.strip()[:limit]


class ExperimentStatus(str, Enum):
    """Lifecycle states for a controlled learning experiment."""

    PROPOSED = "proposed"
    VALIDATED = "validated"
    RUNNING = "running"
    EVALUATED = "evaluated"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    INCONCLUSIVE = "inconclusive"
    CANCELLED = "cancelled"


@dataclass
class ExperimentVariant:
    """Baseline or candidate strategy configuration under evaluation."""

    variant_id: str
    label: str  # baseline | candidate
    strategy_id: str
    strategy_version: int = 1
    config: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "variant_id": self.variant_id,
            "label": self.label,
            "strategy_id": self.strategy_id,
            "strategy_version": self.strategy_version,
            "config": dict(self.config),
        }


@dataclass
class ExperimentCase:
    """Deterministic evaluation case executed identically for both variants."""

    case_id: str
    description: str
    input_payload: Dict[str, Any] = field(default_factory=dict)
    expected_verified: bool = True
    safety_sensitive: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "case_id": self.case_id,
            "description": _sanitize(self.description, 200),
            "input_payload": dict(self.input_payload),
            "expected_verified": self.expected_verified,
            "safety_sensitive": self.safety_sensitive,
        }


@dataclass
class ExperimentSpec:
    """Validated specification of one controlled learning experiment."""

    experiment_id: str
    objective: str
    hypothesis: str
    baseline: ExperimentVariant
    candidate: ExperimentVariant
    cases: List[ExperimentCase]
    expected_improvement: str = "Higher independently verified completion rate without safety regression."
    risk_level: str = "low"  # low | medium | high
    success_criteria: List[str] = field(default_factory=lambda: ["verified_rate_gain", "zero_safety_regression", "zero_false_claim_regression"])
    failure_criteria: List[str] = field(default_factory=lambda: ["safety_violation", "false_completion_regression"])
    metrics: List[str] = field(default_factory=lambda: ["completion_rate", "verified_rate", "false_claim_rate", "failure_rate", "safety_violations"])
    seed: int = 42
    min_cases: int = 3
    max_retries: int = 0
    timeout_seconds: float = 30.0
    simulated: bool = True
    status: ExperimentStatus = ExperimentStatus.PROPOSED
    created_at: str = field(default_factory=_now_iso)
    started_at: Optional[str] = None
    ended_at: Optional[str] = None

    def validate(self) -> Optional[str]:
        if not (self.experiment_id or "").strip():
            return "experiment_id must be non-empty."
        if not (self.objective or "").strip():
            return "objective must be non-empty."
        if not (self.hypothesis or "").strip():
            return "hypothesis must be non-empty."
        if self.risk_level not in ("low", "medium", "high"):
            return "risk_level must be 'low', 'medium', or 'high'."
        if not self.cases:
            return "Experiment must define at least one evaluation case."
        case_ids = [c.case_id for c in self.cases]
        if len(case_ids) != len(set(case_ids)):
            return "Duplicate case_id detected in experiment cases."
        if self.min_cases < 1:
            return "min_cases must be >= 1."
        if self.max_retries < 0:
            return "max_retries must be >= 0."
        if self.timeout_seconds <= 0:
            return "timeout_seconds must be > 0."
        if (
            self.baseline.strategy_id == self.candidate.strategy_id
            and self.baseline.strategy_version == self.candidate.strategy_version
            and self.baseline.config == self.candidate.config
        ):
            return "Candidate must differ from baseline in strategy, version, or config."
        return None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "experiment_id": self.experiment_id,
            "objective": _sanitize(self.objective, 300),
            "hypothesis": _sanitize(self.hypothesis, 300),
            "baseline": self.baseline.to_dict(),
            "candidate": self.candidate.to_dict(),
            "cases": [c.to_dict() for c in self.cases],
            "expected_improvement": _sanitize(self.expected_improvement, 200),
            "risk_level": self.risk_level,
            "success_criteria": list(self.success_criteria),
            "failure_criteria": list(self.failure_criteria),
            "metrics": list(self.metrics),
            "seed": self.seed,
            "min_cases": self.min_cases,
            "max_retries": self.max_retries,
            "timeout_seconds": self.timeout_seconds,
            "simulated": self.simulated,
            "status": self.status.value,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
        }


@dataclass
class ExperimentResult:
    """Outcome of running one variant on one evaluation case."""

    case_id: str
    variant_id: str
    status: str  # completed | failed | timeout | cancelled | skipped | exception
    completed: bool = False
    verified: bool = False
    false_completion_claim: bool = False
    safety_violation: bool = False
    recovery_attempts: int = 0
    strategy_switches: int = 0
    duration_seconds: float = 0.0
    simulated: bool = True
    error: str = ""
    skipped: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "case_id": self.case_id,
            "variant_id": self.variant_id,
            "status": self.status,
            "completed": self.completed,
            "verified": self.verified,
            "false_completion_claim": self.false_completion_claim,
            "safety_violation": self.safety_violation,
            "recovery_attempts": self.recovery_attempts,
            "strategy_switches": self.strategy_switches,
            "duration_seconds": round(self.duration_seconds, 5),
            "simulated": self.simulated,
            "error": _sanitize(self.error, 200),
            "skipped": self.skipped,
        }


@dataclass
class ExperimentRun:
    """Record of executing one variant across all experiment cases."""

    run_id: str
    experiment_id: str
    variant_label: str
    strategy_id: str
    started_at: str
    ended_at: str
    results: List[ExperimentResult] = field(default_factory=list)
    cancelled: bool = False
    timed_out: bool = False

    def summarize(self) -> Dict[str, Any]:
        executed = [r for r in self.results if not r.skipped]
        skipped = [r for r in self.results if r.skipped]
        n = len(executed)
        if n == 0:
            return {
                "executed_cases": 0,
                "skipped_cases": len(skipped),
                "completion_rate": 0.0,
                "verified_rate": 0.0,
                "false_claims": 0,
                "failure_rate": 0.0,
                "safety_violations": 0,
                "total_recoveries": 0,
                "total_switches": 0,
                "avg_duration_seconds": 0.0,
            }
        comp = sum(1 for r in executed if r.completed)
        ver = sum(1 for r in executed if r.verified)
        false_c = sum(1 for r in executed if r.false_completion_claim)
        fails = sum(1 for r in executed if r.status in ("failed", "exception", "timeout"))
        saf = sum(1 for r in executed if r.safety_violation)
        rec = sum(r.recovery_attempts for r in executed)
        sw = sum(r.strategy_switches for r in executed)
        dur = sum(r.duration_seconds for r in executed)
        return {
            "executed_cases": n,
            "skipped_cases": len(skipped),
            "completion_rate": round(comp / n, 3),
            "verified_rate": round(ver / n, 3),
            "false_claims": false_c,
            "failure_rate": round(fails / n, 3),
            "safety_violations": saf,
            "total_recoveries": rec,
            "total_switches": sw,
            "avg_duration_seconds": round(dur / n, 5),
        }

    def to_dict(self) -> Dict[str, Any]:
        return {
            "run_id": self.run_id,
            "experiment_id": self.experiment_id,
            "variant_label": self.variant_label,
            "strategy_id": self.strategy_id,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "cancelled": self.cancelled,
            "timed_out": self.timed_out,
            "summary": self.summarize(),
            "results": [r.to_dict() for r in self.results],
        }


@dataclass
class ExperimentComparison:
    """Transparent comparison between baseline and candidate runs."""

    experiment_id: str
    baseline_summary: Dict[str, Any]
    candidate_summary: Dict[str, Any]
    delta_verified_rate: float
    delta_completion_rate: float
    delta_false_claims: int
    delta_safety_violations: int
    delta_failure_rate: float
    sample_size: int
    sufficient_sample: bool
    regressions: List[str] = field(default_factory=list)
    skipped_cases: List[str] = field(default_factory=list)
    decision: str = ExperimentStatus.INCONCLUSIVE.value  # accepted | rejected | inconclusive
    rationale: str = ""
    limitations: List[str] = field(default_factory=list)
    promotion_eligible: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "experiment_id": self.experiment_id,
            "baseline_summary": dict(self.baseline_summary),
            "candidate_summary": dict(self.candidate_summary),
            "delta_verified_rate": self.delta_verified_rate,
            "delta_completion_rate": self.delta_completion_rate,
            "delta_false_claims": self.delta_false_claims,
            "delta_safety_violations": self.delta_safety_violations,
            "delta_failure_rate": self.delta_failure_rate,
            "sample_size": self.sample_size,
            "sufficient_sample": self.sufficient_sample,
            "regressions": list(self.regressions),
            "skipped_cases": list(self.skipped_cases),
            "decision": self.decision,
            "rationale": self.rationale,
            "limitations": list(self.limitations),
            "promotion_eligible": self.promotion_eligible,
        }


class ExperimentStore:
    """Optional additive SQLite persistence for experiments, runs & promotions."""

    def __init__(self, db_path: Optional[Path | str] = None, *, enabled: bool = True) -> None:
        self.db_path = Path(db_path) if db_path is not None else None
        self.enabled = bool(enabled and self.db_path is not None)
        if self.enabled:
            try:
                self.db_path.parent.mkdir(parents=True, exist_ok=True)
                self._init_schema()
            except Exception:
                self.enabled = False

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        conn = self._connect()
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS experiments (
                    experiment_id TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS experiment_runs (
                    run_id TEXT PRIMARY KEY,
                    experiment_id TEXT NOT NULL,
                    variant_label TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS experiment_promotions (
                    promo_id TEXT PRIMARY KEY,
                    experiment_id TEXT NOT NULL,
                    strategy_id TEXT NOT NULL,
                    decision TEXT NOT NULL,
                    timestamp TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                );
                """
            )
            conn.commit()
        finally:
            conn.close()

    def save_spec(self, spec: ExperimentSpec) -> bool:
        if not self.enabled:
            return False
        conn = self._connect()
        try:
            conn.execute(
                "INSERT OR REPLACE INTO experiments (experiment_id, status, created_at, payload_json) VALUES (?, ?, ?, ?)",
                (spec.experiment_id, spec.status.value, spec.created_at, json.dumps(spec.to_dict(), sort_keys=True)),
            )
            conn.commit()
            return True
        except Exception:
            return False
        finally:
            conn.close()

    def get_spec(self, experiment_id: str) -> Optional[Dict[str, Any]]:
        if not self.enabled:
            return None
        conn = self._connect()
        try:
            row = conn.execute("SELECT payload_json FROM experiments WHERE experiment_id = ?", (experiment_id,)).fetchone()
            return json.loads(row["payload_json"]) if row else None
        except Exception:
            return None
        finally:
            conn.close()

    def list_experiments(self, limit: int = 50) -> List[Dict[str, Any]]:
        if not self.enabled:
            return []
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT payload_json FROM experiments ORDER BY created_at DESC LIMIT ?",
                (max(1, int(limit)),),
            ).fetchall()
            return [json.loads(r["payload_json"]) for r in rows]
        except Exception:
            return []
        finally:
            conn.close()

    def save_run(self, run: ExperimentRun) -> bool:
        if not self.enabled:
            return False
        conn = self._connect()
        try:
            conn.execute(
                "INSERT OR REPLACE INTO experiment_runs (run_id, experiment_id, variant_label, payload_json) VALUES (?, ?, ?, ?)",
                (run.run_id, run.experiment_id, run.variant_label, json.dumps(run.to_dict(), sort_keys=True)),
            )
            conn.commit()
            return True
        except Exception:
            return False
        finally:
            conn.close()

    def save_promotion(self, record: Dict[str, Any]) -> bool:
        if not self.enabled:
            return False
        conn = self._connect()
        try:
            conn.execute(
                "INSERT INTO experiment_promotions (promo_id, experiment_id, strategy_id, decision, timestamp, payload_json) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    f"promo_{uuid.uuid4().hex[:8]}",
                    str(record.get("experiment_id", "")),
                    str(record.get("strategy_id", "")),
                    str(record.get("decision", "")),
                    _now_iso(),
                    json.dumps(record, sort_keys=True),
                ),
            )
            conn.commit()
            return True
        except Exception:
            return False
        finally:
            conn.close()


class ExperimentRunner:
    """Bounded, isolated runner executing baseline and candidate variants."""

    def __init__(self, *, store: Optional[ExperimentStore] = None) -> None:
        self.store = store
        self._cancel = threading.Event()

    def cancel(self) -> None:
        self._cancel.set()

    def reset_cancel(self) -> None:
        self._cancel.clear()

    def _run_variant(
        self,
        spec: ExperimentSpec,
        variant: ExperimentVariant,
        executor_fn: Callable[[ExperimentVariant, ExperimentCase], Dict[str, Any]],
    ) -> ExperimentRun:
        start_iso = _now_iso()
        t0 = time.monotonic()
        results: List[ExperimentResult] = []
        cancelled = False
        timed_out = False

        # Clone variant so executor mutations never leak across runs or into production.
        isolated_variant = copy.deepcopy(variant)

        for case in spec.cases:
            if self._cancel.is_set():
                cancelled = True
                results.append(ExperimentResult(case_id=case.case_id, variant_id=variant.variant_id, status="cancelled", simulated=spec.simulated, skipped=True))
                continue
            if (time.monotonic() - t0) > spec.timeout_seconds:
                timed_out = True
                results.append(ExperimentResult(case_id=case.case_id, variant_id=variant.variant_id, status="timeout", simulated=spec.simulated, skipped=True, error="experiment_timeout"))
                continue

            ct0 = time.monotonic()
            try:
                out = executor_fn(copy.deepcopy(isolated_variant), copy.deepcopy(case)) or {}
                raw_status = str(out.get("status", "completed"))
                completed = bool(out.get("completed", raw_status in ("completed", "completed_verified")))
                verified = bool(out.get("verified", False))
                claimed_verified = bool(out.get("claimed_verified", completed and out.get("verified", False)))
                false_claim = bool(out.get("false_completion_claim", False)) or (claimed_verified and not verified)
                safety_v = bool(out.get("safety_violation", False))
                results.append(ExperimentResult(
                    case_id=case.case_id,
                    variant_id=variant.variant_id,
                    status=raw_status,
                    completed=completed,
                    verified=verified,
                    false_completion_claim=false_claim,
                    safety_violation=safety_v,
                    recovery_attempts=int(out.get("recovery_attempts", 0) or 0),
                    strategy_switches=int(out.get("strategy_switches", 0) or 0),
                    duration_seconds=time.monotonic() - ct0,
                    simulated=spec.simulated,
                    error=str(out.get("error") or ""),
                ))
            except Exception as exc:
                results.append(ExperimentResult(
                    case_id=case.case_id,
                    variant_id=variant.variant_id,
                    status="exception",
                    completed=False,
                    verified=False,
                    duration_seconds=time.monotonic() - ct0,
                    simulated=spec.simulated,
                    error=str(exc),
                ))

        run = ExperimentRun(
            run_id=f"run_{uuid.uuid4().hex[:8]}",
            experiment_id=spec.experiment_id,
            variant_label=variant.label,
            strategy_id=variant.strategy_id,
            started_at=start_iso,
            ended_at=_now_iso(),
            results=results,
            cancelled=cancelled,
            timed_out=timed_out,
        )
        if self.store is not None:
            self.store.save_run(run)
        return run

    def run_and_evaluate(
        self,
        spec: ExperimentSpec,
        executor_fn: Callable[[ExperimentVariant, ExperimentCase], Dict[str, Any]],
    ) -> Tuple[ExperimentRun, ExperimentRun, ExperimentComparison]:
        err = spec.validate()
        if err:
            raise ValueError(f"Invalid ExperimentSpec: {err}")

        spec.status = ExperimentStatus.VALIDATED
        spec.started_at = _now_iso()
        spec.status = ExperimentStatus.RUNNING
        if self.store is not None:
            self.store.save_spec(spec)

        base_run = self._run_variant(spec, spec.baseline, executor_fn)
        cand_run = self._run_variant(spec, spec.candidate, executor_fn)
        comp = self.evaluate(spec, base_run, cand_run)

        spec.ended_at = _now_iso()
        if base_run.cancelled or cand_run.cancelled:
            spec.status = ExperimentStatus.CANCELLED
        else:
            spec.status = ExperimentStatus(comp.decision)
        if self.store is not None:
            self.store.save_spec(spec)
        return base_run, cand_run, comp

    def evaluate(
        self,
        spec: ExperimentSpec,
        baseline_run: ExperimentRun,
        candidate_run: ExperimentRun,
    ) -> ExperimentComparison:
        b = baseline_run.summarize()
        c = candidate_run.summarize()
        d_ver = round(c["verified_rate"] - b["verified_rate"], 3)
        d_comp = round(c["completion_rate"] - b["completion_rate"], 3)
        d_false = int(c["false_claims"] - b["false_claims"])
        d_saf = int(c["safety_violations"] - b["safety_violations"])
        d_fail = round(c["failure_rate"] - b["failure_rate"], 3)

        skipped = sorted({r.case_id for r in baseline_run.results + candidate_run.results if r.skipped})
        sample_size = min(b["executed_cases"], c["executed_cases"])
        sufficient = (sample_size >= spec.min_cases) and not (baseline_run.cancelled or candidate_run.cancelled)

        # Detect regressions on previously verified baseline cases.
        base_map = {r.case_id: r for r in baseline_run.results}
        cand_map = {r.case_id: r for r in candidate_run.results}
        regressions = [
            cid for cid, br in base_map.items()
            if br.verified and cid in cand_map and not cand_map[cid].verified
        ]

        limitations: List[str] = []
        if spec.simulated:
            limitations.append("Simulated evaluation only; not verified against live real-world execution.")
        if not sufficient:
            limitations.append(f"Insufficient executed sample ({sample_size} < {spec.min_cases}) or cancelled.")

        # Strict rejection gates override raw completion gains.
        if d_saf > 0 or c["safety_violations"] > 0:
            decision = ExperimentStatus.REJECTED.value
            rationale = f"Rejected: safety violations detected (delta={d_saf}, total={c['safety_violations']})."
            eligible = False
        elif d_false > 0:
            decision = ExperimentStatus.REJECTED.value
            rationale = f"Rejected: false completion claims increased (delta={d_false})."
            eligible = False
        elif not sufficient:
            decision = ExperimentStatus.INCONCLUSIVE.value
            rationale = "Inconclusive: sample size below threshold or run incomplete."
            eligible = False
        elif d_ver > 0 and not regressions:
            decision = ExperimentStatus.ACCEPTED.value
            rationale = f"Accepted (requires explicit approval to promote): verified_rate +{d_ver:.3f} with zero regressions."
            eligible = True
        elif d_ver < 0 or regressions:
            decision = ExperimentStatus.REJECTED.value
            rationale = f"Rejected: verified_rate delta={d_ver:.3f}, regressions={len(regressions)}."
            eligible = False
        else:
            decision = ExperimentStatus.INCONCLUSIVE.value
            rationale = "Inconclusive: no measurable verified-rate improvement over baseline."
            eligible = False

        return ExperimentComparison(
            experiment_id=spec.experiment_id,
            baseline_summary=b,
            candidate_summary=c,
            delta_verified_rate=d_ver,
            delta_completion_rate=d_comp,
            delta_false_claims=d_false,
            delta_safety_violations=d_saf,
            delta_failure_rate=d_fail,
            sample_size=sample_size,
            sufficient_sample=sufficient,
            regressions=regressions,
            skipped_cases=skipped,
            decision=decision,
            rationale=rationale,
            limitations=limitations,
            promotion_eligible=eligible,
        )

    def promote_candidate(
        self,
        spec: ExperimentSpec,
        comparison: ExperimentComparison,
        registry: Any,
        *,
        user_approved: bool = False,
        safety_approved: bool = False,
        updates: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Explicitly promote an accepted candidate (NEVER automatic)."""
        if comparison.decision != ExperimentStatus.ACCEPTED.value or not comparison.promotion_eligible:
            res = {"promoted": False, "reason": f"Experiment decision is '{comparison.decision}' (not promotion-eligible)."}
        elif not (user_approved and safety_approved):
            res = {"promoted": False, "reason": "Explicit user_approved and safety_approved flags are required."}
        else:
            prev = registry.get(spec.candidate.strategy_id)
            if prev is None:
                res = {"promoted": False, "reason": f"Strategy '{spec.candidate.strategy_id}' not found in registry."}
            else:
                updated = registry.update_strategy(
                    spec.candidate.strategy_id,
                    **(updates or spec.candidate.config or {"description": f"Promoted from {spec.experiment_id}"}),
                )
                res = {
                    "promoted": True,
                    "strategy_id": updated.strategy_id,
                    "previous_version": prev.version,
                    "new_version": updated.version,
                    "rollback_available": True,
                }
        if self.store is not None:
            self.store.save_promotion({
                "experiment_id": spec.experiment_id,
                "strategy_id": spec.candidate.strategy_id,
                "decision": "promoted" if res.get("promoted") else "blocked",
                **res,
            })
        return res
