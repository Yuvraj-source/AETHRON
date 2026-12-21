"""Cognitive Control Layer for AETHRON Core (Phase 3.8).

Coordinates task assessment, capability-aware provider/model routing, bounded
strategy selection, and honest result evaluation on top of the existing
:class:`AethronOrchestrator`, :class:`IntentClassifier`, :class:`AIProvider`,
and Phase 3.7 memory system.

Design principles:
- Provider-independent: no hardcoded model assumptions in Core logic.
- Privacy-first: never silently switches from local to cloud/paid providers
  unless explicitly opted in.
- Conservative safety: low-confidence classifications never trigger actions.
- Bounded execution: no uncontrolled recursive loops or self-modification.
- Honest evaluation: confident text is never treated as verified execution.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Set

from core.intelligence.intent import (
    ADVICE_DECISION_SUPPORT,
    ALL_INTENTS,
    CASUAL_CONVERSATION,
    CLARIFICATION_REQUIRED,
    FOLLOW_UP_QUESTION,
    GENERAL_QUESTION,
    IntentClassification,
    MEMORY_REQUEST,
    RESEARCH_REQUEST,
    TASK_MISSION_REQUEST,
    TOOL_SKILL_REQUEST,
)
from core.intelligence.providers.base import (
    AIMessage,
    AIProvider,
    AIProviderCapability,
)

# Task complexity tiers.
COMPLEXITY_SIMPLE = "simple"
COMPLEXITY_MODERATE = "moderate"
COMPLEXITY_COMPLEX = "complex"
COMPLEXITY_EXTERNAL_TOOL = "external_tool"
COMPLEXITY_CLARIFICATION = "needs_clarification"

# High-level cognitive execution strategies.
STRATEGY_DIRECT_CHAT = "direct_chat"
STRATEGY_MEMORY_LOOKUP = "memory_lookup"
STRATEGY_RESEARCH = "research"
STRATEGY_MISSION = "mission"
STRATEGY_TOOL = "tool_execution"
STRATEGY_CLARIFY = "clarify"

# Deterministic indicators for complex reasoning tasks.
_COMPLEX_REASONING_RE = re.compile(
    r"\b(?:compare|trade[- ]?offs?|architect(?:ure)?|analyze|analyse|design|"
    r"evaluate|pros and cons|step[- ]by[- ]step|strategy|debug|optimize|"
    r"root cause|derive|prove)\b",
    re.IGNORECASE,
)

# Indicators suggesting a user is asking to remember/update a preference or fact.
_MEMORY_UPDATE_RE = re.compile(
    r"\b(?:remember\s+(?:that|this)|save\s+this|store\s+this|don'?t\s+forget|"
    r"update\s+my\s+preference|forget\s+memory|archive\s+memory)\b",
    re.IGNORECASE,
)


@dataclass
class TaskAssessment:
    """Structured assessment of an incoming user request."""

    intent: str
    confidence: float
    complexity: str
    strategy: str
    required_capabilities: Set[str] = field(default_factory=lambda: {AIProviderCapability.CHAT})
    needs_memory: bool = True
    needs_project_context: bool = False
    needs_research: bool = False
    needs_mission: bool = False
    needs_verification: bool = False
    requires_clarification: bool = False
    is_sensitive_action: bool = False
    is_memory_update: bool = False
    reasoning: str = ""
    classification_source: str = "rules"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "intent": self.intent,
            "confidence": round(self.confidence, 3),
            "complexity": self.complexity,
            "strategy": self.strategy,
            "required_capabilities": sorted(self.required_capabilities),
            "needs_memory": self.needs_memory,
            "needs_project_context": self.needs_project_context,
            "needs_research": self.needs_research,
            "needs_mission": self.needs_mission,
            "needs_verification": self.needs_verification,
            "requires_clarification": self.requires_clarification,
            "is_sensitive_action": self.is_sensitive_action,
            "is_memory_update": self.is_memory_update,
            "reasoning": self.reasoning,
            "classification_source": self.classification_source,
        }


def assess_task(
    user_input: str,
    intent_result: IntentClassification,
    has_project_match: bool = False,
) -> TaskAssessment:
    """Assess complexity, context needs, capabilities, and execution strategy.

    Applies conservative safety rules: a low-confidence action classification
    is downgraded to clarification rather than executing any tool or action.
    """
    text = (user_input or "").strip()
    intent = intent_result.intent
    conf = float(intent_result.confidence)
    required_caps: Set[str] = {AIProviderCapability.CHAT}

    is_mem_update = bool(_MEMORY_UPDATE_RE.search(text))
    is_complex_text = bool(_COMPLEX_REASONING_RE.search(text)) or len(text.split()) >= 28

    if intent == CLARIFICATION_REQUIRED or intent_result.requires_clarification:
        return TaskAssessment(
            intent=intent,
            confidence=conf,
            complexity=COMPLEXITY_CLARIFICATION,
            strategy=STRATEGY_CLARIFY,
            required_capabilities=required_caps,
            needs_memory=False,
            needs_project_context=has_project_match,
            requires_clarification=True,
            reasoning="Request is ambiguous or missing required details.",
        )

    if intent == CASUAL_CONVERSATION:
        return TaskAssessment(
            intent=intent,
            confidence=conf,
            complexity=COMPLEXITY_SIMPLE,
            strategy=STRATEGY_DIRECT_CHAT,
            required_capabilities=required_caps,
            needs_memory=False,
            needs_project_context=False,
            reasoning="Simple conversational turn; no heavy context or mission needed.",
        )

    if intent == MEMORY_REQUEST or is_mem_update:
        return TaskAssessment(
            intent=MEMORY_REQUEST,
            confidence=max(conf, 0.75 if is_mem_update else conf),
            complexity=COMPLEXITY_SIMPLE,
            strategy=STRATEGY_MEMORY_LOOKUP,
            required_capabilities=required_caps,
            needs_memory=True,
            needs_project_context=has_project_match,
            is_memory_update=is_mem_update,
            needs_verification=is_mem_update,
            reasoning="Memory retrieval or update request.",
        )

    if intent == TASK_MISSION_REQUEST:
        required_caps.add(AIProviderCapability.JSON_OUTPUT)
        return TaskAssessment(
            intent=intent,
            confidence=conf,
            complexity=COMPLEXITY_COMPLEX,
            strategy=STRATEGY_MISSION,
            required_capabilities=required_caps,
            needs_memory=True,
            needs_project_context=True,
            needs_mission=True,
            needs_verification=True,
            reasoning="Multi-step goal routed to existing MissionEngine.",
        )

    if intent == TOOL_SKILL_REQUEST:
        # Conservative safety rule: never trigger actions on low confidence.
        if conf < 0.6:
            return TaskAssessment(
                intent=CLARIFICATION_REQUIRED,
                confidence=conf,
                complexity=COMPLEXITY_CLARIFICATION,
                strategy=STRATEGY_CLARIFY,
                required_capabilities=required_caps,
                requires_clarification=True,
                is_sensitive_action=True,
                reasoning="Low-confidence action classification downgraded to clarification.",
            )
        return TaskAssessment(
            intent=intent,
            confidence=conf,
            complexity=COMPLEXITY_EXTERNAL_TOOL,
            strategy=STRATEGY_TOOL,
            required_capabilities=required_caps,
            needs_memory=False,
            needs_project_context=has_project_match,
            needs_verification=True,
            is_sensitive_action=True,
            reasoning="Direct tool/skill request gated by SafetyPolicy.",
        )

    if intent == RESEARCH_REQUEST:
        return TaskAssessment(
            intent=intent,
            confidence=conf,
            complexity=COMPLEXITY_COMPLEX,
            strategy=STRATEGY_RESEARCH,
            required_capabilities=required_caps,
            needs_memory=True,
            needs_project_context=has_project_match,
            needs_research=True,
            needs_verification=True,
            reasoning="Web research request routed to read-only ResearchEngine.",
        )

    if intent in (ADVICE_DECISION_SUPPORT, GENERAL_QUESTION, FOLLOW_UP_QUESTION):
        complexity = COMPLEXITY_COMPLEX if is_complex_text else COMPLEXITY_MODERATE
        return TaskAssessment(
            intent=intent,
            confidence=conf,
            complexity=complexity,
            strategy=STRATEGY_DIRECT_CHAT,
            required_capabilities=required_caps,
            needs_memory=True,
            needs_project_context=True,
            needs_verification=False,
            reasoning=f"Direct response with {complexity} reasoning.",
        )

    return TaskAssessment(
        intent=intent,
        confidence=conf,
        complexity=COMPLEXITY_MODERATE,
        strategy=STRATEGY_DIRECT_CHAT,
        required_capabilities=required_caps,
        needs_memory=True,
        needs_project_context=has_project_match,
        reasoning="Default bounded direct conversation strategy.",
    )


_REFINE_CLASSIFICATION_PROMPT = """Classify the user's request into exactly ONE intent label.
Valid labels:
casual_conversation, general_question, follow_up_question, advice_decision_support,
research_request, memory_request, task_mission_request, tool_skill_request,
clarification_required

Return ONLY JSON:
{"intent": "<label>", "confidence": 0.0}
"""


def refine_classification_with_provider(
    user_input: str,
    rule_result: IntentClassification,
    provider: Optional[AIProvider],
    confidence_threshold: float = 0.6,
) -> IntentClassification:
    """Optionally refine ambiguous rule-based intent using an ``AIProvider``.

    Only invoked when rule confidence is below ``confidence_threshold`` and
    never upgrades an uncertain classification into a direct tool action.
    """
    if provider is None or rule_result.confidence >= confidence_threshold:
        return rule_result
    if rule_result.is_action or rule_result.requires_clarification:
        return rule_result

    try:
        if not provider.is_available():
            return rule_result
        resp = provider.chat([
            AIMessage(role="system", content=_REFINE_CLASSIFICATION_PROMPT),
            AIMessage(role="user", content=(user_input or "").strip()[:400]),
        ])
        raw = (resp.content or "").strip()
        match = re.search(r"\{.*\}", raw, re.DOTALL)
        if not match:
            return rule_result
        data = json.loads(match.group(0))
        label = str(data.get("intent") or "").strip().lower()
        conf = max(0.0, min(float(data.get("confidence", 0.0)), 1.0))
        if label not in ALL_INTENTS or conf < 0.65:
            return rule_result
        # Never let model-assisted classification trigger an unconfirmed action.
        if label == TOOL_SKILL_REQUEST:
            return IntentClassification(
                intent=CLARIFICATION_REQUIRED,
                confidence=conf,
                reasoning="Model suggested action intent; requiring explicit clarification.",
                is_action=False,
                requires_clarification=True,
            )
        return IntentClassification(
            intent=label,
            confidence=conf,
            reasoning=f"Model-refined intent from ambiguous rule result ({rule_result.intent}).",
            is_action=False,
            requires_clarification=(label == CLARIFICATION_REQUIRED),
            keywords_matched=list(rule_result.keywords_matched),
        )
    except Exception:
        return rule_result


# ---------------------------------------------------------------------------
# Adaptive, capability-aware provider / model router
# ---------------------------------------------------------------------------

@dataclass
class ProviderProfile:
    """Metadata describing a provider adapter's suitability and constraints."""

    name: str
    is_local: bool = True
    privacy_safe: bool = True
    requires_credentials: bool = False
    requires_user_consent: bool = False
    preferred_complexities: Set[str] = field(
        default_factory=lambda: {COMPLEXITY_SIMPLE, COMPLEXITY_MODERATE}
    )
    max_context_chars: int = 16000
    notes: str = ""


DEFAULT_PROVIDER_PROFILES: Dict[str, ProviderProfile] = {
    "ollama": ProviderProfile(
        name="ollama",
        is_local=True,
        privacy_safe=True,
        requires_credentials=False,
        requires_user_consent=False,
        preferred_complexities={
            COMPLEXITY_SIMPLE,
            COMPLEXITY_MODERATE,
            COMPLEXITY_COMPLEX,
            COMPLEXITY_EXTERNAL_TOOL,
        },
        max_context_chars=12000,
        notes="Local default provider; zero cloud API cost.",
    ),
    "openai": ProviderProfile(
        name="openai",
        is_local=False,
        privacy_safe=False,
        requires_credentials=True,
        requires_user_consent=True,
        preferred_complexities={
            COMPLEXITY_MODERATE,
            COMPLEXITY_COMPLEX,
        },
        max_context_chars=64000,
        notes="Cloud provider; requires explicit API credentials and consent (no silent fallback).",
    ),
}


@dataclass
class RoutingDecision:
    """Result of selecting a provider for a task."""

    provider: Optional[AIProvider]
    provider_name: str
    model: str
    reason: str
    used_fallback: bool = False
    available: bool = False
    warnings: List[str] = field(default_factory=list)


class ProviderRouter:
    """Extensible, capability-aware provider router.

    Preserves explicit manual provider selection and never silently switches
    from a local provider to a cloud/paid provider without opt-in.
    """

    def __init__(
        self,
        profiles: Optional[Dict[str, ProviderProfile]] = None,
        allow_cloud_fallback: bool = False,
        prefer_local: bool = True,
    ) -> None:
        self._profiles: Dict[str, ProviderProfile] = dict(DEFAULT_PROVIDER_PROFILES)
        if profiles:
            self._profiles.update(profiles)
        self._providers: Dict[str, AIProvider] = {}
        self.allow_cloud_fallback = allow_cloud_fallback
        self.prefer_local = prefer_local

    def register_profile(self, profile: ProviderProfile) -> None:
        """Register metadata for a current or future provider (e.g. Anthropic, Gemini)."""
        self._profiles[profile.name.lower()] = profile

    def register_provider(
        self,
        provider: AIProvider,
        profile: Optional[ProviderProfile] = None,
    ) -> None:
        """Register a concrete provider instance for routing."""
        name = provider.name.lower()
        self._providers[name] = provider
        if profile is not None:
            self._profiles[name] = profile

    def get_profile(self, name: str) -> ProviderProfile:
        return self._profiles.get(
            (name or "").lower(),
            ProviderProfile(name=(name or "unknown").lower(), is_local=False, privacy_safe=False, requires_user_consent=True),
        )

    def select_provider(
        self,
        assessment: TaskAssessment,
        primary: Optional[AIProvider] = None,
        privacy_required: bool = False,
    ) -> RoutingDecision:
        """Choose the best available provider matching ``assessment``."""
        warnings: List[str] = []
        req_caps = set(assessment.required_capabilities)

        def _is_usable(prov: AIProvider, is_fallback: bool = False) -> bool:
            prof = self.get_profile(prov.name)
            if privacy_required and not prof.privacy_safe:
                return False
            if is_fallback and not prof.is_local and not self.allow_cloud_fallback:
                return False
            try:
                prov_caps = set(prov.capabilities)
            except Exception:
                prov_caps = {AIProviderCapability.CHAT}
            if not req_caps.issubset(prov_caps):
                return False
            try:
                return bool(prov.is_available())
            except Exception:
                return False

        # 1. Always honor the explicitly configured primary provider if usable.
        if primary is not None:
            p_name = getattr(primary, "name", "unknown")
            p_model = getattr(primary, "model", "")
            if _is_usable(primary, is_fallback=False):
                return RoutingDecision(
                    provider=primary,
                    provider_name=p_name,
                    model=p_model,
                    reason="Primary configured provider matches required capabilities and is available.",
                    used_fallback=False,
                    available=True,
                )
            warnings.append(
                f"Primary provider '{p_name}' is unavailable or missing required capabilities ({sorted(req_caps)})."
            )

        # 2. Controlled fallback across registered providers.
        candidates = list(self._providers.values())
        if primary is not None:
            candidates = [p for p in candidates if p.name.lower() != primary.name.lower()]

        scored: List[tuple[int, AIProvider]] = []
        for cand in candidates:
            if not _is_usable(cand, is_fallback=True):
                continue
            prof = self.get_profile(cand.name)
            score = 0
            if self.prefer_local and prof.is_local:
                score += 10
            if assessment.complexity in prof.preferred_complexities:
                score += 5
            if prof.privacy_safe:
                score += 2
            scored.append((score, cand))

        if scored:
            scored.sort(key=lambda item: item[0], reverse=True)
            chosen = scored[0][1]
            c_name = getattr(chosen, "name", "unknown")
            c_model = getattr(chosen, "model", "")
            return RoutingDecision(
                provider=chosen,
                provider_name=c_name,
                model=c_model,
                reason=f"Controlled fallback selected '{c_name}' for complexity={assessment.complexity}.",
                used_fallback=primary is not None,
                available=True,
                warnings=warnings,
            )

        if primary is not None:
            return RoutingDecision(
                provider=primary,
                provider_name=getattr(primary, "name", "unknown"),
                model=getattr(primary, "model", ""),
                reason="No available fallback provider matched policy; retaining primary.",
                used_fallback=False,
                available=False,
                warnings=warnings,
            )

        return RoutingDecision(
            provider=None,
            provider_name="none",
            model="",
            reason="No providers registered or available.",
            used_fallback=False,
            available=False,
            warnings=warnings,
        )


# ---------------------------------------------------------------------------
# Honest result evaluation & recovery decision
# ---------------------------------------------------------------------------

@dataclass
class EvaluationResult:
    """Honest evaluation of a response or execution outcome."""

    addressed_objective: bool
    succeeded: bool
    verified: bool
    incomplete: bool
    should_retry: bool
    suggest_fallback_provider: bool
    issues: List[str] = field(default_factory=list)
    summary: str = ""
    # Phase 3.9 structured evaluation extensions (backward compatible defaults).
    generated: bool = True
    sufficiently_complete: bool = True
    evidence_supported: bool = False
    unresolved_uncertainty: bool = False
    needs_more_info: bool = False
    status: str = "unverified"
    evidence_kind: str = "model_claim"
    limitations: List[str] = field(default_factory=list)


class ResultEvaluator:
    """Evaluates response/execution outcomes without overclaiming verification."""

    def evaluate(
        self,
        assessment: TaskAssessment,
        response_text: str,
        *,
        provider_failed: bool = False,
        verified_by_tool: bool = False,
        evidence_supported: bool = False,
        evidence_kind: Optional[str] = None,
        retry_count: int = 0,
        max_retries: int = 1,
    ) -> EvaluationResult:
        text = (response_text or "").strip()
        issues: List[str] = []
        limitations: List[str] = []

        if provider_failed:
            issues.append("Provider failed to produce a response.")
            return EvaluationResult(
                addressed_objective=False,
                succeeded=False,
                verified=False,
                incomplete=True,
                should_retry=(not assessment.is_sensitive_action and retry_count < max_retries),
                suggest_fallback_provider=(not assessment.is_sensitive_action),
                issues=issues,
                summary="Execution incomplete due to provider failure.",
                generated=False,
                sufficiently_complete=False,
                evidence_supported=False,
                unresolved_uncertainty=True,
                needs_more_info=False,
                status="failed",
                evidence_kind="unverified",
            )

        if not text:
            issues.append("Empty response received.")
            return EvaluationResult(
                addressed_objective=False,
                succeeded=False,
                verified=False,
                incomplete=True,
                should_retry=(not assessment.is_sensitive_action and retry_count < max_retries),
                suggest_fallback_provider=False,
                issues=issues,
                summary="No content produced.",
                generated=False,
                sufficiently_complete=False,
                evidence_supported=False,
                unresolved_uncertainty=True,
                needs_more_info=True,
                status="incomplete",
                evidence_kind="unverified",
            )

        # Never claim tool/mission/research work is verified without tool verification.
        is_verified = verified_by_tool if assessment.needs_verification else False
        if assessment.needs_verification and not verified_by_tool:
            issues.append("Outcome has not been independently verified.")
            limitations.append("No independent tool or citation verification was performed.")

        lower = text.lower()
        looks_incomplete = any(
            marker in lower
            for marker in (
                "i cannot connect to my intelligence engine",
                "i encountered a problem",
                "no usable sources",
                "research status: failed",
            )
        )
        if looks_incomplete:
            issues.append("Response reports an error or incomplete execution.")

        has_uncertainty = any(
            m in lower for m in ("not sure", "uncertain", "cannot verify", "needs clarification")
        )
        if looks_incomplete:
            status = "incomplete"
        elif is_verified:
            status = "verified"
        elif evidence_supported:
            status = "supported"
        elif has_uncertainty:
            status = "uncertain"
        else:
            status = "unverified"

        kind = evidence_kind or (
            "tool_result" if is_verified else ("research_evidence" if evidence_supported else "model_claim")
        )

        return EvaluationResult(
            addressed_objective=not looks_incomplete,
            succeeded=not looks_incomplete,
            verified=is_verified,
            incomplete=looks_incomplete,
            should_retry=False,
            suggest_fallback_provider=False,
            issues=issues,
            summary="Completed." if not looks_incomplete else "Completed with errors or missing evidence.",
            generated=True,
            sufficiently_complete=not looks_incomplete,
            evidence_supported=(evidence_supported or is_verified),
            unresolved_uncertainty=(has_uncertainty or (assessment.needs_verification and not is_verified)),
            needs_more_info=looks_incomplete,
            status=status,
            evidence_kind=kind,
            limitations=limitations,
        )


@dataclass
class CognitiveDecision:
    """Compact runtime snapshot of the last cognitive control cycle."""

    assessment: TaskAssessment
    routing: RoutingDecision
    evaluation: Optional[EvaluationResult] = None
    memory_char_budget: int = 1800
    detected_project: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "assessment": self.assessment.to_dict(),
            "provider": self.routing.provider_name,
            "model": self.routing.model,
            "used_fallback": self.routing.used_fallback,
            "routing_reason": self.routing.reason,
            "detected_project": self.detected_project,
            "memory_char_budget": self.memory_char_budget,
            "evaluation": (
                {
                    "succeeded": self.evaluation.succeeded,
                    "verified": self.evaluation.verified,
                    "incomplete": self.evaluation.incomplete,
                    "issues": list(self.evaluation.issues),
                }
                if self.evaluation is not None
                else None
            ),
        }
