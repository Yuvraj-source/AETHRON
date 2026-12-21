"""Cognitive Mechanism Discovery & Research Engine for AETHRON (Phase 7.0).

Catalogs implemented vs proposed cognitive mechanisms, detects deeper
evidence-backed limitations, generates falsifiable research hypotheses,
prioritizes bounded research tasks, and links proposals to Phase 6.6-6.9
controlled experiment infrastructure.

Design invariants:
- Never claims a proposed mechanism is implemented or scientifically novel.
- Never manufactures limitations from empty or sparse evidence.
- Never modifies source code, weakens safety/verification, or auto-adopts.
- Hypotheses default to ``novelty_status='not_externally_researched'`` unless
  external literature research actually succeeded.
- No unbounded research loops, agent spawning, or arbitrary code execution.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from core.intelligence.experiments import ExperimentCase, ExperimentSpec, ExperimentVariant

# Limitation types (distinct from simple strategy choice).
LIM_POOR_STRATEGY = "poor_strategy_selection"
LIM_MISSING_CAP = "missing_capability"
LIM_KNOWLEDGE = "knowledge_limitation"
LIM_VERIFICATION = "verification_limitation"
LIM_PLANNING = "planning_limitation"
LIM_ARCHITECTURAL = "architectural_limitation"
LIM_INSUFFICIENT = "insufficient_evidence"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class MechanismStatus(str, Enum):
    IMPLEMENTED = "implemented"
    PROPOSED = "proposed"
    EXPERIMENTAL = "experimental"
    VALIDATED = "validated"
    REJECTED = "rejected"


@dataclass
class MechanismEntry:
    """One catalog entry describing an existing or proposed cognitive mechanism."""

    mechanism_id: str
    name: str
    category: str
    purpose: str
    problem_solved: str
    status: MechanismStatus
    required_capabilities: List[str] = field(default_factory=list)
    dependencies: List[str] = field(default_factory=list)
    expected_benefits: List[str] = field(default_factory=list)
    known_limitations: List[str] = field(default_factory=list)
    evaluation_criteria: List[str] = field(default_factory=list)
    provenance: str = "aethron_codebase"
    maturity: str = "prototype"  # conceptual | prototype | tested | validated
    confidence: float = 0.5
    safety_notes: str = "Bounded; must preserve SafetyPolicy and human approval."

    def validate(self) -> Optional[str]:
        if not (self.mechanism_id or "").strip():
            return "mechanism_id must be non-empty."
        if not (self.name or "").strip():
            return "name must be non-empty."
        if not (self.category or "").strip():
            return "category must be non-empty."
        if not (0.0 <= self.confidence <= 1.0):
            return "confidence must be in [0.0, 1.0]."
        return None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "mechanism_id": self.mechanism_id,
            "name": self.name,
            "category": self.category,
            "purpose": self.purpose,
            "problem_solved": self.problem_solved,
            "status": self.status.value,
            "required_capabilities": list(self.required_capabilities),
            "dependencies": list(self.dependencies),
            "expected_benefits": list(self.expected_benefits),
            "known_limitations": list(self.known_limitations),
            "evaluation_criteria": list(self.evaluation_criteria),
            "provenance": self.provenance,
            "maturity": self.maturity,
            "confidence": round(self.confidence, 3),
            "safety_notes": self.safety_notes,
        }


def default_mechanism_catalog() -> List[MechanismEntry]:
    """Honest catalog separating implemented mechanisms from proposed research ideas."""
    return [
        MechanismEntry(
            "world_model_persistence", "Persistent Personal World Model", "world_model",
            "Maintain structured entities, relationships, facts, freshness, and conflicts.",
            "Loss of environmental continuity across sessions.",
            MechanismStatus.IMPLEMENTED, dependencies=["sqlite3"],
            known_limitations=["Does not perform automated causal inference."],
            maturity="tested", confidence=0.85,
        ),
        MechanismEntry(
            "shadow_world_sim", "Shadow World Bounded Simulation", "simulation",
            "Compare candidate action sequences on isolated state copies.",
            "Acting blindly without estimating risks or alternatives.",
            MechanismStatus.IMPLEMENTED, dependencies=["world_model_persistence"],
            known_limitations=["Simulated only (verified=False); no physical physics engine."],
            maturity="tested", confidence=0.80,
        ),
        MechanismEntry(
            "active_perception", "Active Perception & Gap Detection", "perception",
            "Detect knowledge gaps and plan safe, capability-aware observations.",
            "Proceeding under unacknowledged uncertainty.",
            MechanismStatus.IMPLEMENTED, dependencies=["world_model_persistence"],
            known_limitations=["Camera/OCR strictly user-triggered; heuristic scoring."],
            maturity="tested", confidence=0.80,
        ),
        MechanismEntry(
            "integrated_cognitive_loop", "Integrated Cognitive Loop", "orchestration",
            "Coordinate goal intake, gaps, strategy, execution, verification, and recovery.",
            "Disconnected cognitive subsystems.",
            MechanismStatus.IMPLEMENTED,
            known_limitations=["Bounded cycle depth; depends on external tools for live verification."],
            maturity="tested", confidence=0.82,
        ),
        MechanismEntry(
            "experience_learning", "Structured Experience Learning", "learning",
            "Store evaluated outcomes, lessons, and conservative lexical retrieval.",
            "Repeating known failures across sessions.",
            MechanismStatus.IMPLEMENTED,
            known_limitations=["Lexical retrieval only (no semantic embeddings)."],
            maturity="tested", confidence=0.78,
        ),
        MechanismEntry(
            "adaptive_strategies", "Adaptive Strategy Selection & Switching", "strategy",
            "Select feasible strategies and switch on failure within safety bounds.",
            "Static single-strategy fragility.",
            MechanismStatus.IMPLEMENTED,
            known_limitations=["Small built-in strategy set; not optimal globally."],
            maturity="tested", confidence=0.78,
        ),
        # Clearly labeled PROPOSED mechanisms (NOT implemented!).
        MechanismEntry(
            "causal_reasoning_graph", "Causal Reasoning Graph", "reasoning",
            "Model directed cause-effect links between actions and World Model changes.",
            "Correlation-only lessons confuse coincidence with cause.",
            MechanismStatus.PROPOSED, dependencies=["world_model_persistence", "experience_learning"],
            expected_benefits=["Better root-cause diagnosis and counterfactual prediction."],
            known_limitations=["Not yet implemented or experimentally tested."],
            evaluation_criteria=["Outperforms correlational baseline on held-out intervention cases."],
            provenance="research_proposal", maturity="conceptual", confidence=0.30,
        ),
        MechanismEntry(
            "prediction_error_learning", "Prediction-Error Driven Updating", "learning",
            "Prioritize updates and hypothesis generation from large prediction-vs-outcome gaps.",
            "Uniform learning weight wastes attention on predictable outcomes.",
            MechanismStatus.PROPOSED, dependencies=["shadow_world_sim", "experience_learning"],
            expected_benefits=["Faster adaptation to violated assumptions."],
            known_limitations=["Not yet implemented; requires richer live prediction logging."],
            evaluation_criteria=["Reduced repeated prediction error on held-out tasks."],
            provenance="research_proposal", maturity="conceptual", confidence=0.35,
        ),
        MechanismEntry(
            "hierarchical_curriculum", "Self-Designed Learning Curriculum", "learning",
            "Order sandbox benchmark tasks from simple to hard around detected weaknesses.",
            "Flat benchmark suites under-sample persistent weak spots.",
            MechanismStatus.PROPOSED, dependencies=["adaptive_strategies"],
            expected_benefits=["Targeted weakness remediation in sandbox."],
            known_limitations=["Not yet implemented; risk of overfitting to curriculum."],
            evaluation_criteria=["Improved held-out generalization across unseen categories."],
            provenance="research_proposal", maturity="conceptual", confidence=0.25,
        ),
    ]


class MechanismCatalog:
    def __init__(self, entries: Optional[Sequence[MechanismEntry]] = None) -> None:
        self._entries: Dict[str, MechanismEntry] = {}
        for e in (entries if entries is not None else default_mechanism_catalog()):
            self.register(e)

    def register(self, entry: MechanismEntry) -> None:
        err = entry.validate()
        if err:
            raise ValueError(f"Invalid MechanismEntry: {err}")
        self._entries[entry.mechanism_id] = entry

    def get(self, mechanism_id: str) -> Optional[MechanismEntry]:
        return self._entries.get(mechanism_id)

    def list_by_status(self, status: MechanismStatus) -> List[MechanismEntry]:
        return [e for e in self._entries.values() if e.status == status]

    def list_all(self) -> List[MechanismEntry]:
        return list(self._entries.values())


@dataclass
class CognitiveLimitation:
    limitation_id: str
    limitation_type: str
    description: str
    evidence_refs: List[str]
    sample_count: int
    evidence_strength: str  # low | moderate | strong
    importance: float       # [0.0, 1.0]
    suggested_mechanism_id: Optional[str] = None
    uncertainty_note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "limitation_id": self.limitation_id,
            "limitation_type": self.limitation_type,
            "description": self.description,
            "evidence_refs": list(self.evidence_refs),
            "sample_count": self.sample_count,
            "evidence_strength": self.evidence_strength,
            "importance": round(self.importance, 3),
            "suggested_mechanism_id": self.suggested_mechanism_id,
            "uncertainty_note": self.uncertainty_note,
        }


def detect_cognitive_limitations(
    *,
    performance_tracker: Optional[Any] = None,
    experience_store: Optional[Any] = None,
    benchmark_reports: Optional[Sequence[Any]] = None,
    world_model: Optional[Any] = None,
    min_samples: int = 3,
) -> List[CognitiveLimitation]:
    """Detect deeper architectural/cognitive limitations strictly from real evidence."""
    lims: List[CognitiveLimitation] = []
    req = max(1, int(min_samples))

    if performance_tracker is not None:
        for sid, stats in performance_tracker.all_stats().items():
            att = int(stats.get("attempts", 0))
            if att < req:
                continue
            unv = int(stats.get("unverified_completions", 0))
            fail_rate = float(stats.get("failure_rate") or 0.0)
            if unv >= max(2, att // 2):
                lims.append(CognitiveLimitation(
                    f"lim_{uuid.uuid4().hex[:8]}", LIM_VERIFICATION,
                    f"Strategy '{sid}' produced {unv}/{att} unverified completions.",
                    [f"tracker:{sid}"], att, "moderate" if att >= 5 else "low", 0.75,
                    suggested_mechanism_id="prediction_error_learning",
                ))
            if fail_rate >= 0.50:
                lims.append(CognitiveLimitation(
                    f"lim_{uuid.uuid4().hex[:8]}", LIM_POOR_STRATEGY,
                    f"Strategy '{sid}' had high failure_rate={fail_rate:.2f} over {att} attempts.",
                    [f"tracker:{sid}"], att, "moderate" if att >= 5 else "low", 0.80,
                    suggested_mechanism_id="causal_reasoning_graph",
                ))

    if benchmark_reports:
        overfit_count = sum(
            1 for r in benchmark_reports
            if getattr(getattr(r, "generalization", None), "overfitting_detected", False)
        )
        if overfit_count >= 1:
            lims.append(CognitiveLimitation(
                f"lim_{uuid.uuid4().hex[:8]}", LIM_ARCHITECTURAL,
                f"Observed overfitting in {overfit_count} benchmark report(s).",
                [getattr(r, "eval_id", "bench") for r in benchmark_reports],
                len(benchmark_reports), "moderate" if overfit_count >= 2 else "low", 0.85,
                suggested_mechanism_id="hierarchical_curriculum",
            ))

    if world_model is not None:
        conflicts = world_model.get_conflicts(limit=20)
        if len(conflicts) >= req:
            lims.append(CognitiveLimitation(
                f"lim_{uuid.uuid4().hex[:8]}", LIM_KNOWLEDGE,
                f"{len(conflicts)} unresolved World Model conflicts remain.",
                ["world_model:conflicts"], len(conflicts), "moderate" if len(conflicts) >= 5 else "low", 0.70,
                suggested_mechanism_id="causal_reasoning_graph",
            ))

    return lims


@dataclass
class MechanismHypothesis:
    hypothesis_id: str
    limitation_id: str
    observed_limitation: str
    evidence: List[str]
    proposed_mechanism_id: str
    expected_improvement: str
    alternative_explanations: List[str]
    required_capabilities: List[str]
    failure_modes: List[str]
    safety_implications: str
    falsifiable_prediction: str
    benchmark_requirements: List[str]
    novelty_status: str = "not_externally_researched"
    sources: List[str] = field(default_factory=list)
    priority_score: float = 0.0
    priority_rationale: str = ""
    status: str = "proposed"  # proposed | needs_more_research | experiment_designed | rejected | validated
    created_at: str = field(default_factory=_now_iso)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "hypothesis_id": self.hypothesis_id,
            "limitation_id": self.limitation_id,
            "observed_limitation": self.observed_limitation,
            "evidence": list(self.evidence),
            "proposed_mechanism_id": self.proposed_mechanism_id,
            "expected_improvement": self.expected_improvement,
            "alternative_explanations": list(self.alternative_explanations),
            "required_capabilities": list(self.required_capabilities),
            "failure_modes": list(self.failure_modes),
            "safety_implications": self.safety_implications,
            "falsifiable_prediction": self.falsifiable_prediction,
            "benchmark_requirements": list(self.benchmark_requirements),
            "novelty_status": self.novelty_status,
            "sources": list(self.sources),
            "priority_score": round(self.priority_score, 3),
            "priority_rationale": self.priority_rationale,
            "status": self.status,
            "created_at": self.created_at,
        }


def generate_mechanism_hypothesis(
    limitation: CognitiveLimitation,
    *,
    catalog: Optional[MechanismCatalog] = None,
    research_sources: Optional[Sequence[str]] = None,
) -> MechanismHypothesis:
    cat = catalog or MechanismCatalog()
    mid = limitation.suggested_mechanism_id or "causal_reasoning_graph"
    entry = cat.get(mid)
    srcs = list(research_sources or [])
    novelty = "related_literature_recorded" if srcs else "not_externally_researched"
    return MechanismHypothesis(
        hypothesis_id=f"mhyp_{uuid.uuid4().hex[:8]}",
        limitation_id=limitation.limitation_id,
        observed_limitation=limitation.description,
        evidence=list(limitation.evidence_refs),
        proposed_mechanism_id=mid,
        expected_improvement=f"May mitigate '{limitation.limitation_type}' via '{entry.name if entry else mid}'.",
        alternative_explanations=[
            "Data sparsity or noisy observations.",
            "Task-specific tool/environment instability rather than cognitive mechanism flaw.",
        ],
        required_capabilities=list(entry.required_capabilities if entry else []),
        failure_modes=["Added complexity without held-out gain", "Overfitting to benchmark tasks"],
        safety_implications="Must remain isolated from production; no source self-modification or SafetyPolicy changes.",
        falsifiable_prediction=f"Adding '{mid}' improves held-out verified_success_rate without increasing false claims or safety violations.",
        benchmark_requirements=["Paired baseline vs candidate suite", "At least 3 held-out cases across >=2 categories"],
        novelty_status=novelty,
        sources=srcs,
    )


def prioritize_hypotheses(
    hypotheses: Sequence[MechanismHypothesis],
    *,
    max_items: int = 5,
) -> List[MechanismHypothesis]:
    """Bounded deterministic prioritizer with transparent scoring rationale."""
    ranked: List[MechanismHypothesis] = []
    for h in hypotheses:
        ev_score = min(1.0, 0.25 * len(h.evidence))
        lit_bonus = 0.15 if h.sources else 0.0
        test_bonus = 0.20 if h.falsifiable_prediction else 0.0
        cap_penalty = 0.10 * len(h.required_capabilities)
        score = round(max(0.0, min(1.0, 0.35 + ev_score + lit_bonus + test_bonus - cap_penalty)), 3)
        h.priority_score = score
        h.priority_rationale = f"ev={ev_score:.2f}, lit={lit_bonus:.2f}, test={test_bonus:.2f}, cap_pen={cap_penalty:.2f}"
        ranked.append(h)
    ranked.sort(key=lambda x: x.priority_score, reverse=True)
    return ranked[:max(1, int(max_items))]


def design_mechanism_experiment(
    hypothesis: MechanismHypothesis,
    cases: Sequence[ExperimentCase],
    *,
    baseline_strategy: str = "direct_execute",
    min_cases: int = 3,
    simulated: bool = True,
) -> ExperimentSpec:
    """Create a validated Phase 6.6 ExperimentSpec for a mechanism hypothesis."""
    spec = ExperimentSpec(
        experiment_id=f"mexp_{uuid.uuid4().hex[:8]}",
        objective=f"Evaluate proposed mechanism '{hypothesis.proposed_mechanism_id}' against limitation '{hypothesis.limitation_id}'",
        hypothesis=hypothesis.falsifiable_prediction,
        baseline=ExperimentVariant("v_base", "baseline", baseline_strategy, 1),
        candidate=ExperimentVariant("v_mech", "candidate", hypothesis.proposed_mechanism_id, 1, {"experimental": True}),
        cases=list(cases),
        min_cases=min_cases,
        simulated=simulated,
    )
    hypothesis.status = "experiment_designed"
    return spec


class ResearchMemoryStore:
    """Optional additive SQLite store preserving research hypotheses & open questions."""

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
                CREATE TABLE IF NOT EXISTS cognitive_limitations (
                    limitation_id TEXT PRIMARY KEY,
                    limitation_type TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS mechanism_hypotheses (
                    hypothesis_id TEXT PRIMARY KEY,
                    proposed_mechanism_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                );
                """
            )
            conn.commit()
        finally:
            conn.close()

    def save_limitation(self, lim: CognitiveLimitation) -> bool:
        if not self.enabled:
            return False
        conn = self._connect()
        try:
            conn.execute(
                "INSERT OR REPLACE INTO cognitive_limitations (limitation_id, limitation_type, payload_json) VALUES (?, ?, ?)",
                (lim.limitation_id, lim.limitation_type, json.dumps(lim.to_dict(), sort_keys=True)),
            )
            conn.commit()
            return True
        except Exception:
            return False
        finally:
            conn.close()

    def save_hypothesis(self, hyp: MechanismHypothesis) -> bool:
        if not self.enabled:
            return False
        conn = self._connect()
        try:
            conn.execute(
                "INSERT OR REPLACE INTO mechanism_hypotheses (hypothesis_id, proposed_mechanism_id, status, created_at, payload_json) VALUES (?, ?, ?, ?, ?)",
                (hyp.hypothesis_id, hyp.proposed_mechanism_id, hyp.status, hyp.created_at, json.dumps(hyp.to_dict(), sort_keys=True)),
            )
            conn.commit()
            return True
        except Exception:
            return False
        finally:
            conn.close()

    def list_hypotheses(self, limit: int = 50) -> List[Dict[str, Any]]:
        if not self.enabled:
            return []
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT payload_json FROM mechanism_hypotheses ORDER BY created_at DESC LIMIT ?",
                (max(1, int(limit)),),
            ).fetchall()
            return [json.loads(r["payload_json"]) for r in rows]
        except Exception:
            return []
        finally:
            conn.close()
