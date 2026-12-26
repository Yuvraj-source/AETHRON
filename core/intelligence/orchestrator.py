"""Unified AETHRON Core orchestrator.

The orchestrator is the single intelligence entry point for AETHRON. It owns
identity, personality, context, memory, task state, safety policy, and
conversation state, and delegates only text generation to a replaceable
:class:`AIProvider`.

Switching providers does not change AETHRON's identity, memory, conversation
state, or capabilities because those live here, not in the provider.
"""

from __future__ import annotations

from collections import deque
import logging
from pathlib import Path
import re
from typing import Deque, List, Optional

_logger = logging.getLogger(__name__)

_MEMORY_CUE_RE = re.compile(
    r"\b(?:i\s+am|i'm|i\s+prefer|i\s+like|i\s+love|i\s+hate|i\s+dislike|i\s+use|"
    r"i\s+work|i\s+live|i\s+want|i\s+need|i\s+plan|i\s+decided|i\s+switched|"
    r"i\s+build|i\s+built|i\s+started|i\s+finished|my\s+\w+|remember|save\s+this|"
    r"note\s+that|don't\s+forget|call\s+me|prefer\s+to|my\s+goal|my\s+project)\b",
    re.IGNORECASE,
)


def _should_extract_memories(user_message: str, intent: Optional[str] = None) -> bool:
    """Return True only when a user message may contain durable personal facts."""
    if intent == "memory_request":
        return True
    return bool(_MEMORY_CUE_RE.search(user_message or ""))

from core.intelligence.clarification import ClarificationHandler
from core.intelligence.cognitive import (
    CognitiveDecision,
    ProviderRouter,
    ResultEvaluator,
    TaskAssessment,
    RoutingDecision,
    assess_task,
)
from core.intelligence.verification import (
    OutcomeLearner,
    OutcomeSignal,
    RECOVERY_RETRY_TRANSIENT,
    RECOVERY_SWITCH_PROVIDER,
    RecoveryController,
    VerificationEngine,
)
from core.intelligence.context import ContextAssembler
from core.intelligence.conversation_state import ConversationState
from core.intelligence.identity import (
    AethronIdentity,
    DEFAULT_IDENTITY,
    is_greeting,
    greeting_response,
)
from core.intelligence.intent import (
    IntentClassifier,
    RESEARCH_REQUEST,
    TASK_MISSION_REQUEST,
    detect_mission_command,
)
from core.intelligence.providers.base import (
    AIProvider,
    AIProviderCapability,
    ProviderCapabilityError,
    ProviderError,
    ProviderUnavailableError,
)
from core.intelligence.references import ReferenceResolver
from core.intelligence.safety import DEFAULT_SAFETY_POLICY, SafetyPolicy
from core.intelligence.skills.builtin import register_builtin_skills
from core.intelligence.skills.registry import SkillRegistry
from core.missions.mission_commands import _format_mission, _resolve_mission_id
from core.missions.mission_engine import MissionEngine
from core.missions.mission_executor import MissionExecutor
from core.missions.mission_planner import plan_mission_result

# Memory store is the persistent SQLite layer. Imported here (not in the
# provider) so memory remains owned by AETHRON Core.
from core.memory import memory_store  # noqa: E402  (module-level import is fine)

# Research capability (Phase 2.9).
from core.research.research_engine import ResearchEngine  # noqa: E402
from core.research.search_provider import DuckDuckGoSearchProvider  # noqa: E402


class AethronOrchestrator:
    """Central intelligence orchestrator for AETHRON Core."""

    def __init__(
        self,
        provider: Optional[AIProvider] = None,
        identity: Optional[AethronIdentity] = None,
        safety: Optional[SafetyPolicy] = None,
        mission_engine: Optional[MissionEngine] = None,
        skill_registry: Optional[SkillRegistry] = None,
        mission_executor: Optional[MissionExecutor] = None,
        provider_router: Optional[ProviderRouter] = None,
        evaluator: Optional[ResultEvaluator] = None,
        runtime_db_dir: Optional[str | Path] = None,
        world_model=None,
        experience_store=None,
        prediction_error_store=None,
        strategy_selector=None,
        self_evaluation_cycle=None,
    ) -> None:
        self.provider = provider
        self.identity = identity or DEFAULT_IDENTITY
        self.safety = safety or DEFAULT_SAFETY_POLICY
        self.context = ContextAssembler(identity=self.identity, memory_store=memory_store)
        self.conversation = ConversationState()
        self.provider_router = provider_router or ProviderRouter()
        self.evaluator = evaluator or ResultEvaluator()
        self.verifier = VerificationEngine()
        self.recovery = RecoveryController()
        self.outcome_learner = OutcomeLearner()
        self.last_decision: Optional[CognitiveDecision] = None
        self._cognitive_trace: Deque[dict] = deque(maxlen=50)
        self._intent_classifier = IntentClassifier()
        self._reference_resolver = ReferenceResolver(self.conversation)
        self._clarification_handler = ClarificationHandler(safety=self.safety)
        self._last_response: Optional[str] = None
        self._search_provider = DuckDuckGoSearchProvider()
        self._research_engine = ResearchEngine(
            search_provider=self._search_provider,
            ai_provider=None,  # Set lazily when provider is resolved.
        )
        self._last_research_sources: List[dict] = []
        # Mission stack is initialized lazily unless injected so ordinary
        # chat/greeting paths do not open data/aethron_missions.db unnecessarily.
        self._mission_engine = mission_engine
        self._skill_registry = skill_registry
        self._mission_executor = mission_executor
        self._pending_goal_mission_id: Optional[str] = None
        # Phase 10.6: shared, lazily initialized cognitive runtime stores.
        self._runtime_db_dir: Optional[Path] = Path(runtime_db_dir) if runtime_db_dir is not None else None
        self._world_model = world_model
        self._experience_store = experience_store
        self._prediction_error_store = prediction_error_store
        self._strategy_selector = strategy_selector
        self._self_evaluation_cycle = self_evaluation_cycle

    def _runtime_path(self, filename: str) -> Path:
        base = self._runtime_db_dir if self._runtime_db_dir is not None else Path("data")
        base.mkdir(parents=True, exist_ok=True)
        return base / filename

    def get_world_model(self):
        """Return shared persistent :class:`WorldModel` (lazy, graceful fallback)."""
        if self._world_model is None:
            try:
                from core.world.world_model import WorldModel

                db_path = self._runtime_path("world_model.db") if self._runtime_db_dir is not None else None
                self._world_model = WorldModel(db_path=db_path)
            except Exception as exc:
                _logger.warning("WorldModel initialization failed: %s", exc)
                return None
        return self._world_model

    def get_experience_store(self):
        """Return shared persistent :class:`ExperienceStore` (lazy, graceful fallback)."""
        if self._experience_store is None:
            try:
                from core.intelligence.experience import ExperienceStore

                self._experience_store = ExperienceStore(
                    db_path=self._runtime_path("experience.db"),
                    outcome_learner=self.outcome_learner,
                )
            except Exception as exc:
                _logger.warning("ExperienceStore initialization failed: %s", exc)
                return None
        return self._experience_store

    def get_prediction_error_store(self):
        """Return shared persistent :class:`PredictionErrorStore` (lazy, graceful fallback)."""
        if self._prediction_error_store is None:
            try:
                from core.intelligence.prediction_error_learning import PredictionErrorStore

                self._prediction_error_store = PredictionErrorStore(
                    db_path=self._runtime_path("prediction_errors.db"),
                )
            except Exception as exc:
                _logger.warning("PredictionErrorStore initialization failed: %s", exc)
                return None
        return self._prediction_error_store

    def get_strategy_selector(self):
        """Return shared :class:`CognitiveStrategySelector` (lazy)."""
        if self._strategy_selector is None:
            from core.intelligence.strategies import (
                CognitiveStrategySelector,
                StrategyPerformanceTracker,
                StrategyRegistry,
            )

            self._strategy_selector = CognitiveStrategySelector(
                registry=StrategyRegistry(),
                performance_tracker=StrategyPerformanceTracker(),
            )
        return self._strategy_selector

    def get_self_evaluation_cycle(self):
        """Return shared human-gated :class:`SelfEvaluationCycle` (lazy)."""
        if self._self_evaluation_cycle is None:
            from core.intelligence.self_evaluation_cycle import SelfEvaluationCycle

            self._self_evaluation_cycle = SelfEvaluationCycle()
        return self._self_evaluation_cycle

    def get_cognitive_runtime(self) -> dict:
        """Return shared core cognitive runtime components (Phase 10.6)."""
        return {
            "world_model": self.get_world_model(),
            "experience_store": self.get_experience_store(),
            "prediction_error_store": self.get_prediction_error_store(),
            "strategy_selector": self.get_strategy_selector(),
            "self_evaluation_cycle": self.get_self_evaluation_cycle(),
        }

    def _get_skill_registry(self) -> SkillRegistry:
        if self._skill_registry is None:
            if self._mission_executor is not None:
                self._skill_registry = self._mission_executor.registry
            else:
                self._skill_registry = register_builtin_skills()
        return self._skill_registry

    def _get_mission_engine(self) -> MissionEngine:
        if self._mission_engine is None:
            if self._mission_executor is not None:
                self._mission_engine = self._mission_executor.engine
            else:
                self._mission_engine = MissionEngine()
        return self._mission_engine

    def _get_mission_executor(self) -> MissionExecutor:
        if self._mission_executor is None:
            self._mission_executor = MissionExecutor(
                engine=self._get_mission_engine(),
                safety=self.safety,
                registry=self._get_skill_registry(),
                provider=self.provider,
            )
        return self._mission_executor

    def get_agent_coordinator(self, world_model=None):
        """Return a Master-supervised :class:`AgentCoordinator` sharing Core policy."""
        from core.intelligence.agents import AgentCoordinator

        return AgentCoordinator(
            safety=self.safety,
            registry=self._get_skill_registry(),
            provider=self.provider,
            research_engine=self._research_engine,
            world_model=world_model,
        )

    def coordinate_goal(self, user_goal: str, *, parallel: bool = False, skill_task=None, world_model=None, simulate: bool = False):
        """Delegate a complex goal through Master AETHRON's specialist coordinator."""
        return self.get_agent_coordinator(world_model=world_model).coordinate_goal(
            user_goal, parallel=parallel, skill_task=skill_task, simulate=simulate
        )

    def run_cognitive_loop(
        self,
        user_goal: str,
        *,
        world_model=None,
        experience_store=None,
        strategy_selector_engine=None,
        prediction_error_store=None,
        capabilities=None,
        use_shadow_world: bool = False,
        use_agent_coordinator: bool = False,
        permission_granted: bool = False,
        use_runtime_stores: bool = True,
        **kwargs,
    ):
        """Execute a bounded, inspectable integrated cognitive cycle (Phase 5.5–10.6)."""
        from core.intelligence.cognitive_loop import IntegratedCognitiveLoop

        if use_runtime_stores:
            world_model = world_model if world_model is not None else self.get_world_model()
            experience_store = experience_store if experience_store is not None else self.get_experience_store()
            prediction_error_store = (
                prediction_error_store if prediction_error_store is not None else self.get_prediction_error_store()
            )
            strategy_selector_engine = (
                strategy_selector_engine if strategy_selector_engine is not None else self.get_strategy_selector()
            )

        coordinator = self.get_agent_coordinator(world_model=world_model) if use_agent_coordinator else None
        loop = IntegratedCognitiveLoop(
            world_model=world_model,
            safety=self.safety,
            agent_coordinator=coordinator,
            verifier=self.verifier,
            outcome_learner=self.outcome_learner,
            experience_store=experience_store,
            strategy_selector_engine=strategy_selector_engine,
            prediction_error_store=prediction_error_store,
            capabilities=capabilities,
        )
        return loop.run(
            user_goal,
            use_shadow_world=use_shadow_world,
            use_agent_coordinator=use_agent_coordinator,
            permission_granted=permission_granted,
            **kwargs,
        )

    def get_operational_assessment(
        self,
        *,
        experience_store=None,
        performance_tracker=None,
        recent_cycles=None,
        ollama_reachable=None,
        installed_models=None,
    ):
        """Return an honest, probe-backed operational self-assessment (Phase 6.0)."""
        from core.intelligence.operational import (
            OperationalSelfAssessment,
            probe_operational_capabilities,
        )

        caps = probe_operational_capabilities(
            ollama_reachable=ollama_reachable,
            installed_models=installed_models,
        )
        return OperationalSelfAssessment(
            capabilities=caps,
            experience_store=experience_store,
            performance_tracker=performance_tracker,
            recent_cycles=recent_cycles,
        )

    def get_daily_briefing(self, goal_store, *, world_model=None):
        """Return a grounded on-demand daily briefing (Phase 6.1)."""
        return goal_store.generate_daily_briefing(world_model=world_model)

    def run_proactive_review(self, goal_store, *, trigger_source: str = "goal_review", world_model=None):
        """Run one bounded proactive trigger pass (Phase 6.2)."""
        from core.intelligence.daily_intelligence import ProactiveEngine, ProactiveScheduler

        engine = ProactiveEngine(goal_store)
        scheduler = ProactiveScheduler(engine)
        return scheduler.trigger(trigger_source, world_model=world_model)

    def run_scientific_investigation(
        self,
        question: str,
        *,
        candidates,
        evidence_executor,
        context_kind: str = "tool",
        causal_world_model=None,
        approved: bool = False,
        limits=None,
    ):
        """Execute a bounded scientific investigation lifecycle (Phase 7.5)."""
        import uuid as _uuid
        from core.intelligence.scientific_investigation import (
            InvestigationGoal,
            ScientificInvestigationLoop,
        )

        goal = InvestigationGoal(
            investigation_id=f"inv_{_uuid.uuid4().hex[:8]}",
            question=question,
            context_kind=context_kind,
        )
        loop = ScientificInvestigationLoop(causal_world_model=causal_world_model, limits=limits)
        return loop.run(goal, candidates=candidates, evidence_executor=evidence_executor, approved=approved)

    def run_adaptive_investigation(
        self,
        question: str,
        *,
        hypotheses,
        executor_fn,
        available_tools=None,
        max_steps: int = 5,
        max_switches: int = 3,
        execution_mode: str = "deterministic_fixture",
        adaptive: bool = True,
    ):
        """Run an integrated adaptive investigation with strategy switching (Phase 7.9)."""
        import uuid as _uuid
        from core.intelligence.adaptive_investigation import (
            AdaptiveInvestigationRequest,
            AdaptiveInvestigationRunner,
        )

        req = AdaptiveInvestigationRequest(
            investigation_id=f"ainv_{_uuid.uuid4().hex[:8]}",
            question=question,
            hypotheses=list(hypotheses),
            available_tools=available_tools,
            max_steps=max_steps,
            max_switches=max_switches,
            execution_mode=execution_mode,
        )
        return AdaptiveInvestigationRunner().run(req, executor_fn, adaptive=adaptive)

    def see_and_answer(
        self,
        question: str = "Describe what you see.",
        *,
        image_path=None,
        explicit_camera_permission: bool = False,
        model=None,
        world_model=None,
    ):
        """Analyze an image file or authorized webcam frame via the vision layer."""
        from core.vision.inference import capture_and_analyze, run_vision_inference

        if image_path is not None:
            return run_vision_inference(image_path, question=question, model=model)
        return capture_and_analyze(
            question=question,
            explicit_permission=explicit_camera_permission,
            model=model,
            world_model=world_model,
        )

    # -- provider resolution ---------------------------------------------

    def _resolve_provider(self) -> AIProvider:
        if self.provider is not None:
            return self.provider
        # Lazy import keeps core importable without a live Ollama server and
        # avoids a module-load cycle with providers.ollama -> brain.
        from core.intelligence.providers import get_default_provider

        return get_default_provider()

    def set_provider(self, provider: AIProvider) -> None:
        """Swap the active provider without rebuilding the Core.

        Identity, memory, conversation state, context, safety policy, and
        mission state are untouched; only the text-generation delegate
        changes. Passing ``None`` restores lazy resolution of the configured
        default provider.
        """
        if provider is not None and not isinstance(provider, AIProvider):
            raise TypeError("provider must be an instance of AIProvider.")
        self.provider = provider
        if self._mission_executor is not None:
            self._mission_executor.provider = provider

    # -- public API ------------------------------------------------------

    def process(self, user_message: str) -> str:
        """Process a user message end-to-end and return AETHRON's response.

        Steps:
          1. Validate input.
          2. Handle greetings deterministically (no model call).
          3. Check provider availability.
          4. Hydrate conversation state from recent history.
          5. Classify intent and resolve references.
          6. Request clarification when the request is ambiguous.
          7. Assemble context (identity + summaries + memories + history +
             resolved references).
          8. Ask the provider for a completion.
          9. Persist the interaction.
          10. Extract durable memories if the provider supports it.
        """
        if not isinstance(user_message, str) or not user_message.strip():
            return "I didn't catch that. Could you say that again?"

        user_message = user_message.strip()

        # Simple greetings are answered without involving the model so
        # identity and personality stay deterministic and cheap.
        if is_greeting(user_message):
            from core.intelligence.identity import AKARI_GREETING_RESPONSE
            low_g = user_message.lower()
            response = (
                AKARI_GREETING_RESPONSE
                if ("akari" in low_g or "wassup" in low_g or "wazzup" in low_g or "what's up" in low_g or "whats up" in low_g)
                else greeting_response()
            )
            self._record_interaction(user_message, response)
            self.conversation.record_assistant(response)
            self._record_trace(
                path="greeting_fast_path",
                intent="casual_conversation",
                strategy="deterministic_greeting",
                provider="none",
                model="",
                status="completed",
                verified=False,
                evidence_kind="deterministic",
            )
            return response

        # Handle single-use explicit WhatsApp approval response (never blanket approval).
        pending_wa = getattr(self, "_pending_whatsapp_command", None)
        if pending_wa:
            low_wa = user_message.lower().strip(" .!?")
            if low_wa in ("no", "deny", "cancel", "nope", "stop", "don't", "do not"):
                self._pending_whatsapp_command = None
                resp = "[blocked_policy] WhatsApp action cancelled per your decision. Nothing was executed."
                self._record_interaction(user_message, resp)
                return resp
            if low_wa in ("yes", "approve", "i approve", "yes approve", "go ahead", "confirm"):
                self._pending_whatsapp_command = None
                resp = (
                    f"[blocked_policy] Approval noted for '{pending_wa}', "
                    "but automated WhatsApp interaction remains disabled by hard safety exclusion. "
                    "No WhatsApp content was read or sent. Please complete it manually in WhatsApp."
                )
                self._record_interaction(user_message, resp)
                return resp

        # Strip optional leading wake/address/politeness prefixes so voice & typed
        # commands like "Akari, please open Chrome and play..." always route consistently.
        low_clean = user_message.strip()
        for _ in range(4):
            stripped = re.sub(
                r"^(?:(?:hey|hi|hello)[,!.\s]+)?(?:akari|akira|aethron)[,!.\s]+|"
                r"^(?:no|ok|okay|well|so|any|um|uh)[,!\s]+|"
                r"^(?:please|can\s+you|could\s+you|would\s+you|go\s+ahead\s+and)\s+|"
                r"^i\s+(?:want|would\s+like|need)\s+(?:you\s+)?to\s+",
                "",
                low_clean,
                flags=re.IGNORECASE,
            ).strip()
            if stripped == low_clean:
                break
            low_clean = stripped

        # Immediate deterministic interrupt / cancel / control fast-path (zero LLM delay).
        from core.voice.companion_service import classify_control_command
        ctrl_kind = classify_control_command(user_message)
        if ctrl_kind == "stop_speaking":
            try:
                from core.voice import voice_engine
                voice_engine.stop()
            except Exception:
                pass
            return "[completed_verified] Stopped speaking."
        if ctrl_kind == "cancel":
            ev = getattr(self, "_cancel_event", None)
            if ev is not None:
                ev.set()
            self._pending_whatsapp_command = None
            try:
                from core.voice import voice_engine
                voice_engine.stop()
            except Exception:
                pass
            return "[cancelled] Cancelled active task and cleared pending approval."
        if ctrl_kind == "mute":
            return "[completed_verified] Hands-free listening disabled requested."
        if ctrl_kind == "shutdown":
            try:
                from core.voice import voice_engine
                voice_engine.stop()
            except Exception:
                pass
            return "[completed_verified] Shutdown requested."

        # Explicit local clock/date query (always answered accurately from Windows local clock).
        _is_time_q = bool(re.fullmatch(
            r"(?:what(?:'s|\s+is)\s+(?:the\s+)?(?:current\s+)?time(?:\s+(?:right\s+)?now)?|"
            r"what\s+time\s+is\s+it(?:\s+(?:right\s+)?now)?|"
            r"tell\s+me\s+the\s+(?:current\s+)?time|current\s+time|time\s+please)[.?!]*",
            low_clean,
            re.IGNORECASE,
        ))
        _is_date_q = bool(re.fullmatch(
            r"(?:what(?:'s|\s+is)\s+(?:today'?s?|the\s+current)\s+date|"
            r"what\s+date\s+is\s+it(?:\s+today)?|"
            r"what\s+day\s+is\s+(?:it|today)|"
            r"today'?s?\s+date|current\s+date|tell\s+me\s+the\s+date)[.?!]*",
            low_clean,
            re.IGNORECASE,
        ))
        _is_datetime_q = bool(re.fullmatch(
            r"(?:what(?:'s|\s+is)\s+(?:the\s+)?(?:current\s+)?(?:time\s+and\s+date|date\s+and\s+time)|"
            r"current\s+(?:time\s+and\s+date|date\s+and\s+time)|"
            r"tell\s+me\s+the\s+(?:time\s+and\s+date|date\s+and\s+time))[.?!]*",
            low_clean,
            re.IGNORECASE,
        ))
        if _is_time_q or _is_date_q or _is_datetime_q:
            from datetime import datetime as _dt
            local_now = _dt.now().astimezone()
            now_str = local_now.strftime("%I:%M %p").lstrip("0")
            date_str = local_now.strftime("%A, %B %d, %Y").replace(" 0", " ")
            tz_name = local_now.tzname() or ""
            tz_suffix = f" ({tz_name})" if tz_name else ""
            if _is_datetime_q:
                response = f"It's {now_str}{tz_suffix} on {date_str}."
            elif _is_date_q:
                response = f"Today is {date_str}{tz_suffix}."
            else:
                response = f"It's {now_str}{tz_suffix}."
            self._record_interaction(user_message, response)
            self.conversation.record_user(user_message)
            self.conversation.record_assistant(response)
            self._record_trace(
                path="clock_fast_path",
                intent="system_info",
                strategy="deterministic_clock",
                provider="none",
                model="",
                status="completed_verified",
                verified=True,
                evidence_kind="system_clock",
            )
            return response

        # Direct user-directed browser/app/file execution (honest status reporting, never LLM roleplay!).
        _is_direct_action = bool(re.match(
            r"^(?:open|launch|start|create|go\s+to|play|watch|find|look\s+(?:for|up)|"
            r"search\s+(?:youtube|the\s+web|google|browser|for)|calculate|compute)\b",
            low_clean,
            re.IGNORECASE,
        )) or bool(re.search(
            r"\b(?:create|make)\s+(?:a\s+)?(?:new\s+)?(?:blank\s+)?(?:word|docx)\s+(?:file|document|doc)\b",
            low_clean,
            re.IGNORECASE,
        )) or bool(re.search(
            r"\b(?:want|would\s+like|need)\s+(?:you\s+)?to\s+(?:search|look\s+(?:for|up)|find|play|watch|open|launch|create)\b",
            low_clean,
            re.IGNORECASE,
        ))
        if _is_direct_action:
            direct_resp = self._try_direct_user_action(low_clean)
            if direct_resp is not None:
                self._record_interaction(user_message, direct_resp)
                self.conversation.record_user(user_message)
                self.conversation.record_assistant(direct_resp)
                self._last_response = direct_resp
                return direct_resp

        # Explicit mission lifecycle commands (status/list/resume/pause/cancel/
        # approve/recover/why-blocked) are handled by Core directly without
        # requiring an LLM round-trip.
        mission_cmd = detect_mission_command(user_message)
        if mission_cmd is not None and mission_cmd["action"] != "plan":
            response = self._handle_mission_command(mission_cmd)
            self._record_interaction(user_message, response)
            self.conversation.record_user(user_message)
            self.conversation.record_assistant(response)
            self._last_response = response
            return response

        # Pending goal clarification follow-up (multi-turn intake).
        if self._pending_goal_mission_id and mission_cmd is None:
            lower_msg = user_message.lower().strip()
            if lower_msg in {"cancel", "never mind", "nevermind", "forget it", "stop"}:
                try:
                    self._get_mission_engine().cancel(self._pending_goal_mission_id)
                except Exception as exc:
                    _logger.debug("Failed to cancel pending mission draft %s: %s", self._pending_goal_mission_id, exc)
                self._pending_goal_mission_id = None
                response = "Okay, I cancelled that pending mission draft."
                self._record_interaction(user_message, response)
                self.conversation.record_user(user_message)
                self.conversation.record_assistant(response)
                self._last_response = response
                return response

        provider = self._resolve_provider()

        if not provider.is_available():
            return (
                "I cannot connect to my intelligence engine. "
                "Please check that the local model service is running."
            )

        # Hydrate conversation state from recent persistent history so that
        # intent classification and reference resolution can see prior turns.
        recent = self.get_recent_messages(limit=self.conversation.history_limit)
        self.conversation.load_from_messages(recent)

        # If we were waiting for clarification on a pending mission goal,
        # combine the original goal with the user's clarification answer.
        recent_contents = [m["content"] for m in recent]
        if self._pending_goal_mission_id:
            return self._handle_clarification_reply(
                user_message, recent_contents, provider
            )

        # Classify intent using recent conversation context.
        intent = self._intent_classifier.classify(
            user_message, conversation_context=recent_contents
        )

        # Resolve references against conversation context.
        reference = self._reference_resolver.resolve(user_message)

        # Explicit mission planning requests and natural-language goals.
        if (mission_cmd and mission_cmd["action"] == "plan") or intent.intent == TASK_MISSION_REQUEST:
            goal = (
                mission_cmd["target"]
                if mission_cmd and mission_cmd.get("target")
                else user_message
            )
            return self._handle_mission_goal(goal, user_message, recent_contents, provider)

        # Evaluate whether clarification is needed before proceeding.
        clarification = self._clarification_handler.evaluate(
            intent=intent,
            reference=reference,
            recent_context=recent_contents,
        )
        if clarification.needs_clarification:
            self._record_interaction(user_message, clarification.question)
            self.conversation.record_user(user_message)
            self.conversation.record_assistant(clarification.question)
            return clarification.question

        # Research requests (Phase 2.9): route through the research engine
        # instead of the normal chat flow. Research is read-only and
        # provider-independent; the AI provider is used only for synthesis.
        if intent.intent == RESEARCH_REQUEST:
            return self._handle_research_request(
                user_message, recent_contents, provider
            )

        # Build extra conversational context from resolved references and any
        # active missions already loaded in this Core session.
        extra_parts: List[str] = []
        if reference and reference.resolved:
            extra_parts.append(
                f"The user's reference was resolved to '{reference.resolved}' "
                f"(confidence {reference.confidence:.0%}). "
                "Use this to understand what the user is referring to."
            )
        mission_context = self._active_mission_context()
        if mission_context:
            extra_parts.append(mission_context)
        extra_context = "\n\n".join(extra_parts) if extra_parts else None

        # Detect known project context from stored memories when available.
        detected_project = self._detect_active_project(user_message)

        # Phase 3.8 Cognitive Control assessment & capability-aware routing.
        assessment = assess_task(
            user_message, intent, has_project_match=(detected_project is not None)
        )
        routing = self.provider_router.select_provider(assessment, primary=provider)
        active_provider = routing.provider or provider

        memory_limit = 7 if assessment.needs_memory else 0
        mem_budget = self.context.memory_char_budget

        # Assemble context: identity (system prompt), summaries, memories,
        # recent conversation history, and resolved reference context.
        messages = self.context.assemble(
            user_message,
            memory_limit=memory_limit,
            extra_context=extra_context,
            project=detected_project if assessment.needs_project_context else None,
            memory_char_budget=mem_budget,
        )

        recovery_attempts: List[dict] = []
        ai_response = None
        last_error: Optional[Exception] = None
        tried_strategies: List[str] = []
        attempt = 0

        while True:
            try:
                ai_response = active_provider.chat(messages)
                last_error = None
                break
            except ProviderUnavailableError as error:
                last_error = error
                plan = self.recovery.decide(
                    status="failed",
                    attempt=attempt,
                    is_sensitive_action=assessment.is_sensitive_action,
                    transient_error=True,
                    has_local_fallback=False,
                    strategy_already_tried=tried_strategies,
                )
                if plan.should_continue and plan.strategy == RECOVERY_RETRY_TRANSIENT:
                    tried_strategies.append(plan.strategy)
                    attempt = plan.attempt
                    recovery_attempts.append({
                        "strategy": plan.strategy,
                        "reason": plan.reason,
                        "attempt": plan.attempt,
                        "outcome": "retrying",
                    })
                    continue
                if plan.should_continue and plan.strategy == RECOVERY_SWITCH_PROVIDER:
                    fb_routing = self.provider_router.select_provider(
                        assessment, primary=None
                    )
                    if fb_routing.available and fb_routing.provider is not None and fb_routing.provider is not active_provider:
                        tried_strategies.append(plan.strategy)
                        attempt = plan.attempt
                        active_provider = fb_routing.provider
                        routing = fb_routing
                        recovery_attempts.append({
                            "strategy": plan.strategy,
                            "reason": plan.reason,
                            "attempt": plan.attempt,
                            "outcome": f"switched_to_{fb_routing.provider_name}",
                        })
                        continue
                break
            except ProviderError as error:
                last_error = error
                break
            except Exception as error:  # pragma: no cover - defensive
                return f"I encountered a problem processing that request: {error}"

        if last_error is not None or ai_response is None:
            evaluation = self.evaluator.evaluate(
                assessment, "", provider_failed=True, retry_count=attempt
            )
            self.last_decision = CognitiveDecision(
                assessment=assessment,
                routing=routing,
                evaluation=evaluation,
                memory_char_budget=mem_budget,
                detected_project=detected_project,
            )
            self.outcome_learner.record(
                OutcomeSignal(
                    strategy=assessment.strategy,
                    provider=routing.provider_name,
                    succeeded=False,
                    verified=False,
                    required_correction=bool(recovery_attempts),
                    note=type(last_error).__name__ if last_error else "provider_error",
                )
            )
            self._record_trace(
                path="direct_chat",
                intent=assessment.intent,
                strategy=assessment.strategy,
                provider=routing.provider_name,
                model=routing.model,
                project=detected_project,
                status=evaluation.status,
                verified=False,
                evidence_kind=evaluation.evidence_kind,
                recovery_attempts=recovery_attempts,
            )
            if isinstance(last_error, ProviderUnavailableError):
                return f"I cannot connect to my intelligence engine: {last_error}"
            return f"I encountered a problem with my intelligence engine: {last_error}"

        content = (ai_response.content or "").strip()
        if not content:
            return "I couldn't formulate a response. Please ask me again."

        if assessment.complexity == "complex":
            v_report = self.verifier.verify_reasoning(content)
        else:
            v_report = self.verifier.verify_conversation(content)

        evaluation = self.evaluator.evaluate(
            assessment,
            content,
            provider_failed=False,
            verified_by_tool=v_report.verified,
            evidence_supported=v_report.evidence_supported,
            evidence_kind=v_report.evidence_kind,
        )
        self.last_decision = CognitiveDecision(
            assessment=assessment,
            routing=routing,
            evaluation=evaluation,
            memory_char_budget=mem_budget,
            detected_project=detected_project,
        )
        self.outcome_learner.record(
            OutcomeSignal(
                strategy=assessment.strategy,
                provider=routing.provider_name,
                succeeded=evaluation.succeeded,
                verified=evaluation.verified,
                required_correction=bool(recovery_attempts),
            )
        )
        self._record_trace(
            path="direct_chat",
            intent=assessment.intent,
            strategy=assessment.strategy,
            provider=routing.provider_name,
            model=routing.model,
            project=detected_project,
            status=evaluation.status,
            verified=evaluation.verified,
            evidence_kind=evaluation.evidence_kind,
            recovery_attempts=recovery_attempts,
        )

        # Persist the interaction in AETHRON's own memory (not the provider's).
        self._record_interaction(user_message, content)

        # Keep in-memory conversation state in sync for subsequent turns.
        self.conversation.record_user(user_message)
        self.conversation.record_assistant(content)

        # Extract durable user-stated facts ONLY when the message contains
        # memory-worthy personal/project/preference cues (Phase 10.8: avoids a
        # redundant ~15s synchronous LLM call on pure factual/math questions).
        if _should_extract_memories(user_message, intent_result.intent if "intent_result" in locals() else None):
            try:
                if AIProviderCapability.MEMORY_EXTRACTION in provider.capabilities:
                    provider.extract_memories(user_message)
            except ProviderCapabilityError:
                # Provider cannot extract memories; conversation continues.
                pass
            except Exception as exc:
                # Memory extraction must never break the main conversation.
                _logger.debug("extract_memories() failed: %s", exc)

        self._last_response = content
        return content

    # -- mission orchestration (Phase 2.13) -------------------------------

    def _active_mission_context(self) -> Optional[str]:
        """Summarize active missions only when an engine is already loaded."""
        if self._mission_engine is None and self._mission_executor is None:
            return None
        try:
            active = self._get_mission_engine().get_active(limit=5)
        except Exception:
            return None
        if not active:
            return None
        lines = ["Active Core missions:"]
        for m in active:
            lines.append(
                f"- {m['title']} [status={m['status']}] (ID: {m['id']})"
            )
        return "\n".join(lines)

    def _select_mission_for_action(
        self,
        target: Optional[str],
        preferred_statuses: Optional[set] = None,
    ) -> tuple[Optional[str], Optional[str]]:
        """Resolve a mission ID from an explicit reference or status context.

        Returns ``(mission_id, error_or_disambiguation_message)``.
        """
        engine = self._get_mission_engine()
        if target:
            resolved = _resolve_mission_id(target, engine)
            if resolved:
                return resolved, None
            return None, f"I couldn't find a mission matching '{target}'."

        candidates = engine.list(limit=20)
        if preferred_statuses:
            filtered = [m for m in candidates if m["status"] in preferred_statuses]
            if len(filtered) == 1:
                return filtered[0]["id"], None
            if len(filtered) > 1:
                opts = "\n".join(
                    f"- {m['title']} | {m['status']} | ID: {m['id']}"
                    for m in filtered[:5]
                )
                return None, f"Multiple missions match. Please specify which ID:\n{opts}"
            return None, None

        if len(candidates) == 1:
            return candidates[0]["id"], None
        if len(candidates) > 1:
            return candidates[0]["id"], None
        return None, "You don't have any saved missions yet."

    def _handle_mission_goal(
        self,
        goal: str,
        user_message: str,
        recent_contents: List[str],
        provider: AIProvider,
    ) -> str:
        """Convert a natural-language goal into a validated mission or clarify."""
        engine = self._get_mission_engine()
        executor = self._get_mission_executor()
        executor.provider = provider

        result = plan_mission_result(
            goal,
            engine=engine,
            provider=provider,
            registry=executor.registry,
            safety=self.safety,
            context=recent_contents,
            source="conversation",
        )

        if result.needs_clarification:
            if result.draft_mission:
                self._pending_goal_mission_id = result.draft_mission["id"]
            lines = ["Before I finalize that mission plan, could you clarify:"]
            for question in result.clarifying_questions:
                lines.append(f"- {question}")
            response = "\n".join(lines)
        elif result.error or result.mission is None:
            response = (
                "I couldn't create a validated mission plan for that goal. "
                f"{result.error or 'Please try rephrasing with more detail.'}"
            )
        else:
            self._pending_goal_mission_id = None
            response = _format_mission(result.mission, warnings=result.warnings)
            response += (
                f"\n\nSay 'start mission {result.mission['id']}' when you want "
                "me to execute permitted steps."
            )

        self._record_interaction(user_message, response)
        self.conversation.record_user(user_message)
        self.conversation.record_assistant(response)
        self._last_response = response
        return response

    def _handle_clarification_reply(
        self,
        user_message: str,
        recent_contents: List[str],
        provider: AIProvider,
    ) -> str:
        """Resume planning a pending ``awaiting_clarification`` mission."""
        draft_id = self._pending_goal_mission_id
        engine = self._get_mission_engine()
        draft = engine.get(draft_id) if draft_id else None

        if not draft or draft["status"] != "awaiting_clarification":
            self._pending_goal_mission_id = None
            return self._handle_mission_goal(
                user_message, user_message, recent_contents, provider
            )

        orig_goal = draft.get("goal_text") or draft.get("description") or ""
        combined_goal = f"{orig_goal}\nClarification from user: {user_message}"
        engine.record_event(
            draft_id, "clarification_answered", actor="user",
            detail={"answer": user_message},
        )
        engine.cancel(draft_id)
        self._pending_goal_mission_id = None
        return self._handle_mission_goal(
            combined_goal, user_message, recent_contents, provider
        )

    def _handle_mission_command(self, cmd: dict) -> str:
        """Execute an explicit conversational mission lifecycle command."""
        action = cmd["action"]
        target = cmd.get("target")
        engine = self._get_mission_engine()
        executor = self._get_mission_executor()

        if action == "list":
            missions = engine.list(limit=10)
            if not missions:
                return "You don't have any saved missions yet."
            lines = ["Your recent missions:"]
            for m in missions:
                outcome = m.get("outcome") or ""
                out_str = f" ({outcome})" if outcome and outcome != m["status"] else ""
                lines.append(f"- {m['title']} | {m['status']}{out_str} | ID: {m['id']}")
            return "\n".join(lines)

        if action == "list_active":
            active = engine.get_active(limit=10)
            if not active:
                return "No missions are currently active."
            lines = ["Active missions:"]
            for m in active:
                lines.append(f"- {m['title']} | {m['status']} | ID: {m['id']}")
            return "\n".join(lines)

        if action == "list_attention":
            attention = engine.get_needing_attention(limit=10)
            if not attention:
                return "No missions currently need attention."
            lines = ["Missions needing attention:"]
            for m in attention:
                lines.append(f"- {m['title']} | {m['status']} | ID: {m['id']}")
            return "\n".join(lines)

        if action == "recover":
            recovered = engine.recover()
            if not recovered:
                return "No interrupted running missions needed recovery."
            return (
                f"Recovered {len(recovered)} interrupted mission(s) and paused "
                "them for review. Any previous step approvals were cleared."
            )

        if action == "why_blocked":
            attention = engine.get_needing_attention(limit=5)
            if not attention:
                return "None of your missions are currently blocked or waiting."
            return "\n\n".join(
                executor.format_progress_report(m["id"]) for m in attention[:3]
            )

        if action == "status":
            mission_id, err = self._select_mission_for_action(target)
            if err or not mission_id:
                return err or "I couldn't find that mission."
            return executor.format_progress_report(mission_id)

        if action == "report":
            mission_id, err = self._select_mission_for_action(target)
            if err or not mission_id:
                return err or "I couldn't find that mission."
            return executor.format_final_report(mission_id)

        if action == "approve_step":
            position = cmd.get("step_position")
            mission_id, err = self._select_mission_for_action(
                target, preferred_statuses={"waiting_for_approval", "planned", "paused"}
            )
            if err:
                return err
            if not mission_id:
                return "No mission is currently waiting for approval."
            approval = executor.approve_step_by_position(mission_id, int(position))
            if "error" in approval:
                return approval["error"]
            return (
                f"{approval['message']} "
                f"Say 'resume mission {mission_id}' to continue."
            )

        if action == "start":
            mission_id, err = self._select_mission_for_action(
                target, preferred_statuses={"queued", "planned", "waiting_for_approval", "paused"}
            )
            if err:
                return err
            if not mission_id:
                return "No mission is ready to start."
            result = executor.execute_mission(mission_id)
            m_after = engine.get(mission_id)
            v_report = self.verifier.verify_mission(m_after or {})
            self.outcome_learner.record(
                OutcomeSignal(
                    strategy="mission",
                    provider=getattr(self.provider, "name", "default") if self.provider else "default",
                    succeeded=(result.get("status") == "completed"),
                    verified=v_report.verified,
                    note=v_report.status,
                )
            )
            self._record_trace(
                path="mission_execute",
                intent="task_mission_request",
                strategy="mission",
                provider=getattr(self.provider, "name", "default") if self.provider else "default",
                model=getattr(self.provider, "model", "") if self.provider else "",
                status=v_report.status,
                verified=v_report.verified,
                evidence_kind=v_report.evidence_kind,
            )
            report = executor.format_progress_report(mission_id)
            msg = result.get("message") or ""
            return f"{msg}\n\n{report}" if msg else report

        if action == "resume":
            mission_id, err = self._select_mission_for_action(
                target,
                preferred_statuses={"paused", "waiting_for_approval", "blocked", "running"},
            )
            if err:
                return err
            if not mission_id:
                return "No paused mission was found to resume."
            mission = engine.get(mission_id)
            if mission and mission["status"] == "paused":
                try:
                    engine.start(mission_id)
                except ValueError as exc:
                    return (
                        f"Cannot resume yet: {exc}\n\n"
                        f"{executor.format_progress_report(mission_id)}"
                    )
            result = executor.execute_mission(mission_id)
            report = executor.format_progress_report(mission_id)
            msg = result.get("message") or ""
            return f"{msg}\n\n{report}" if msg else report

        if action == "pause":
            mission_id, err = self._select_mission_for_action(
                target, preferred_statuses={"running", "waiting_for_approval", "planned", "queued"}
            )
            if err:
                return err
            if not mission_id:
                return "No active mission was found to pause."
            engine.pause(mission_id)
            return f"Mission paused (ID: {mission_id})."

        if action == "cancel":
            mission_id, err = self._select_mission_for_action(
                target,
                preferred_statuses={
                    "queued", "planned", "awaiting_clarification",
                    "waiting_for_approval", "running", "paused", "blocked",
                },
            )
            if err:
                return err
            if not mission_id:
                return "No active mission was found to cancel."
            engine.cancel(mission_id)
            if self._pending_goal_mission_id == mission_id:
                self._pending_goal_mission_id = None
            return f"Mission cancelled (ID: {mission_id})."

        return "I didn't recognize that mission command."

    # -- research handling (Phase 2.9) ------------------------------------

    def _handle_research_request(
        self,
        user_message: str,
        recent_contents: List[str],
        provider: AIProvider,
    ) -> str:
        """Handle a research request through the research engine.

        Research is read-only. The AI provider is used only for synthesis
        and interpretation — never for search. Retrieved web content is
        treated as untrusted source material.
        """
        # Wire the active provider into the research engine for synthesis.
        self._research_engine.ai_provider = provider

        # Detect source references in follow-up questions (e.g. "the second source").
        source_ref_idx = self._resolve_source_reference(user_message)
        source_context = self._source_reference_context()

        # Build conversation context that includes source references when relevant.
        research_context = list(recent_contents)
        if source_context:
            research_context.append(source_context)
        if source_ref_idx is not None:
            info = self._last_research_sources[source_ref_idx]
            research_context.append(
                f"User is asking about source [{source_ref_idx + 1}]: "
                f"{info['title']} ({info['url']})"
            )

        try:
            result = self._research_engine.research(
                user_message, conversation_context=research_context
            )
        except Exception as error:  # pragma: no cover - defensive
            return (
                "I encountered a problem while researching that topic. "
                f"Error: {error}"
            )

        # Store research source metadata for follow-up conversation support.
        self._last_research_sources = self._research_engine.get_all_source_info()

        # Phase 4.0: Verify research output against actual sources/citations.
        v_report = self.verifier.verify_research(
            result.summary,
            sources=self._last_research_sources,
            conflicting_evidence=result.conflicting_evidence,
            limitations=result.limitations,
            research_status=result.status,
        )
        p_name = getattr(provider, "name", "unknown")
        p_model = getattr(provider, "model", "")
        self.outcome_learner.record(
            OutcomeSignal(
                strategy="research",
                provider=p_name,
                succeeded=(result.status == "completed" and v_report.evidence_supported),
                verified=v_report.verified,
                note=v_report.status,
            )
        )
        self._record_trace(
            path="research",
            intent="research_request",
            strategy="research",
            provider=p_name,
            model=p_model,
            status=v_report.status,
            verified=v_report.verified,
            evidence_kind=v_report.evidence_kind,
            citations=v_report.citations_preserved,
            untrusted_flagged=v_report.untrusted_content_flagged,
        )

        # Persist the interaction.
        try:
            memory_store.save_message("user", user_message.strip())
            memory_store.save_message(
                "assistant", result.summary[:2000]
            )
        except Exception as exc:
            _logger.debug("Failed to persist research summary message: %s", exc)

        # Update conversation state.
        self.conversation.record_user(user_message)
        self.conversation.record_assistant(result.summary)

        # Format the response with sources and limitations.
        response_parts: List[str] = [result.summary]

        if result.findings:
            response_parts.append("\nKey findings:")
            for finding in result.findings[:5]:
                response_parts.append(f"- {finding}")

        if result.citations_section():
            response_parts.append(result.citations_section())

        if result.conflicting_evidence:
            response_parts.append(
                "\nConflicting evidence:\n- "
                + "\n- ".join(result.conflicting_evidence[:3])
            )

        if result.missing_information:
            response_parts.append(
                "\nMissing information:\n- "
                + "\n- ".join(result.missing_information[:3])
            )

        if result.limitations:
            response_parts.append(
                "\nLimitations:\n- " + "\n- ".join(result.limitations[:3])
            )

        if result.status != "completed":
            response_parts.append(
                f"\nResearch status: {result.status}."
            )

        self._last_response = "\n".join(response_parts)
        return self._last_response

    # -- research follow-up support ---------------------------------------

    def _source_reference_context(self) -> Optional[str]:
        """Build a source reference context string for follow-up questions.

        Returns a short description of the last research sources, or None
        if no research has been performed yet. This helps the model
        understand references like "the second source" or "source 3".
        """
        if not self._last_research_sources:
            return None
        lines = ["Previous research sources:"]
        for info in self._last_research_sources:
            status = "retrieved" if info["successful"] else f"failed ({info['status_code']})"
            lines.append(
                f"[{info['index'] + 1}] {info['title']} — {info['url']} [{status}]"
            )
        return "\n".join(lines)

    def _resolve_source_reference(self, user_input: str) -> Optional[int]:
        """Resolve a source reference like 'the second source' to an index.

        Returns the 0-based source index, or None if no source reference
        is detected or it cannot be resolved.
        """
        if not self._last_research_sources:
            return None

        lower = user_input.lower()

        # Ordinal references: "the second source", "source 3", etc.
        ordinal_map = {
            "first": 0, "second": 1, "third": 2, "fourth": 3, "fifth": 4,
            "sixth": 5, "seventh": 6, "eighth": 7, "ninth": 8, "tenth": 9,
        }
        for word, idx in ordinal_map.items():
            if idx < len(self._last_research_sources) and re.search(
                rf"\bthe\s+{word}\s+(?:source|one)\b", lower
            ):
                return idx

        # Explicit number: "source 3", "source #2"
        match = re.search(r"\bsource\s+(?:#)?(\d+)\b", lower)
        if match:
            idx = int(match.group(1)) - 1
            if 0 <= idx < len(self._last_research_sources):
                return idx

        return None

    # -- safety / tool gating -------------------------------------------

    def check_tool_execution(
        self,
        action: str,
        user_approved: bool = False,
        context: Optional[dict] = None,
    ) -> dict:
        """Ask the safety policy whether ``action`` may be executed."""
        return self.safety.validate_tool_execution(action, user_approved, context)

    # -- cognitive diagnostics (Phase 4.0) --------------------------------

    def _record_trace(
        self,
        *,
        path: str,
        intent: str,
        strategy: str,
        provider: str,
        model: str,
        status: str,
        verified: bool,
        evidence_kind: str,
        project: Optional[str] = None,
        recovery_attempts: Optional[List[dict]] = None,
        citations: int = 0,
        untrusted_flagged: bool = False,
    ) -> None:
        self._cognitive_trace.append({
            "path": path,
            "intent": intent,
            "strategy": strategy,
            "provider": provider,
            "model": model,
            "project": project,
            "status": status,
            "verified": verified,
            "evidence_kind": evidence_kind,
            "recovery_attempts": list(recovery_attempts or []),
            "citations": citations,
            "untrusted_flagged": untrusted_flagged,
        })

    def get_cognitive_trace(self, limit: int = 10) -> List[dict]:
        """Return bounded recent cognitive execution snapshots (no raw prompts or secrets)."""
        limit = max(1, min(int(limit), 50))
        return list(self._cognitive_trace)[-limit:]

    # -- persistence helpers ---------------------------------------------

    def _record_interaction(self, user_message: str, assistant_response: str) -> None:
        try:
            memory_store.save_message("user", user_message.strip())
            memory_store.save_message(
                "assistant", assistant_response.strip()
            )
        except Exception:
            # Persistence failure must not block a response.
            pass

    def get_recent_messages(self, limit: int = 12) -> List[dict]:
        try:
            return list(memory_store.get_recent_messages(limit=limit) or [])
        except Exception:
            return []

    def _detect_active_project(self, user_message: str) -> Optional[str]:
        """Detect if ``user_message`` references a project present in memory."""
        try:
            from core.memory.knowledge import detect_project_from_text

            memories = memory_store.get_memories(limit=200, include_inactive=False)
            projects = sorted({
                m["project"] for m in memories
                if isinstance(m, dict) and m.get("project")
            })
            return detect_project_from_text(user_message, projects)
        except Exception:
            return None

    def get_relevant_memories(
        self, query: str, limit: int = 7, project: Optional[str] = None
    ) -> List[dict]:
        try:
            if project is not None:
                return list(
                    memory_store.get_relevant_memories(
                        query, limit=limit, project=project
                    ) or []
                )
            return list(memory_store.get_relevant_memories(query, limit=limit) or [])
        except Exception:
            return []

    def list_memories(
        self, limit: int = 30, project: Optional[str] = None, category: Optional[str] = None
    ) -> List[dict]:
        try:
            return list(
                memory_store.get_memories(
                    limit=limit, project=project, category=category
                ) or []
            )
        except Exception:
            return []

    def list_conflicting_memories(self, limit: int = 20) -> List[dict]:
        try:
            return list(memory_store.get_conflicting_memories(limit=limit) or [])
        except Exception:
            return []

    def update_memory_record(self, memory_id: int, **kwargs) -> bool:
        try:
            return bool(memory_store.update_memory(memory_id, **kwargs))
        except Exception:
            return False

    def forget_memory_record(self, memory_id: int) -> bool:
        try:
            return bool(memory_store.forget_memory(memory_id))
        except Exception:
            return False

    def collaborate_with_jr(
        self,
        objective: str,
        executor_fn,
        *,
        profile_ids: Optional[List[str]] = None,
        max_specialists: int = 3,
        available_capabilities: Optional[set] = None,
        cancel_event=None,
    ):
        """Run bounded Parent–Jr. collaboration through the unified orchestrator (Phase 9.0)."""
        from core.intelligence.jr_collaboration import ParentJrCollaborator

        if getattr(self, "_jr_collaborator", None) is None:
            self._jr_collaborator = ParentJrCollaborator(max_specialists=max_specialists)
        res = self._jr_collaborator.collaborate(
            objective,
            executor_fn,
            profile_ids=profile_ids,
            available_capabilities=available_capabilities,
            cancel_event=cancel_event,
        )
        self._cognitive_trace.append({
            "kind": "jr_collaboration",
            "collab_id": res.collab_id,
            "profiles": list(res.selected_profiles),
            "final_status": res.final_status,
            "verified": res.verified,
            "disagreements": len(res.disagreements),
            "lessons": len(res.candidate_lessons),
            "proposals": len(res.proposals),
        })
        return res

    def perceive_unified(
        self,
        image_path,
        question: str = "Describe what you see.",
        *,
        frame_bytes: Optional[bytes] = None,
        frame_age_s: float = 0.0,
        camera_available: bool = True,
        camera_active: bool = True,
        model: Optional[str] = None,
        ocr_fn=None,
        vision_fn=None,
        on_stage=None,
    ):
        """Run unified Moondream + OCR perception through the orchestrator (Phase 9.0)."""
        from core.vision.router import run_unified_perception

        res = run_unified_perception(
            image_path,
            question,
            frame_bytes=frame_bytes,
            frame_age_s=frame_age_s,
            camera_available=camera_available,
            camera_active=camera_active,
            model=model,
            ocr_fn=ocr_fn,
            vision_fn=vision_fn,
            on_stage=on_stage,
        )
        self._cognitive_trace.append({
            "kind": "unified_perception",
            "status": res.status,
            "verified": False,
            "task_type": res.source_metadata.get("task_type"),
            "frame_hash": res.source_metadata.get("frame_hash"),
        })
        return res

    def run_long_horizon_goal(
        self,
        goal_id: str,
        objective: str,
        steps,
        *,
        plan_version: int = 1,
        checkpoint=None,
        checkpoint_path=None,
        replan_fn=None,
        goal_verifier_fn=None,
        approved_steps=None,
        cancel_event=None,
        limits=None,
    ):
        """Execute a dependent long-horizon goal with checkpoints & goal verification (Phase 9.1)."""
        from core.intelligence.long_horizon import LongHorizonGoalRunner

        res = LongHorizonGoalRunner(limits=limits).run(
            goal_id,
            objective,
            steps,
            plan_version=plan_version,
            checkpoint=checkpoint,
            checkpoint_path=checkpoint_path,
            replan_fn=replan_fn,
            goal_verifier_fn=goal_verifier_fn,
            approved_steps=approved_steps,
            cancel_event=cancel_event,
        )
        self._cognitive_trace.append({
            "kind": "long_horizon_goal",
            "goal_id": res.goal_id,
            "plan_version": res.plan_version,
            "final_status": res.final_status,
            "goal_verified": res.goal_verified,
            "revisions_made": res.revisions_made,
            "recoveries_used": res.recoveries_used,
        })
        return res

    def execute_windows_action(
        self,
        action_kind: str,
        target: str,
        *,
        approved: bool = False,
        browser: Optional[str] = None,
        launcher=None,
        process_checker=None,
        opener=None,
    ):
        """Execute a typed Windows app launch or browser open action (Phase 9.3–10.3)."""
        from core.automation.windows_apps import launch_windows_app, open_url_in_default_browser

        if action_kind == "open_browser":
            res = open_url_in_default_browser(
                target,
                approved=approved,
                browser=browser,
                opener=opener,
                launcher=launcher,
            )
        else:
            res = launch_windows_app(
                target,
                approved=approved,
                launcher=launcher,
                process_checker=process_checker,
            )
        self._cognitive_trace.append({
            "kind": "windows_execution",
            "action_kind": action_kind,
            "target": target,
            "browser": browser or "",
            "status": res.status,
            "verified": res.verified,
        })
        return res

    def _try_direct_user_action(self, command: str) -> Optional[str]:
        """Execute clear user-directed open/search commands with honest status reporting.

        Never fabricates success or claims playback/page contents were verified
        unless independently confirmed. Always preserves WhatsApp exclusion.
        """
        from core.automation.user_directed import (
            execute_user_directed_action,
            is_whatsapp_target,
            plan_user_directed_action,
        )
        from core.automation.windows_apps import launch_windows_app, open_url_in_default_browser

        if is_whatsapp_target(command):
            self._pending_whatsapp_command = command
            self._record_trace(
                path="direct_action", intent="automation", strategy="whatsapp_approval_gate",
                provider="none", model="", status="awaiting_approval", verified=False,
                evidence_kind="whatsapp_approval_gate",
            )
            return (
                "[awaiting_approval] This action requires your approval "
                "because it involves WhatsApp. Do you approve?"
            )

        low = command.strip().lower().rstrip(".!?")

        # Follow-up "open it" for the most recently created local file/document.
        if re.fullmatch(r"(?:open|launch|start)\s+(?:it|that|the\s+file|the\s+document)", low):
            last_path = getattr(self, "_last_created_path", "")
            if last_path:
                from pathlib import Path as _P
                import os as _os
                lp = _P(last_path)
                if lp.is_file():
                    print(f"[ActionRoute] kind=open_last_file target={str(lp)!r} executor=os.startfile", flush=True)
                    try:
                        _os.startfile(str(lp))  # type: ignore[attr-defined]
                        return (
                            f"[completed_unverified] Requested Windows to open '{lp.name}', "
                            "but I cannot confirm the window opened."
                        )
                    except Exception as exc:
                        return f"[failed] Could not open '{lp.name}': {exc}"
                return f"[failed] Previously created file '{lp.name}' no longer exists."
            return "[clarification_required] What would you like me to open?"

        # Direct blank Word (.docx) document creation on Desktop (reuses safe_task_tools OOXML creator & verifier).
        if re.search(r"\b(?:create|make)\s+(?:a\s+)?(?:new\s+)?(?:blank\s+)?(?:word|docx)\s+(?:file|document|doc)\b", low):
            import os as _os
            from core.automation.windows_apps import (
                _resolve_user_folder,
                _try_focus_window_for_process,
                is_process_running,
                resolve_windows_application,
            )
            from core.testing.safe_task_tools import (
                create_valid_blank_docx,
                read_docx_text,
                verify_docx_container,
                write_docx_text,
            )

            desk = _resolve_user_folder("desktop")
            if desk is None:
                return "[failed] Could not locate your Windows Desktop folder."
            m_text = re.search(
                r"\b(?:and\s+)?(?:type|write|insert|add|put)\s+[\"']?(.+?)[\"']?"
                r"(?:\s+(?:in|into)\s+(?:that|the|this|my)?\s*(?:word\s+)?(?:document|file|doc))?\s*[.!?]*$",
                command.strip(),
                re.IGNORECASE,
            )
            text_to_write = m_text.group(1).strip().strip("\"'") if m_text else ""
            # Avoid capturing trailing filename clauses as document body text.
            if text_to_write and re.match(r"^(?:blank\s+)?(?:word|docx)\s+(?:file|document)\b", text_to_write, re.IGNORECASE):
                text_to_write = ""

            m_name = re.search(
                r"\b(?:rename(?:\s+it)?\s+(?:as|to)|named?(?:\s+it)?(?:\s+(?:as|to))?|called?)\s+([a-z0-9 _\-]+?)(?:\s+and\s+(?:open|type|write)\b|\s+then\s+(?:open|type|write)\b|[.,;!?]*$)",
                command.strip(),
                re.IGNORECASE,
            )
            raw_name = (m_name.group(1).strip().strip("\"'") if m_name else "New Document")
            safe_name = re.sub(r'[<>:"/\\|?*]+', "_", raw_name).strip(" .") or "New Document"
            if not safe_name.lower().endswith(".docx"):
                safe_name = f"{safe_name}.docx"
            doc_path = desk / safe_name
            stem = doc_path.stem
            counter = 2
            while doc_path.exists() and counter < 100:
                doc_path = desk / f"{stem} ({counter}).docx"
                counter += 1
            print(
                f"[ActionRoute] kind=create_docx target={str(doc_path)!r} has_text={bool(text_to_write)} "
                f"executor={'write_docx_text' if text_to_write else 'create_valid_blank_docx'}",
                flush=True,
            )
            try:
                if text_to_write:
                    write_docx_text(doc_path, text_to_write)
                else:
                    create_valid_blank_docx(doc_path)
            except Exception as exc:
                print(f"[ActionRoute] result=failed error={exc!r}", flush=True)
                return f"[failed] Could not create Word document '{doc_path.name}': {exc}"
            if not doc_path.is_file() or not verify_docx_container(doc_path):
                print("[ActionRoute] result=failed error='DOCX verification failed'", flush=True)
                return f"[failed] Created '{doc_path.name}', but it failed OOXML DOCX verification."
            if text_to_write:
                saved_text = read_docx_text(doc_path)
                if text_to_write not in saved_text:
                    print("[ActionRoute] result=failed error='Saved text verification failed'", flush=True)
                    return f"[failed] Created '{doc_path.name}', but the requested text could not be verified in the saved file."
            self._last_created_path = str(doc_path)
            print(f"[ActionRoute] result=file_created verified=True path={str(doc_path)!r}", flush=True)

            # Default to visibly opening the created Word document in Microsoft Word
            # unless the user explicitly asks not to open it.
            skip_open = bool(re.search(r"\b(?:without\s+opening|do\s+not\s+open|don'?t\s+open)\b", low))
            wants_open = not skip_open
            text_note = f" with verified text '{text_to_write}'" if text_to_write else ""
            if wants_open:
                import time as _t
                w_res = resolve_windows_application("microsoft word")
                if w_res.found and w_res.executable:
                    try:
                        import subprocess as _sp
                        _sp.Popen([w_res.executable, str(doc_path)], shell=False, close_fds=True)
                        running = False
                        win_ok = False
                        win_title = ""
                        deadline = _t.monotonic() + 3.0
                        while _t.monotonic() < deadline:
                            running, _ = is_process_running(w_res.process_names)
                            if running:
                                win_ok, win_title = _try_focus_window_for_process(w_res.process_names, doc_path.stem)
                                if win_ok:
                                    break
                            _t.sleep(0.4)
                        if win_ok:
                            return (
                                f"[completed_verified] Created and verified '{doc_path.name}' on your Desktop{text_note}, "
                                f"and opened it in Microsoft Word ({win_title})."
                            )
                        if running:
                            return (
                                f"[process_started] Created and verified '{doc_path.name}' on your Desktop{text_note}. "
                                "Microsoft Word is running, though the window visibility was not verified."
                            )
                    except Exception as exc:
                        return (
                            f"[failed] Created and verified '{doc_path.name}' on your Desktop{text_note}, "
                            f"but failed to open it in Microsoft Word: {exc}"
                        )
                try:
                    _os.startfile(str(doc_path))  # type: ignore[attr-defined]
                    return (
                        f"[process_started] Created and verified '{doc_path.name}' on your Desktop{text_note}, "
                        "and requested Windows to open it."
                    )
                except Exception as exc:
                    return (
                        f"[failed] Created and verified '{doc_path.name}' on your Desktop{text_note}, "
                        f"but failed to open it: {exc}"
                    )
            return f"[completed_verified] Created and verified Word document '{doc_path.name}' on your Desktop{text_note}."

        # Multi-app launch ("Open Chrome, Excel, and Notepad.") runs BEFORE single-app planners
        # so substrings like "notepad" or "calculator" never hijack the whole list.
        m_multi = re.match(r"^(?:open|launch)\s+(.+)$", low)
        if m_multi and "youtube" not in low and "gmail" not in low and "email" not in low:
            raw_list = m_multi.group(1).strip()
            parts = [
                p.strip(" .!?")
                for p in re.split(r"\s*,\s*(?:and\s+)?|\s+and\s+", raw_list)
                if p.strip(" .!?")
            ]
            if len(parts) > 1 and not any(k in low for k in ("play ", "search ", "write ", "type ", "calculate ")):
                cancel_ev = getattr(self, "_cancel_event", None)
                if cancel_ev is not None:
                    cancel_ev.clear()
                results: List[str] = []
                any_failed = False
                for app_name in parts:
                    if cancel_ev is not None and cancel_ev.is_set():
                        results.append(f"[cancelled] '{app_name}' skipped due to cancellation.")
                        any_failed = True
                        break
                    if is_whatsapp_target(app_name):
                        self._pending_whatsapp_command = f"open {app_name}"
                        results.append(
                            "[awaiting_approval] This action requires your approval because it involves WhatsApp. Do you approve?"
                        )
                        any_failed = True
                        continue
                    wres = launch_windows_app(app_name, approved=True)
                    if wres.status in ("failed", "app_not_found", "blocked_shell", "invalid_parameters"):
                        results.append(f"[failed] {app_name}: {wres.error or wres.output}")
                        any_failed = True
                    else:
                        results.append(f"[completed_unverified] {app_name}")
                header = "Partial completion:" if any_failed else "Multi-app launch requested:"
                return f"{header} " + "; ".join(results)

        # Direct YouTube homepage open ("open youtube", "go to youtube", "open chrome and open youtube")
        m_browser_yt = re.fullmatch(
            r"(?:open|launch|start)\s+(?:my\s+|the\s+)?(chrome|google\s+chrome|firefox|edge|microsoft\s+edge|brave)\s+and\s+(?:open|launch|start|go\s+to)\s+(?:the\s+)?youtube(?:\s+homepage)?",
            low,
        )
        if m_browser_yt or low in ("open youtube", "go to youtube", "open youtube homepage", "launch youtube"):
            from core.automation.windows_apps import normalize_app_name
            explicit_b = normalize_app_name(m_browser_yt.group(1)) if m_browser_yt else None
            _logger.info(
                "[ActionRoute] kind=browser_launch target=youtube browser=%s executor=open_url_in_default_browser",
                explicit_b or "default",
            )
            print(
                f"[ActionRoute] kind=browser_launch target=youtube browser={explicit_b or 'default'} executor=open_url_in_default_browser",
                flush=True,
            )
            wres = open_url_in_default_browser("https://www.youtube.com", approved=True, browser=explicit_b)
            if wres.status in ("failed", "app_not_found", "blocked_shell", "invalid_parameters"):
                print(f"[ActionRoute] result=failed reason={wres.error or wres.output}", flush=True)
                self._record_trace(
                    path="direct_action", intent="automation", strategy="browser_launch",
                    provider="none", model="", status="failed", verified=False,
                    evidence_kind="browser_adapter",
                )
                return f"[failed] Could not open YouTube: {wres.error or wres.output}"
            print(f"[ActionRoute] result={wres.status} verified={getattr(wres, 'verified', False)}", flush=True)
            self._record_trace(
                path="direct_action", intent="automation", strategy="browser_launch",
                provider="none", model="", status="completed_unverified", verified=False,
                evidence_kind="browser_launch_only",
            )
            in_note = f" in {explicit_b}" if explicit_b else ""
            return (
                f"[completed_unverified] Requested the browser to open YouTube{in_note} (https://www.youtube.com). "
                "Page load and content are not independently verified."
            )

        plan = plan_user_directed_action(command)
        if plan.blocked:
            self._record_trace(
                path="direct_action", intent="automation", strategy="policy_block",
                provider="none", model="", status="blocked_policy", verified=False,
                evidence_kind="safety_policy",
            )
            return f"[blocked_policy] {plan.reason}"
        if plan.status == "unsupported":
            # Support "open X", "launch X", "start X", and "go to X" for websites/URLs/domains,
            # Desktop/user folders and document files, and single or multi-app launches.
            from core.automation.windows_apps import (
                _WEBSITE_ALIASES,
                normalize_app_name,
                open_local_file_or_folder,
            )

            m_app = re.match(r"^(?:open|launch|start|go\s+to)\s+(.+)$", low)
            if m_app:
                raw_target = m_app.group(1).strip()
                # Check optional explicit browser suffix: "open wikipedia.org in chrome"
                explicit_browser = None
                m_in_b = re.search(
                    r"\s+in\s+(?:my\s+|the\s+)?(firefox|chrome|google\s+chrome|edge|microsoft\s+edge|brave)$",
                    raw_target,
                    re.IGNORECASE,
                )
                if m_in_b:
                    explicit_browser = normalize_app_name(m_in_b.group(1))
                    raw_target = raw_target[:m_in_b.start()].strip()

                # Direct URL, bare domain, or known website alias -> browser opener!
                target_url = None
                target_label = raw_target
                if re.match(r"^https?://[^\s]+$", raw_target, re.IGNORECASE):
                    target_url = raw_target
                elif raw_target in _WEBSITE_ALIASES:
                    target_url = _WEBSITE_ALIASES[raw_target]
                    target_label = raw_target.title()
                elif re.fullmatch(r"(?:www\.)?[a-z0-9-]+(?:\.[a-z0-9-]+)+(?:/[^\s]*)?", raw_target, re.IGNORECASE):
                    target_url = f"https://{raw_target}"
                    target_label = raw_target

                if target_url is not None:
                    wres = open_url_in_default_browser(
                        target_url,
                        approved=True,
                        browser=explicit_browser,
                    )
                    if wres.status in ("failed", "app_not_found", "blocked_shell", "invalid_parameters"):
                        return f"[failed] Could not open {target_label}: {wres.error or wres.output}"
                    tag = "completed_verified" if wres.verified else "completed_unverified"
                    in_note = f" in {explicit_browser}" if explicit_browser else ""
                    return (
                        f"[{tag}] Opening {target_label}{in_note} ({target_url}). "
                        "Page load and content are not independently verified."
                    )

                # Local Windows folder / document file resolution (Desktop, Documents, Downloads, etc.).
                if explicit_browser is None:
                    fres = open_local_file_or_folder(raw_target)
                    if fres is not None:
                        if fres.status == "clarification_required":
                            return f"[clarification_required] {fres.output}"
                        if fres.status in ("not_found", "failed", "blocked_whatsapp_policy"):
                            return f"[{fres.status}] {fres.error or fres.output}"
                        tag = "completed_verified" if fres.verified else "completed_unverified"
                        return f"[{tag}] {fres.output}"

                parts = [
                    re.sub(r"^(?:open|launch|start)\s+", "", p.strip(" .!?"), flags=re.IGNORECASE).strip()
                    for p in re.split(r"\s*,\s*(?:and\s+)?|\s+and\s+", raw_target)
                    if p.strip(" .!?")
                ]
                parts = [p for p in parts if p]
                # Guard against splitting a single phrase with trailing descriptors
                if not parts:
                    parts = [raw_target]
                if len(parts) == 1:
                    app_name = parts[0]
                    wres = launch_windows_app(app_name, approved=True)
                    if wres.status in ("failed", "app_not_found", "blocked_shell", "invalid_parameters"):
                        return f"[failed] Could not open '{app_name}': {wres.error or wres.output}"
                    tag = "completed_verified" if wres.verified else "completed_unverified"
                    return (
                        f"[{tag}] Opened '{app_name}'."
                        if wres.verified
                        else f"[{tag}] Launch requested for '{app_name}'. Window focus and interaction are not independently verified."
                    )
                # Multi-app execution with per-step honest status + cancellation check.
                cancel_ev = getattr(self, "_cancel_event", None)
                if cancel_ev is not None:
                    cancel_ev.clear()
                results: List[str] = []
                any_failed = False
                for app_name in parts:
                    if cancel_ev is not None and cancel_ev.is_set():
                        results.append(f"[cancelled] '{app_name}' skipped due to cancellation.")
                        any_failed = True
                        break
                    if is_whatsapp_target(app_name):
                        self._pending_whatsapp_command = f"open {app_name}"
                        results.append(
                            "[awaiting_approval] This action requires your approval because it involves WhatsApp. Do you approve?"
                        )
                        any_failed = True
                        continue
                    wres = launch_windows_app(app_name, approved=True)
                    if wres.status in ("failed", "app_not_found", "blocked_shell", "invalid_parameters"):
                        results.append(f"[failed] {app_name}: {wres.error or wres.output}")
                        any_failed = True
                    else:
                        results.append(f"[completed_unverified] {app_name}")
                header = "Partial completion:" if any_failed else "Multi-app launch requested:"
                return f"{header} " + "; ".join(results)
            return None
        if plan.requires_approval:
            return f"[awaiting_approval] Explicit approval required: {plan.reason}"

        print(
            f"[ActionRoute] kind={plan.action_kind} target={plan.target!r} browser={plan.browser or 'default'} executor=execute_user_directed_action",
            flush=True,
        )
        res = execute_user_directed_action(plan, approved=True)
        print(f"[ActionRoute] result={res.status} verified={res.verified} error={res.error!r}", flush=True)
        status = res.status or "completed_unverified"
        if res.error:
            return f"[{status}] {res.error}"
        note = f" {res.verification_note}" if res.verification_note else ""
        return f"[{status}] {res.output}{note}".strip()

    def run_user_directed_automation(
        self,
        command: str,
        *,
        approved: bool = False,
        send_approved: bool = False,
        cancelled: bool = False,
        browser_opener=None,
        launcher=None,
        process_checker=None,
    ):
        """Plan and safely execute a user-directed desktop/browser action (Phase 10.13)."""
        from core.automation.user_directed import (
            execute_user_directed_action,
            plan_user_directed_action,
        )

        plan = plan_user_directed_action(command)
        res = execute_user_directed_action(
            plan,
            approved=approved,
            send_approved=send_approved,
            cancelled=cancelled,
            browser_opener=browser_opener,
            launcher=launcher,
            process_checker=process_checker,
        )
        self._cognitive_trace.append({
            "kind": "user_directed_automation",
            "action_kind": res.action_kind,
            "status": res.status,
            "verified": res.verified,
        })
        return res

    def __repr__(self) -> str:
        provider_name = self.provider.name if self.provider else "default"
        return f"AethronOrchestrator(provider={provider_name!r})"


# Module-level default orchestrator used by the backward-compatible
# ``ask_aethron()`` shim and by interfaces that do not inject a provider.
_DEFAULT_ORCHESTRATOR: Optional[AethronOrchestrator] = None


def get_default_orchestrator() -> AethronOrchestrator:
    """Return the module-level default orchestrator (Ollama by default)."""
    global _DEFAULT_ORCHESTRATOR
    if _DEFAULT_ORCHESTRATOR is None:
        _DEFAULT_ORCHESTRATOR = AethronOrchestrator()
    return _DEFAULT_ORCHESTRATOR
