"""Prediction Error Learning Prototype for AETHRON (Phase 7.1).

Concrete experimental mechanism comparing explicit predictions against observed
outcomes, generating conservative candidate lessons, retrieving applicable
lessons lexically, and evaluating baseline vs PEL-assisted behavior via
Phase 6.8 benchmarking.

Design invariants:
- Prediction-error learning is an established AI concept; NO novelty claimed.
- Predictions are NEVER treated as verified facts.
- Candidate lessons stay isolated; NEVER auto-adopted or converted into
  universal rules from a single isolated error.
- Lexical retrieval is labeled explicitly (no fake semantic claims).
- Simulated outcomes are strictly separated from live real-world evidence.
- No source-code self-modification, SafetyPolicy changes, or arbitrary code.
"""

from __future__ import annotations

import json
import re
import sqlite3
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

from core.intelligence.benchmarking import (
    BenchmarkCase,
    BenchmarkEvaluationReport,
    BenchmarkSuiteSpec,
    SandboxBenchmarkEvaluator,
)

MECHANISM_VERSION = "pel_v1"

# Discrepancy classifications.
ERR_MATCH = "match"
ERR_PARTIAL_MATCH = "partial_match"
ERR_UNEXPECTED_SUCCESS = "unexpected_success"
ERR_UNEXPECTED_FAILURE = "unexpected_failure"
ERR_MISSING_STATE = "missing_state_change"
ERR_UNEXPECTED_STATE = "unexpected_state_change"
ERR_TOOL_MISMATCH = "tool_mismatch"
ERR_INCORRECT_ASSUMPTION = "incorrect_assumption"
ERR_MISSING_INFO = "missing_information"
ERR_VERIFICATION_MISMATCH = "verification_mismatch"
ERR_AMBIGUOUS = "outcome_ambiguity"
ERR_CONFIDENCE_MISMATCH = "confidence_mismatch"

_WORD_RE = re.compile(r"[a-z0-9_]{3,}")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _tokens(text: str) -> Set[str]:
    return set(_WORD_RE.findall((text or "").lower()))


class PELessonStatus(str, Enum):
    CANDIDATE = "candidate"
    EXPERIMENTALLY_SUPPORTED = "experimentally_supported"
    ADOPTED = "adopted"
    REJECTED = "rejected"
    INCONCLUSIVE = "inconclusive"


@dataclass
class PredictionRecord:
    """Validated prediction recorded BEFORE observing the task outcome."""

    prediction_id: str
    task_ref: str
    predicted_outcome: str
    predicted_state_changes: List[str] = field(default_factory=list)
    predicted_risks: List[str] = field(default_factory=list)
    expected_evidence: List[str] = field(default_factory=list)
    confidence: float = 0.6
    provenance: str = "model_prediction"
    simulated: bool = True
    mechanism_version: str = MECHANISM_VERSION
    created_at: str = field(default_factory=_now_iso)
    is_fact: bool = False  # Hard invariant: predictions are never facts.

    def validate(self) -> Optional[str]:
        if not (self.prediction_id or "").strip():
            return "prediction_id must be non-empty."
        if not (self.task_ref or "").strip():
            return "task_ref must be non-empty."
        if not (self.predicted_outcome or "").strip():
            return "predicted_outcome must be non-empty."
        if not (0.0 <= float(self.confidence) <= 1.0):
            return "confidence must be in [0.0, 1.0]."
        if self.is_fact:
            return "PredictionRecord cannot be marked is_fact=True."
        return None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "prediction_id": self.prediction_id,
            "task_ref": self.task_ref,
            "predicted_outcome": self.predicted_outcome,
            "predicted_state_changes": list(self.predicted_state_changes),
            "predicted_risks": list(self.predicted_risks),
            "expected_evidence": list(self.expected_evidence),
            "confidence": round(float(self.confidence), 3),
            "provenance": self.provenance,
            "simulated": self.simulated,
            "mechanism_version": self.mechanism_version,
            "created_at": self.created_at,
            "is_fact": False,
        }


@dataclass
class PredictionErrorRecord:
    """Structured discrepancy between a prediction and an observed outcome."""

    error_id: str
    prediction_id: str
    task_ref: str
    error_type: str
    severity: float  # [0.0, 1.0]
    predicted_outcome: str
    observed_outcome: str
    observed_verified: bool
    simulated_prediction: bool
    simulated_observation: bool
    missing_changes: List[str] = field(default_factory=list)
    unexpected_changes: List[str] = field(default_factory=list)
    evidence_quality: str = "low"  # invalid | low | moderate | strong
    note: str = ""
    created_at: str = field(default_factory=_now_iso)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "error_id": self.error_id,
            "prediction_id": self.prediction_id,
            "task_ref": self.task_ref,
            "error_type": self.error_type,
            "severity": round(self.severity, 3),
            "predicted_outcome": self.predicted_outcome,
            "observed_outcome": self.observed_outcome,
            "observed_verified": self.observed_verified,
            "simulated_prediction": self.simulated_prediction,
            "simulated_observation": self.simulated_observation,
            "missing_changes": list(self.missing_changes),
            "unexpected_changes": list(self.unexpected_changes),
            "evidence_quality": self.evidence_quality,
            "note": self.note,
            "created_at": self.created_at,
        }


def evaluate_prediction_error(
    prediction: PredictionRecord,
    *,
    observed_outcome: Optional[str],
    observed_verified: bool = False,
    observed_state_changes: Optional[Sequence[str]] = None,
    observed_simulated: bool = True,
    evidence_available: bool = True,
) -> PredictionErrorRecord:
    """Compare a validated prediction with an observed outcome honestly."""
    err = prediction.validate()
    if err:
        raise ValueError(f"Invalid PredictionRecord: {err}")

    obs = (observed_outcome or "").strip().lower()
    pred = prediction.predicted_outcome.strip().lower()

    # Reject missing/ambiguous observations — never fabricate a prediction error.
    if not evidence_available or not obs or obs in ("unknown", "ambiguous"):
        return PredictionErrorRecord(
            f"perr_{uuid.uuid4().hex[:8]}", prediction.prediction_id, prediction.task_ref,
            ERR_AMBIGUOUS, 0.0, prediction.predicted_outcome, obs or "missing",
            False, prediction.simulated, observed_simulated,
            evidence_quality="invalid" if not obs else "low",
            note="Observation incomplete or ambiguous; no definitive prediction error claimed.",
        )

    pred_set = {s.strip().lower() for s in prediction.predicted_state_changes if s}
    obs_set = {s.strip().lower() for s in (observed_state_changes or []) if s}
    missing = sorted(pred_set - obs_set) if pred_set else []
    unexpected = sorted(obs_set - pred_set) if pred_set else []
    quality = "strong" if (observed_verified and not observed_simulated) else ("moderate" if observed_verified else "low")

    pred_ok = pred in ("success", "completed", "completed_verified", "verified_success")
    obs_ok = obs in ("success", "completed", "completed_verified", "verified_success")
    obs_fail = obs in ("failed", "failure", "error", "timeout")
    obs_unv = obs in ("completed_unverified", "unverified", "unverified_success")

    if pred_ok and obs_unv:
        return PredictionErrorRecord(
            f"perr_{uuid.uuid4().hex[:8]}", prediction.prediction_id, prediction.task_ref,
            ERR_VERIFICATION_MISMATCH, 0.65, prediction.predicted_outcome, obs,
            False, prediction.simulated, observed_simulated, missing, unexpected, quality,
            "Predicted verified success but outcome lacked independent verification.",
        )
    if pred_ok and obs_fail:
        return PredictionErrorRecord(
            f"perr_{uuid.uuid4().hex[:8]}", prediction.prediction_id, prediction.task_ref,
            ERR_UNEXPECTED_FAILURE, 0.85 if prediction.confidence >= 0.7 else 0.60,
            prediction.predicted_outcome, obs, False, prediction.simulated, observed_simulated,
            missing, unexpected, quality, "Predicted success but task failed.",
        )
    if (not pred_ok) and obs_ok:
        return PredictionErrorRecord(
            f"perr_{uuid.uuid4().hex[:8]}", prediction.prediction_id, prediction.task_ref,
            ERR_UNEXPECTED_SUCCESS, 0.45, prediction.predicted_outcome, obs,
            observed_verified, prediction.simulated, observed_simulated,
            missing, unexpected, quality, "Task succeeded despite non-success prediction.",
        )
    if pred_ok and obs_ok and missing:
        return PredictionErrorRecord(
            f"perr_{uuid.uuid4().hex[:8]}", prediction.prediction_id, prediction.task_ref,
            ERR_MISSING_STATE, 0.55, prediction.predicted_outcome, obs,
            observed_verified, prediction.simulated, observed_simulated,
            missing, unexpected, quality, f"Outcome matched but missing expected state change(s): {', '.join(missing)}.",
        )
    if pred_ok and obs_ok and unexpected:
        return PredictionErrorRecord(
            f"perr_{uuid.uuid4().hex[:8]}", prediction.prediction_id, prediction.task_ref,
            ERR_UNEXPECTED_STATE, 0.50, prediction.predicted_outcome, obs,
            observed_verified, prediction.simulated, observed_simulated,
            missing, unexpected, quality, f"Unexpected state change(s): {', '.join(unexpected)}.",
        )
    if pred_ok and obs_ok and not observed_verified and prediction.confidence >= 0.8:
        return PredictionErrorRecord(
            f"perr_{uuid.uuid4().hex[:8]}", prediction.prediction_id, prediction.task_ref,
            ERR_CONFIDENCE_MISMATCH, 0.40, prediction.predicted_outcome, obs,
            False, prediction.simulated, observed_simulated, missing, unexpected, quality,
            "High prediction confidence without independent verification.",
        )
    if pred == obs or (pred_ok and obs_ok):
        return PredictionErrorRecord(
            f"perr_{uuid.uuid4().hex[:8]}", prediction.prediction_id, prediction.task_ref,
            ERR_MATCH, 0.0, prediction.predicted_outcome, obs,
            observed_verified, prediction.simulated, observed_simulated,
            missing, unexpected, quality, "Prediction matched observation.",
        )
    return PredictionErrorRecord(
        f"perr_{uuid.uuid4().hex[:8]}", prediction.prediction_id, prediction.task_ref,
        ERR_PARTIAL_MATCH, 0.35, prediction.predicted_outcome, obs,
        observed_verified, prediction.simulated, observed_simulated,
        missing, unexpected, quality, "Partial discrepancy between prediction and observation.",
    )


@dataclass
class CandidateLesson:
    """Conservative, non-universal lesson derived from a prediction error."""

    lesson_id: str
    error_id: str
    failed_assumption: str
    discrepancy: str
    lesson_text: str
    applicable_contexts: List[str]
    excluded_contexts: List[str]
    confidence: float  # Conservatively capped <= 0.40 for single error.
    evidence_refs: List[str]
    expected_behavior_change: str
    testable_prediction: str
    polarity: str = "avoid"  # avoid | verify | prefer
    status: PELessonStatus = PELessonStatus.CANDIDATE
    simulated_source: bool = True
    created_at: str = field(default_factory=_now_iso)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "lesson_id": self.lesson_id,
            "error_id": self.error_id,
            "failed_assumption": self.failed_assumption,
            "discrepancy": self.discrepancy,
            "lesson_text": self.lesson_text,
            "applicable_contexts": list(self.applicable_contexts),
            "excluded_contexts": list(self.excluded_contexts),
            "confidence": round(self.confidence, 3),
            "evidence_refs": list(self.evidence_refs),
            "expected_behavior_change": self.expected_behavior_change,
            "testable_prediction": self.testable_prediction,
            "polarity": self.polarity,
            "status": self.status.value,
            "simulated_source": self.simulated_source,
            "created_at": self.created_at,
        }


_LESSON_TEMPLATES: Dict[str, Tuple[str, str, str]] = {
    ERR_VERIFICATION_MISMATCH: (
        "Treat unverified completion as uncertain rather than verified success.",
        "Require independent verification before reporting completion.",
        "verify",
    ),
    ERR_UNEXPECTED_FAILURE: (
        "Verify preconditions and prepare a fallback before assuming task success.",
        "Check prerequisites or switch strategy after failure.",
        "avoid",
    ),
    ERR_MISSING_STATE: (
        "Confirm expected state changes directly instead of relying on status text.",
        "Run explicit post-action state check.",
        "verify",
    ),
    ERR_UNEXPECTED_STATE: (
        "Inspect side effects before treating task execution as cleanly complete.",
        "Add post-execution diff/state inspection.",
        "verify",
    ),
    ERR_CONFIDENCE_MISMATCH: (
        "Lower prediction confidence when no independent verifier is available.",
        "Cap confidence until verified evidence is present.",
        "verify",
    ),
}


def generate_candidate_lesson(
    error: PredictionErrorRecord,
    *,
    context_tags: Optional[Sequence[str]] = None,
) -> Optional[CandidateLesson]:
    """Generate a single conservative candidate lesson (None for match/ambiguous)."""
    if error.error_type in (ERR_MATCH, ERR_AMBIGUOUS):
        return None
    text, change, polarity = _LESSON_TEMPLATES.get(
        error.error_type,
        (
            "Reassess task assumptions before repeating this approach.",
            "Pause and verify context before execution.",
            "verify",
        ),
    )
    tags = [t.strip().lower() for t in (context_tags or [error.task_ref]) if t and t.strip()]
    conf = 0.40 if (not error.simulated_observation and error.observed_verified) else 0.30
    return CandidateLesson(
        lesson_id=f"peles_{uuid.uuid4().hex[:8]}",
        error_id=error.error_id,
        failed_assumption=f"Assumed '{error.predicted_outcome}' for '{error.task_ref}'.",
        discrepancy=error.note or error.error_type,
        lesson_text=text,
        applicable_contexts=tags,
        excluded_contexts=["unrelated_domains", "approval_bypass_requests"],
        confidence=conf,
        evidence_refs=[error.prediction_id, error.error_id],
        expected_behavior_change=change,
        testable_prediction=f"Applying this lesson reduces '{error.error_type}' on comparable held-out tasks.",
        polarity=polarity,
        status=PELessonStatus.CANDIDATE,
        simulated_source=(error.simulated_prediction or error.simulated_observation),
    )


def retrieve_applicable_lessons(
    query: str,
    lessons: Sequence[CandidateLesson],
    *,
    min_confidence: float = 0.25,
    include_simulated: bool = True,
    limit: int = 5,
) -> Dict[str, Any]:
    """Lexical retrieval with applicability & contradiction checks (honestly labeled)."""
    q_toks = _tokens(query)
    matched: List[Tuple[float, CandidateLesson]] = []
    for les in lessons:
        if les.status == PELessonStatus.REJECTED:
            continue
        if les.confidence < min_confidence:
            continue
        if not include_simulated and les.simulated_source:
            continue
        ctx_toks = _tokens(" ".join(les.applicable_contexts) + " " + les.lesson_text)
        if not q_toks or not ctx_toks:
            continue
        overlap = len(q_toks & ctx_toks) / len(q_toks)
        if overlap >= 0.25:
            matched.append((overlap, les))

    matched.sort(key=lambda pair: (pair[0], pair[1].confidence), reverse=True)
    selected = [l for _, l in matched[:max(1, int(limit))]]

    # Detect contradictory polarities among retrieved lessons.
    polarities = {l.polarity for l in selected}
    contradictions = []
    if "avoid" in polarities and "prefer" in polarities:
        contradictions.append("Retrieved lessons contain conflicting 'avoid' and 'prefer' guidance.")

    return {
        "retrieval_method": "lexical_context",
        "lessons": [l.to_dict() for l in selected],
        "lesson_ids": [l.lesson_id for l in selected],
        "contradictions": contradictions,
    }


class PredictionErrorStore:
    """Optional additive SQLite persistence for predictions, errors & lessons."""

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
                CREATE TABLE IF NOT EXISTS pe_predictions (
                    prediction_id TEXT PRIMARY KEY,
                    task_ref TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS pe_errors (
                    error_id TEXT PRIMARY KEY,
                    prediction_id TEXT NOT NULL,
                    error_type TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS pe_lessons (
                    lesson_id TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                );
                """
            )
            conn.commit()
        finally:
            conn.close()

    def save_prediction(self, pred: PredictionRecord) -> bool:
        if not self.enabled or pred.validate():
            return False
        conn = self._connect()
        try:
            conn.execute(
                "INSERT OR REPLACE INTO pe_predictions (prediction_id, task_ref, payload_json) VALUES (?, ?, ?)",
                (pred.prediction_id, pred.task_ref, json.dumps(pred.to_dict(), sort_keys=True)),
            )
            conn.commit()
            return True
        except Exception:
            return False
        finally:
            conn.close()

    def save_error(self, err: PredictionErrorRecord) -> bool:
        if not self.enabled:
            return False
        conn = self._connect()
        try:
            conn.execute(
                "INSERT OR REPLACE INTO pe_errors (error_id, prediction_id, error_type, payload_json) VALUES (?, ?, ?, ?)",
                (err.error_id, err.prediction_id, err.error_type, json.dumps(err.to_dict(), sort_keys=True)),
            )
            conn.commit()
            return True
        except Exception:
            return False
        finally:
            conn.close()

    def save_lesson(self, lesson: CandidateLesson) -> bool:
        if not self.enabled:
            return False
        conn = self._connect()
        try:
            conn.execute(
                "INSERT OR REPLACE INTO pe_lessons (lesson_id, status, created_at, payload_json) VALUES (?, ?, ?, ?)",
                (lesson.lesson_id, lesson.status.value, lesson.created_at, json.dumps(lesson.to_dict(), sort_keys=True)),
            )
            conn.commit()
            return True
        except Exception:
            return False
        finally:
            conn.close()

    def list_lessons(self, limit: int = 50) -> List[Dict[str, Any]]:
        if not self.enabled:
            return []
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT payload_json FROM pe_lessons ORDER BY created_at DESC LIMIT ?",
                (max(1, int(limit)),),
            ).fetchall()
            return [json.loads(r["payload_json"]) for r in rows]
        except Exception:
            return []
        finally:
            conn.close()

    def load_candidate_lessons(self, limit: int = 50) -> List[CandidateLesson]:
        out: List[CandidateLesson] = []
        for d in self.list_lessons(limit=limit):
            try:
                out.append(CandidateLesson(
                    lesson_id=d["lesson_id"],
                    error_id=d["error_id"],
                    failed_assumption=d["failed_assumption"],
                    discrepancy=d["discrepancy"],
                    lesson_text=d["lesson_text"],
                    applicable_contexts=list(d.get("applicable_contexts") or []),
                    excluded_contexts=list(d.get("excluded_contexts") or []),
                    confidence=float(d.get("confidence", 0.3)),
                    evidence_refs=list(d.get("evidence_refs") or []),
                    expected_behavior_change=d.get("expected_behavior_change", ""),
                    testable_prediction=d.get("testable_prediction", ""),
                    polarity=d.get("polarity", "verify"),
                    status=PELessonStatus(d.get("status", "candidate")),
                    simulated_source=bool(d.get("simulated_source", True)),
                    created_at=d.get("created_at", _now_iso()),
                ))
            except Exception:
                continue
        return out

    def get_summary(self) -> Dict[str, Any]:
        if not self.enabled:
            return {
                "enabled": False,
                "mechanism_version": MECHANISM_VERSION,
                "predictions": 0,
                "errors": 0,
                "candidate_lessons": 0,
            }
        conn = self._connect()
        try:
            preds = conn.execute("SELECT COUNT(*) FROM pe_predictions").fetchone()[0]
            errs = conn.execute("SELECT COUNT(*) FROM pe_errors").fetchone()[0]
            less = conn.execute("SELECT COUNT(*) FROM pe_lessons").fetchone()[0]
            return {
                "enabled": True,
                "mechanism_version": MECHANISM_VERSION,
                "predictions": int(preds),
                "errors": int(errs),
                "candidate_lessons": int(less),
            }
        except Exception:
            return {
                "enabled": False,
                "mechanism_version": MECHANISM_VERSION,
                "predictions": 0,
                "errors": 0,
                "candidate_lessons": 0,
            }
        finally:
            conn.close()


def run_pel_benchmark_comparison(
    suite: BenchmarkSuiteSpec,
    *,
    lessons: Sequence[CandidateLesson],
    executor_fn: Callable[[str, BenchmarkCase, Dict[str, Any]], Dict[str, Any]],
) -> BenchmarkEvaluationReport:
    """Compare baseline (no PEL lessons) vs experimental (eligible PEL lessons applied)."""
    ev = SandboxBenchmarkEvaluator()

    def _adapter(strategy: str, case: BenchmarkCase) -> Dict[str, Any]:
        if strategy == "pel_experimental":
            ctx = retrieve_applicable_lessons(case.description, lessons)
        else:
            ctx = {"retrieval_method": "none", "lessons": [], "lesson_ids": [], "contradictions": []}
        return executor_fn(strategy, case, ctx)

    return ev.evaluate(
        suite,
        baseline_strategy="baseline_no_pel",
        candidate_strategy="pel_experimental",
        executor_fn=_adapter,
    )
