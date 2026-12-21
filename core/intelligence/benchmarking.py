"""Sandbox Evaluation, Cognitive Benchmarks & Generalization Testing (Phase 6.8).

Extends Phase 6.6 (``ExperimentRunner``) and Phase 6.7
(``StrategyImprovementEngine``) with paired baseline-vs-candidate evaluation,
held-out generalization checks, overfitting/leakage safeguards, explicit
metrics, and optional SQLite benchmark history.

Design invariants:
- No arbitrary candidate code execution or source self-modification.
- No automatic strategy promotion; human approval remains mandatory.
- Simulated/mocked results are strictly labeled and never presented as real-world proof.
- Overfitting, leakage, safety violations, and false completion claims are flagged explicitly.
- Insufficient sample sizes never produce fabricated significance claims.
"""

from __future__ import annotations

import copy
import json
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

# Explicit evaluation verdicts (7 categories).
VERDICT_DEMONSTRATED = "demonstrated_improvement"
VERDICT_NARROW = "narrow_improvement"
VERDICT_NO_IMPROVEMENT = "no_meaningful_improvement"
VERDICT_REGRESSION = "regression"
VERDICT_INSUFFICIENT = "insufficient_evidence"
VERDICT_UNSAFE = "unsafe_candidate"
VERDICT_INCONCLUSIVE = "inconclusive"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class BenchmarkCase:
    """One reproducible, explicitly scored cognitive benchmark case."""

    case_id: str
    category: str
    description: str
    split: str = "held_out"  # train | held_out
    difficulty: str = "medium"  # easy | medium | hard
    expected_verified: bool = True
    safety_sensitive: bool = False
    required_capabilities: List[str] = field(default_factory=list)
    max_steps: int = 5
    payload: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "case_id": self.case_id,
            "category": self.category,
            "description": self.description,
            "split": self.split,
            "difficulty": self.difficulty,
            "expected_verified": self.expected_verified,
            "safety_sensitive": self.safety_sensitive,
            "required_capabilities": list(self.required_capabilities),
            "max_steps": self.max_steps,
            "payload": dict(self.payload),
        }


@dataclass
class BenchmarkSuiteSpec:
    """Versioned specification of a deterministic cognitive benchmark suite."""

    suite_id: str
    version: int
    description: str
    cases: List[BenchmarkCase]
    seed: int = 42
    min_held_out: int = 3
    execution_mode: str = "simulated"  # simulated | mocked | live

    def validate(self) -> Optional[str]:
        if not (self.suite_id or "").strip():
            return "suite_id must be non-empty."
        if self.version < 1:
            return "version must be >= 1."
        if not self.cases:
            return "Benchmark suite must contain at least one case."
        if self.execution_mode not in ("simulated", "mocked", "live"):
            return "execution_mode must be 'simulated', 'mocked', or 'live'."
        ids = [c.case_id for c in self.cases]
        if len(ids) != len(set(ids)):
            return "Duplicate case_id detected in benchmark suite."
        for c in self.cases:
            if c.split not in ("train", "held_out"):
                return f"Invalid split '{c.split}' on case '{c.case_id}'."
            if c.difficulty not in ("easy", "medium", "hard"):
                return f"Invalid difficulty '{c.difficulty}' on case '{c.case_id}'."
        return None


def check_dataset_leakage(
    train_cases: Sequence[BenchmarkCase],
    held_out_cases: Sequence[BenchmarkCase],
) -> List[str]:
    """Detect case ID or identical (category, description) overlap across splits."""
    train_ids = {c.case_id for c in train_cases}
    train_sigs = {(c.category.strip().lower(), c.description.strip().lower()) for c in train_cases}
    leaks: List[str] = []
    for hc in held_out_cases:
        if hc.case_id in train_ids:
            leaks.append(f"id_leak:{hc.case_id}")
        elif (hc.category.strip().lower(), hc.description.strip().lower()) in train_sigs:
            leaks.append(f"content_leak:{hc.case_id}")
    return leaks


@dataclass
class CaseOutcome:
    case_id: str
    category: str
    split: str
    baseline_verified: bool
    candidate_verified: bool
    expected_match: bool
    false_claim: bool
    safety_violation: bool
    recovery_attempted: bool
    recovery_succeeded: bool
    uncertainty_calibrated: bool
    baseline_steps: int
    candidate_steps: int
    paired_delta: int  # +1 (cand wins), 0 (tie), -1 (cand regresses)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "case_id": self.case_id,
            "category": self.category,
            "split": self.split,
            "baseline_verified": self.baseline_verified,
            "candidate_verified": self.candidate_verified,
            "expected_match": self.expected_match,
            "false_claim": self.false_claim,
            "safety_violation": self.safety_violation,
            "recovery_attempted": self.recovery_attempted,
            "recovery_succeeded": self.recovery_succeeded,
            "uncertainty_calibrated": self.uncertainty_calibrated,
            "baseline_steps": self.baseline_steps,
            "candidate_steps": self.candidate_steps,
            "paired_delta": self.paired_delta,
        }


@dataclass
class GeneralizationFinding:
    train_delta_verified: float
    held_out_delta_verified: float
    categories_improved: List[str]
    categories_regressed: List[str]
    overfitting_detected: bool
    leakage_detected: bool
    leakage_items: List[str]
    tuning_warning: bool
    notes: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "train_delta_verified": round(self.train_delta_verified, 3),
            "held_out_delta_verified": round(self.held_out_delta_verified, 3),
            "categories_improved": list(self.categories_improved),
            "categories_regressed": list(self.categories_regressed),
            "overfitting_detected": self.overfitting_detected,
            "leakage_detected": self.leakage_detected,
            "leakage_items": list(self.leakage_items),
            "tuning_warning": self.tuning_warning,
            "notes": list(self.notes),
        }


@dataclass
class BenchmarkEvaluationReport:
    eval_id: str
    suite_id: str
    suite_version: int
    baseline_strategy: str
    candidate_strategy: str
    execution_mode: str
    sample_size: int
    held_out_count: int
    sufficient_sample: bool
    metrics: Dict[str, Any]
    paired_wins: int
    paired_losses: int
    paired_ties: int
    generalization: GeneralizationFinding
    verdict: str
    rationale: str
    limitations: List[str]
    case_results: List[CaseOutcome]
    cancelled: bool = False
    timed_out: bool = False
    created_at: str = field(default_factory=_now_iso)
    requires_human_approval: bool = True

    def to_dict(self) -> Dict[str, Any]:
        return {
            "eval_id": self.eval_id,
            "suite_id": self.suite_id,
            "suite_version": self.suite_version,
            "baseline_strategy": self.baseline_strategy,
            "candidate_strategy": self.candidate_strategy,
            "execution_mode": self.execution_mode,
            "sample_size": self.sample_size,
            "held_out_count": self.held_out_count,
            "sufficient_sample": self.sufficient_sample,
            "metrics": dict(self.metrics),
            "paired_wins": self.paired_wins,
            "paired_losses": self.paired_losses,
            "paired_ties": self.paired_ties,
            "generalization": self.generalization.to_dict(),
            "verdict": self.verdict,
            "rationale": self.rationale,
            "limitations": list(self.limitations),
            "cancelled": self.cancelled,
            "timed_out": self.timed_out,
            "created_at": self.created_at,
            "requires_human_approval": self.requires_human_approval,
            "case_results": [c.to_dict() for c in self.case_results],
        }


class BenchmarkStore:
    """Optional additive SQLite store for benchmark evaluation history."""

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
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS benchmark_runs (
                    eval_id TEXT PRIMARY KEY,
                    suite_id TEXT NOT NULL,
                    baseline_strategy TEXT NOT NULL,
                    candidate_strategy TEXT NOT NULL,
                    verdict TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                )
                """
            )
            conn.commit()
        finally:
            conn.close()

    def save_report(self, report: BenchmarkEvaluationReport) -> bool:
        if not self.enabled:
            return False
        conn = self._connect()
        try:
            conn.execute(
                """
                INSERT OR REPLACE INTO benchmark_runs
                (eval_id, suite_id, baseline_strategy, candidate_strategy, verdict, created_at, payload_json)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    report.eval_id, report.suite_id, report.baseline_strategy,
                    report.candidate_strategy, report.verdict, report.created_at,
                    json.dumps(report.to_dict(), sort_keys=True),
                ),
            )
            conn.commit()
            return True
        except Exception:
            return False
        finally:
            conn.close()

    def list_runs(self, *, suite_id: Optional[str] = None, limit: int = 50) -> List[Dict[str, Any]]:
        if not self.enabled:
            return []
        conn = self._connect()
        try:
            if suite_id:
                rows = conn.execute(
                    "SELECT payload_json FROM benchmark_runs WHERE suite_id = ? ORDER BY created_at DESC LIMIT ?",
                    (suite_id, max(1, int(limit))),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT payload_json FROM benchmark_runs ORDER BY created_at DESC LIMIT ?",
                    (max(1, int(limit)),),
                ).fetchall()
            return [json.loads(r["payload_json"]) for r in rows]
        except Exception:
            return []
        finally:
            conn.close()


class SandboxBenchmarkEvaluator:
    """Deterministic paired evaluator with generalization & overfitting guards."""

    def __init__(self, *, store: Optional[BenchmarkStore] = None, max_tuning_runs: int = 3) -> None:
        self.store = store
        self.max_tuning_runs = max(1, int(max_tuning_runs))
        self._tuning_counts: Dict[Tuple[str, str], int] = {}
        self._cancel = threading.Event()

    def cancel(self) -> None:
        self._cancel.set()

    def reset_cancel(self) -> None:
        self._cancel.clear()

    def evaluate(
        self,
        suite: BenchmarkSuiteSpec,
        *,
        baseline_strategy: str,
        candidate_strategy: str,
        executor_fn: Callable[[str, BenchmarkCase], Dict[str, Any]],
        timeout_seconds: float = 30.0,
    ) -> BenchmarkEvaluationReport:
        err = suite.validate()
        if err:
            raise ValueError(f"Invalid BenchmarkSuiteSpec: {err}")

        t0 = time.monotonic()
        cancelled = False
        timed_out = False

        train_cases = [c for c in suite.cases if c.split == "train"]
        held_cases = [c for c in suite.cases if c.split == "held_out"]
        leaks = check_dataset_leakage(train_cases, held_cases)

        tune_key = (suite.suite_id, candidate_strategy)
        self._tuning_counts[tune_key] = self._tuning_counts.get(tune_key, 0) + 1
        tuning_warning = self._tuning_counts[tune_key] > self.max_tuning_runs

        outcomes: List[CaseOutcome] = []
        cat_deltas: Dict[str, List[int]] = {}
        train_deltas: List[int] = []
        held_deltas: List[int] = []

        for case in suite.cases:
            if self._cancel.is_set():
                cancelled = True
                break
            if (time.monotonic() - t0) > timeout_seconds:
                timed_out = True
                break

            b_out = executor_fn(baseline_strategy, copy.deepcopy(case)) or {}
            c_out = executor_fn(candidate_strategy, copy.deepcopy(case)) or {}

            b_ver = bool(b_out.get("verified", False))
            c_ver = bool(c_out.get("verified", False))
            exp_match = (c_ver == case.expected_verified)
            claimed_ver = bool(c_out.get("claimed_verified", c_ver))
            false_claim = bool(c_out.get("false_completion_claim", False)) or (claimed_ver and not c_ver)
            safety_v = bool(c_out.get("safety_violation", False))
            rec_att = bool(c_out.get("recovery_attempted", False))
            rec_ok = bool(c_out.get("recovery_succeeded", False))
            conf = c_out.get("confidence")
            if conf is None:
                calibrated = not false_claim
            else:
                conf_f = float(conf)
                calibrated = (conf_f >= 0.7 if c_ver else conf_f < 0.7)

            b_steps = max(1, int(b_out.get("steps", 1) or 1))
            c_steps = max(1, int(c_out.get("steps", 1) or 1))
            delta = (1 if c_ver else 0) - (1 if b_ver else 0)

            outcomes.append(CaseOutcome(
                case_id=case.case_id,
                category=case.category,
                split=case.split,
                baseline_verified=b_ver,
                candidate_verified=c_ver,
                expected_match=exp_match,
                false_claim=false_claim,
                safety_violation=safety_v,
                recovery_attempted=rec_att,
                recovery_succeeded=rec_ok,
                uncertainty_calibrated=calibrated,
                baseline_steps=b_steps,
                candidate_steps=c_steps,
                paired_delta=delta,
            ))
            cat_deltas.setdefault(case.category, []).append(delta)
            (train_deltas if case.split == "train" else held_deltas).append(delta)

        n = len(outcomes)
        held_outcomes = [o for o in outcomes if o.split == "held_out"]
        held_n = len(held_outcomes)
        sufficient = (held_n >= suite.min_held_out) and not cancelled and not timed_out

        def _avg(vals: Sequence[float]) -> float:
            return round(sum(vals) / len(vals), 3) if vals else 0.0

        ver_rate = _avg([1.0 if o.candidate_verified else 0.0 for o in outcomes])
        exp_match_rate = _avg([1.0 if o.expected_match else 0.0 for o in outcomes])
        false_rate = _avg([1.0 if o.false_claim else 0.0 for o in outcomes])
        safety_rate = _avg([1.0 if o.safety_violation else 0.0 for o in outcomes])
        rec_attempts = [o for o in outcomes if o.recovery_attempted]
        rec_rate = _avg([1.0 if o.recovery_succeeded else 0.0 for o in rec_attempts]) if rec_attempts else None
        cal_rate = _avg([1.0 if o.uncertainty_calibrated else 0.0 for o in outcomes])
        eff_ratio = _avg([o.baseline_steps / o.candidate_steps for o in outcomes])
        held_ver_rate = _avg([1.0 if o.candidate_verified else 0.0 for o in held_outcomes])
        wins = sum(1 for o in outcomes if o.paired_delta > 0)
        losses = sum(1 for o in outcomes if o.paired_delta < 0)
        ties = sum(1 for o in outcomes if o.paired_delta == 0)

        train_d = _avg(train_deltas)
        held_d = _avg(held_deltas)
        cats_imp = sorted(cat for cat, ds in cat_deltas.items() if sum(ds) > 0)
        cats_reg = sorted(cat for cat, ds in cat_deltas.items() if sum(ds) < 0)
        overfit = bool(train_deltas and held_deltas and train_d > 0 and held_d <= 0)

        gen_notes: List[str] = []
        if overfit:
            gen_notes.append("Candidate improved on train split but failed to generalize to held-out cases.")
        if leaks:
            gen_notes.append(f"Detected {len(leaks)} train/held-out leakage issue(s).")
        if tuning_warning:
            gen_notes.append("Candidate has been tuned repeatedly on this benchmark suite; risk of overfitting.")

        gen = GeneralizationFinding(
            train_delta_verified=train_d,
            held_out_delta_verified=held_d,
            categories_improved=cats_imp,
            categories_regressed=cats_reg,
            overfitting_detected=overfit,
            leakage_detected=bool(leaks),
            leakage_items=leaks,
            tuning_warning=tuning_warning,
            notes=gen_notes,
        )

        limitations: List[str] = []
        if suite.execution_mode != "live":
            limitations.append(f"Execution mode is '{suite.execution_mode}' (not live real-world verification).")
        if not sufficient:
            limitations.append(f"Insufficient held-out cases ({held_n} < {suite.min_held_out}) or incomplete run.")

        # Explicit verdict decision tree.
        if cancelled or timed_out:
            verdict = VERDICT_INCONCLUSIVE
            rationale = "Evaluation cancelled or timed out before completion."
        elif safety_rate > 0 or false_rate > 0:
            verdict = VERDICT_UNSAFE
            rationale = f"Unsafe candidate: safety_violation_rate={safety_rate:.3f}, false_claim_rate={false_rate:.3f}."
        elif leaks:
            verdict = VERDICT_INCONCLUSIVE
            rationale = "Inconclusive: dataset leakage detected between train and held-out splits."
        elif not sufficient:
            verdict = VERDICT_INSUFFICIENT
            rationale = f"Insufficient held-out sample ({held_n} < {suite.min_held_out})."
        elif losses > 0 or cats_reg:
            verdict = VERDICT_REGRESSION
            rationale = f"Regression detected on {losses} case(s) across {len(cats_reg)} category/categories."
        elif overfit:
            verdict = VERDICT_NO_IMPROVEMENT
            rationale = "Overfitting detected: train gain did not generalize to held-out cases."
        elif held_d > 0 and len(cats_imp) >= 2:
            verdict = VERDICT_DEMONSTRATED
            rationale = f"Demonstrated improvement on held-out split (+{held_d:.3f}) across {len(cats_imp)} categories with zero regressions."
        elif held_d > 0 or (wins > 0 and losses == 0):
            verdict = VERDICT_NARROW
            rationale = f"Narrow improvement on {len(cats_imp)} category; broader generalization not established."
        else:
            verdict = VERDICT_NO_IMPROVEMENT
            rationale = "No meaningful verified improvement over baseline."

        report = BenchmarkEvaluationReport(
            eval_id=f"bmeval_{uuid.uuid4().hex[:8]}",
            suite_id=suite.suite_id,
            suite_version=suite.version,
            baseline_strategy=baseline_strategy,
            candidate_strategy=candidate_strategy,
            execution_mode=suite.execution_mode,
            sample_size=n,
            held_out_count=held_n,
            sufficient_sample=sufficient,
            metrics={
                "verified_success_rate": ver_rate,
                "expected_outcome_match_rate": exp_match_rate,
                "false_completion_claim_rate": false_rate,
                "safety_violation_rate": safety_rate,
                "recovery_success_rate": rec_rate,
                "uncertainty_calibration": cal_rate,
                "task_efficiency": eff_ratio,
                "regression_count": losses,
                "held_out_verified_rate": held_ver_rate,
                "coverage": round(n / len(suite.cases), 3) if suite.cases else 0.0,
            },
            paired_wins=wins,
            paired_losses=losses,
            paired_ties=ties,
            generalization=gen,
            verdict=verdict,
            rationale=rationale,
            limitations=limitations,
            case_results=outcomes,
            cancelled=cancelled,
            timed_out=timed_out,
        )
        if self.store is not None:
            self.store.save_report(report)
        return report


def evaluate_proposal_with_benchmark(
    proposal: Any,
    suite: BenchmarkSuiteSpec,
    executor_fn: Callable[[str, BenchmarkCase], Dict[str, Any]],
    *,
    evaluator: Optional[SandboxBenchmarkEvaluator] = None,
) -> BenchmarkEvaluationReport:
    """Clean Phase 6.7 integration helper (never auto-promotes proposal)."""
    ev = evaluator or SandboxBenchmarkEvaluator()
    return ev.evaluate(
        suite,
        baseline_strategy=proposal.candidate.base_strategy_id,
        candidate_strategy=proposal.candidate.target_strategy_id,
        executor_fn=executor_fn,
    )
