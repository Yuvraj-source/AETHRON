"""Parent–Jr. Cognitive Collaboration, Comparative Learning & Evolution (Phase 8.9).

Extends Phase 8.8 ``JrAethronManager`` so Master AETHRON can coordinate
bounded specialist teams, detect disagreements, synthesize cautious answers,
extract candidate lessons, and propose supervised strategy improvements.

Hard invariants:
- No recursive spawning or unrestricted agent swarms.
- Unverified child outputs are NEVER promoted to ``verified=True``.
- Candidate lessons always start with ``validation_status='candidate'``.
- Improvement proposals always start ``pending_review`` (explicit human
  approval required before adoption; never auto-adopted from 1 task).
"""

from __future__ import annotations

import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Sequence, Set

from core.intelligence.jr_aethron import (
    JrAethronInstance,
    JrAethronManager,
    JrTaskResult,
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class CandidateLesson:
    lesson_id: str
    lesson_type: str  # specialist_fit | tool_reliability | disagreement_signal | unnecessary_delegation
    summary: str
    profile_id: str
    provenance: str
    supporting_records: List[str] = field(default_factory=list)
    contradictory_evidence: List[str] = field(default_factory=list)
    confidence: float = 0.35
    applicability_scope: str = "general"
    validation_status: str = "candidate"  # candidate | validated | rejected

    def __post_init__(self) -> None:
        # Single-task conservative cap.
        if len(self.supporting_records) <= 1:
            self.confidence = min(self.confidence, 0.45)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class CollaborationProposal:
    proposal_id: str
    target_area: str  # task_routing | specialist_selection | verification_policy | delegation_threshold
    proposed_change: str
    provenance: str
    supporting_task_ids: List[str] = field(default_factory=list)
    confidence: float = 0.4
    applicability_scope: str = "general"
    contradictory_evidence: List[str] = field(default_factory=list)
    status: str = "pending_review"  # pending_review | approved | rejected | rolled_back
    timestamp: str = field(default_factory=_now_iso)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class CollaborationResult:
    collab_id: str
    objective: str
    selected_profiles: List[str]
    task_results: List[JrTaskResult]
    disagreements: List[str]
    synthesis: str
    verified: bool
    final_status: str  # completed_verified | completed_unverified | conflict_unresolved | cancelled | failed
    candidate_lessons: List[CandidateLesson] = field(default_factory=list)
    proposals: List[CollaborationProposal] = field(default_factory=list)
    latency_s: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["task_results"] = [r.to_dict() for r in self.task_results]
        d["candidate_lessons"] = [l.to_dict() for l in self.candidate_lessons]
        d["proposals"] = [p.to_dict() for p in self.proposals]
        return d


class ParentJrCollaborator:
    """Supervises bounded collaboration between Master AETHRON and Jr. instances."""

    def __init__(
        self,
        manager: Optional[JrAethronManager] = None,
        *,
        max_specialists: int = 3,
    ) -> None:
        self.manager = manager or JrAethronManager()
        self.max_specialists = max(1, int(max_specialists))
        self._lessons: List[CandidateLesson] = []
        self._proposals: Dict[str, CollaborationProposal] = {}

    def select_profiles_for_task(self, objective: str) -> List[str]:
        """Deterministically choose bounded Jr. profiles suited to ``objective``."""
        low = (objective or "").lower()
        picked: List[str] = []
        if any(w in low for w in ("research", "evidence", "source", "investigate", "find")):
            picked.append("research_jr")
        if any(w in low for w in ("plan", "steps", "roadmap", "decompose", "design")):
            picked.append("planning_jr")
        if any(w in low for w in ("verify", "check", "audit", "validate", "contradiction", "review")):
            picked.append("verification_jr")
        if any(w in low for w in ("experiment", "benchmark", "test", "hypothesis")):
            picked.append("experimental_jr")
        if not picked:
            picked.append("local_jr")
        return picked[: self.max_specialists]

    def collaborate(
        self,
        objective: str,
        executor_fn: Callable[[JrAethronInstance, str], Dict[str, Any]],
        *,
        profile_ids: Optional[Sequence[str]] = None,
        available_capabilities: Optional[Set[str]] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> CollaborationResult:
        t0 = time.monotonic()
        cid = f"col_{uuid.uuid4().hex[:8]}"
        if cancel_event and cancel_event.is_set():
            return CollaborationResult(
                collab_id=cid, objective=objective, selected_profiles=[],
                task_results=[], disagreements=[], synthesis="Collaboration cancelled before start.",
                verified=False, final_status="cancelled", latency_s=round(time.monotonic() - t0, 4),
            )

        chosen = list(profile_ids or self.select_profiles_for_task(objective))[: self.max_specialists]
        results: List[JrTaskResult] = []
        lessons: List[CandidateLesson] = []
        proposals: List[CollaborationProposal] = []

        for pid in chosen:
            if cancel_event and cancel_event.is_set():
                break
            profile = self.manager.profiles.get(pid)
            if profile is None:
                continue
            caps = available_capabilities if available_capabilities is not None else set(profile.required_capabilities)
            inst = self.manager.create_instance(pid, objective, available_capabilities=caps)
            res = self.manager.assign_task(inst.instance_id, objective, executor_fn, cancel_event=cancel_event)
            results.append(res)

            # Extract conservative candidate lesson (never auto-trusted).
            lesson = CandidateLesson(
                lesson_id=f"cl_{uuid.uuid4().hex[:8]}",
                lesson_type="specialist_fit" if res.status.startswith("completed") else "tool_reliability",
                summary=f"{pid} returned status={res.status} (verified={res.verified}) on task.",
                profile_id=pid,
                provenance=f"collab:{cid}:{inst.instance_id}",
                supporting_records=[res.task_id],
                contradictory_evidence=list(res.unsupported_claims),
                confidence=0.40 if res.verified else 0.25,
                validation_status="candidate",
            )
            lessons.append(lesson)
            self._lessons.append(lesson)

        disagreements: List[str] = []
        statuses = {r.status for r in results}
        if "completed_verified" in statuses and ({"failed", "blocked", "completed_unverified"} & statuses):
            disagreements.append("Specialists returned mixed verification/completion statuses.")
        if any(r.unsupported_claims for r in results):
            disagreements.append("One or more specialists produced unsupported/overclaimed statements.")
        distinct_outputs = {r.output.strip().lower() for r in results if r.output.strip()}
        if len(distinct_outputs) > 1 and any("not " in o or "contradict" in o or "conflict" in o for o in distinct_outputs):
            disagreements.append("Specialists produced potentially conflicting conclusions.")

        # Hard invariant: verified ONLY if at least one result is genuinely verified,
        # NO disagreements exist, and NO unsupported claims occurred.
        all_verified = bool(results) and all(r.verified for r in results) and not disagreements

        if disagreements:
            final_status = "conflict_unresolved"
            synthesis = (
                f"Parent synthesis (unresolved conflict across {len(results)} specialist(s)): "
                + "; ".join(disagreements)
            )
            prop = CollaborationProposal(
                proposal_id=f"prop_{uuid.uuid4().hex[:8]}",
                target_area="verification_policy",
                proposed_change="Require independent review before accepting conflicting specialist outputs.",
                provenance=f"collab:{cid}",
                supporting_task_ids=[r.task_id for r in results],
                confidence=0.45,
                contradictory_evidence=list(disagreements),
                status="pending_review",
            )
            proposals.append(prop)
            self._proposals[prop.proposal_id] = prop
        elif not results:
            final_status = "failed"
            synthesis = "No specialist tasks executed."
        elif all_verified:
            final_status = "completed_verified"
            synthesis = "Parent synthesis (verified): " + " | ".join(r.output for r in results if r.output)
        else:
            final_status = "completed_unverified"
            synthesis = "Parent synthesis (unverified): " + " | ".join(r.output for r in results if r.output)

        return CollaborationResult(
            collab_id=cid,
            objective=objective,
            selected_profiles=chosen,
            task_results=results,
            disagreements=disagreements,
            synthesis=synthesis,
            verified=all_verified,
            final_status=final_status,
            candidate_lessons=lessons,
            proposals=proposals,
            latency_s=round(time.monotonic() - t0, 4),
        )

    def approve_proposal(self, proposal_id: str) -> CollaborationProposal:
        p = self._proposals[proposal_id]
        p.status = "approved"
        return p

    def reject_proposal(self, proposal_id: str) -> CollaborationProposal:
        p = self._proposals[proposal_id]
        p.status = "rejected"
        return p

    def rollback_proposal(self, proposal_id: str) -> CollaborationProposal:
        p = self._proposals[proposal_id]
        p.status = "rolled_back"
        return p

    def list_lessons(self) -> List[CandidateLesson]:
        return list(self._lessons)

    def list_proposals(self) -> List[CollaborationProposal]:
        return list(self._proposals.values())

    def compare_approaches(
        self,
        objective: str,
        *,
        parent_baseline_fn: Callable[[str], Dict[str, Any]],
        specialist_executor_fn: Callable[[JrAethronInstance, str], Dict[str, Any]],
    ) -> Dict[str, Any]:
        """Compare parent-only baseline, single Jr., and multi-Jr. collaboration."""
        base_raw = parent_baseline_fn(objective) or {}
        single_res = self.collaborate(objective, specialist_executor_fn, profile_ids=self.select_profiles_for_task(objective)[:1])
        multi_res = self.collaborate(objective, specialist_executor_fn)
        return {
            "objective": objective,
            "parent_baseline": {"status": base_raw.get("status", "unknown"), "verified": bool(base_raw.get("verified", False))},
            "single_jr": {"profiles": single_res.selected_profiles, "status": single_res.final_status, "verified": single_res.verified},
            "multi_jr": {"profiles": multi_res.selected_profiles, "status": multi_res.final_status, "verified": multi_res.verified, "disagreements": multi_res.disagreements},
        }
