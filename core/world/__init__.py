"""AETHRON Persistent Personal World Model package (Phase 4.8)."""

from core.world.active_perception import (
    EvidenceEvaluation,
    GAP_CONFLICT,
    GAP_GOAL_EVIDENCE,
    GAP_LOW_CONFIDENCE,
    GAP_MISSING_REL,
    GAP_STALE,
    GAP_UNKNOWN_ATTR,
    GAP_UNVERIFIED,
    KnowledgeGap,
    ObservationPlan,
    detect_knowledge_gaps,
    evaluate_evidence_for_gap,
    plan_observation_for_gap,
    simulate_observation_plan,
)
from core.world.shadow_world import (
    PlanEvaluation,
    ShadowWorld,
    SimulatedAction,
    SimulatedPlan,
    SimulationReport,
    StepSimulation,
)
from core.world.world_model import (
    ENTITY_TYPES,
    FACT_KINDS,
    FACT_STATUSES,
    WorldModel,
)

__all__ = [
    "WorldModel",
    "ENTITY_TYPES",
    "FACT_KINDS",
    "FACT_STATUSES",
    "ShadowWorld",
    "SimulatedAction",
    "SimulatedPlan",
    "StepSimulation",
    "PlanEvaluation",
    "SimulationReport",
]
