"""Focused deterministic tests for AETHRON Phase 2.14 Skill & Tool Ecosystem.

Uses temporary SQLite databases and mock/stub skills only. No live network,
voice hardware, real destructive actions, or live AETHRON databases are touched.
"""

from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from core.intelligence.providers.base import AIProvider, AIProviderCapability, AIResponse
from core.intelligence.safety import SafetyPolicy
from core.intelligence.skills.base import (
    ERROR_EXECUTION,
    ERROR_INVALID_INPUT,
    ERROR_TIMEOUT,
    ERROR_UNAVAILABLE,
    ERROR_VERIFICATION,
    SKILL_STATUS_FAILED,
    SKILL_STATUS_INVALID_INPUT,
    SKILL_STATUS_OK,
    SKILL_STATUS_TIMEOUT,
    SKILL_STATUS_UNAVAILABLE,
    SKILL_STATUS_UNVERIFIED,
    Skill,
    SkillResult,
    validate_against_schema,
)
from core.intelligence.skills.builtin import BUILTIN_SKILLS, register_builtin_skills
from core.intelligence.skills.registry import SkillRegistry
from core.missions.mission_engine import MissionEngine
from core.missions.mission_executor import MissionExecutor
from core.missions.mission_planner import _build_skills_summary, plan_mission_result


class _EchoSkill(Skill):
    name = "echo_tool"
    description = "Echoes a message with optional repeat count."
    permission_category = "read_only"
    input_schema = {
        "type": "object",
        "properties": {
            "message": {"type": "string"},
            "count": {"type": "integer", "minimum": 1, "maximum": 5, "default": 1},
            "mode": {"type": "string", "enum": ["plain", "upper"], "default": "plain"},
        },
        "required": ["message"],
        "additionalProperties": False,
    }

    def validate_input(self, params):
        return bool(params.get("message", "").strip())

    def execute(self, params):
        msg = params["message"]
        if params["mode"] == "upper":
            msg = msg.upper()
        repeated = " ".join([msg] * params["count"])
        return SkillResult(
            success=True,
            output=repeated,
            verified=True,
            data={"repeated": repeated, "count": params["count"]},
        )


class _UnavailableSkill(Skill):
    name = "offline_tool"
    description = "Always unavailable tool."
    permission_category = "read_only"

    def is_available(self):
        return False

    def unavailability_reason(self):
        return "Backend dependency not installed."

    def validate_input(self, params):
        return isinstance(params, dict)

    def execute(self, params):  # pragma: no cover
        return SkillResult(success=True, output="should not run", verified=True)


class _SlowSkill(Skill):
    name = "slow_tool"
    description = "Sleeps past timeout."
    permission_category = "read_only"
    timeout_seconds = 0.1

    def validate_input(self, params):
        return isinstance(params, dict)

    def execute(self, params):
        time.sleep(0.5)
        return SkillResult(success=True, output="too late", verified=True)


class _UnverifiedSkill(Skill):
    name = "unverified_tool"
    description = "Reports success without independent verification."
    permission_category = "read_only"

    def validate_input(self, params):
        return isinstance(params, dict)

    def execute(self, params):
        return SkillResult(success=True, output="maybe done", verified=False)


class _CrashingSkill(Skill):
    name = "crashing_tool"
    description = "Raises an exception during execution."
    permission_category = "read_only"

    def validate_input(self, params):
        return isinstance(params, dict)

    def execute(self, params):
        raise RuntimeError("boom")


class _BadReturnSkill(Skill):
    name = "bad_return_tool"
    description = "Returns a non-SkillResult value."
    permission_category = "read_only"

    def validate_input(self, params):
        return isinstance(params, dict)

    def execute(self, params):
        return "not a SkillResult"  # type: ignore[return-value]


class _FakeProvider(AIProvider):
    def __init__(self, response):
        super().__init__(model="fake")
        self._response = response
        self.messages_seen = []

    @property
    def name(self):
        return "fake"

    @property
    def capabilities(self):
        return {AIProviderCapability.CHAT, AIProviderCapability.JSON_OUTPUT}

    def is_available(self):
        return True

    def chat(self, messages, **options):
        self.messages_seen.append(list(messages))
        return AIResponse(content=self._response, provider=self.name, model=self.model)


class SkillContractAndRegistryTests(unittest.TestCase):
    def setUp(self):
        self.registry = SkillRegistry()

    def test_registration_and_duplicate_handling(self):
        echo = _EchoSkill()
        self.registry.register(echo)
        with self.assertRaises(ValueError):
            self.registry.register(_EchoSkill())
        # Explicit overwrite allowed.
        self.registry.register(_EchoSkill(), allow_overwrite=True)
        self.assertTrue(self.registry.has("echo_tool"))
        with self.assertRaises(TypeError):
            self.registry.register("not-a-skill")  # type: ignore[arg-type]

    def test_discovery_metadata_and_search(self):
        self.registry.register(_EchoSkill())
        self.registry.register(_UnavailableSkill())

        info = self.registry.describe_skill("echo_tool")
        self.assertEqual(info["required_params"], ["message"])
        self.assertEqual(sorted(info["optional_params"]), ["count", "mode"])
        self.assertEqual(info["defaults"], {"count": 1, "mode": "plain"})
        self.assertTrue(info["available"])

        all_caps = self.registry.list_capabilities()
        avail_caps = self.registry.list_capabilities(available_only=True)
        self.assertEqual(len(all_caps), 2)
        self.assertEqual(len(avail_caps), 1)
        self.assertEqual(avail_caps[0]["name"], "echo_tool")

        matches = self.registry.find_skills("echo message")
        self.assertEqual(matches[0]["name"], "echo_tool")
        self.assertEqual(self.registry.find_skills("nonexistent_xyz"), [])
        self.assertIsNone(self.registry.describe_skill("missing"))

    def test_unknown_and_unavailable_skills_return_structured_error(self):
        res_unknown = self.registry.execute("ghost_skill", {})
        self.assertFalse(res_unknown.success)
        self.assertEqual(res_unknown.status, SKILL_STATUS_UNAVAILABLE)
        self.assertEqual(res_unknown.error_category, ERROR_UNAVAILABLE)
        self.assertEqual(res_unknown.skill_name, "ghost_skill")

        self.registry.register(_UnavailableSkill())
        res_unavail = self.registry.execute("offline_tool", {})
        self.assertFalse(res_unavail.success)
        self.assertEqual(res_unavail.status, SKILL_STATUS_UNAVAILABLE)
        self.assertEqual(res_unavail.error_category, ERROR_UNAVAILABLE)
        self.assertIn("not installed", res_unavail.error)

    def test_parameter_validation_and_defaults(self):
        self.registry.register(_EchoSkill())

        # Missing required parameter.
        res_missing = self.registry.execute("echo_tool", {})
        self.assertEqual(res_missing.status, SKILL_STATUS_INVALID_INPUT)
        self.assertEqual(res_missing.error_category, ERROR_INVALID_INPUT)
        self.assertIn("message", res_missing.error)

        # Unknown parameter rejected.
        res_extra = self.registry.execute("echo_tool", {"message": "hi", "extra": 1})
        self.assertEqual(res_extra.status, SKILL_STATUS_INVALID_INPUT)
        self.assertIn("extra", res_extra.error)

        # Bool rejected for integer.
        res_bool = self.registry.execute("echo_tool", {"message": "hi", "count": True})
        self.assertEqual(res_bool.status, SKILL_STATUS_INVALID_INPUT)
        self.assertIn("integer", res_bool.error)

        # Invalid enum and bounds.
        res_enum = self.registry.execute("echo_tool", {"message": "hi", "mode": "shout"})
        self.assertEqual(res_enum.status, SKILL_STATUS_INVALID_INPUT)
        res_bounds = self.registry.execute("echo_tool", {"message": "hi", "count": 99})
        self.assertEqual(res_bounds.status, SKILL_STATUS_INVALID_INPUT)

        # Domain validate_input catches blank string.
        res_blank = self.registry.execute("echo_tool", {"message": "   "})
        self.assertEqual(res_blank.status, SKILL_STATUS_INVALID_INPUT)

        # Valid call applies explicit defaults.
        res_ok = self.registry.execute("echo_tool", {"message": "hello"})
        self.assertTrue(res_ok.success)
        self.assertTrue(res_ok.verified)
        self.assertEqual(res_ok.status, SKILL_STATUS_OK)
        self.assertEqual(res_ok.output, "hello")
        self.assertEqual(res_ok.data["count"], 1)
        self.assertEqual(res_ok.to_dict()["status"], SKILL_STATUS_OK)

    def test_timeout_exception_unverified_and_bad_return(self):
        self.registry.register(_SlowSkill())
        res_timeout = self.registry.execute("slow_tool", {})
        self.assertFalse(res_timeout.success)
        self.assertEqual(res_timeout.status, SKILL_STATUS_TIMEOUT)
        self.assertEqual(res_timeout.error_category, ERROR_TIMEOUT)

        self.registry.register(_CrashingSkill())
        res_crash = self.registry.execute("crashing_tool", {})
        self.assertFalse(res_crash.success)
        self.assertEqual(res_crash.status, SKILL_STATUS_FAILED)
        self.assertEqual(res_crash.error_category, ERROR_EXECUTION)
        self.assertIn("boom", res_crash.error)

        self.registry.register(_UnverifiedSkill())
        res_unv = self.registry.execute("unverified_tool", {}, verify=True)
        self.assertTrue(res_unv.success)
        self.assertFalse(res_unv.verified)
        self.assertEqual(res_unv.status, SKILL_STATUS_UNVERIFIED)
        self.assertEqual(res_unv.error_category, ERROR_VERIFICATION)

        self.registry.register(_BadReturnSkill())
        res_bad = self.registry.execute("bad_return_tool", {})
        self.assertFalse(res_bad.success)
        self.assertEqual(res_bad.status, SKILL_STATUS_FAILED)
        self.assertEqual(res_bad.error_category, ERROR_EXECUTION)

    def test_builtin_skills_backward_compatible_and_strict(self):
        registry = register_builtin_skills()
        self.assertEqual(len(registry.list_skills()), len(BUILTIN_SKILLS))

        # Unknown keys and bool-as-int rejected on built-in skills.
        self.assertFalse(registry.validate_input("date_time", {"kind": "time", "extra": 1}))
        self.assertFalse(registry.validate_input("memory_recall", {"query": "x", "limit": True}))
        self.assertFalse(registry.validate_input("memory_list", {"limit": False}))
        self.assertTrue(registry.validate_input("date_time", {}))

        # Defaults applied via validate_params.
        ok, norm, err = registry.validate_params("date_time", {})
        self.assertTrue(ok)
        self.assertIsNone(err)
        self.assertEqual(norm["kind"], "time")

        # ScreenshotSkill does not treat error containing "Screenshot" as verified.
        with patch(
            "core.intelligence.skills.builtin._v2_screenshot",
            return_value="Screenshot failed: access denied",
        ):
            res = registry.execute("screenshot", {})
            self.assertFalse(res.success)
            self.assertFalse(res.verified)
            self.assertEqual(res.status, SKILL_STATUS_FAILED)


class SkillMissionIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "missions.db"
        self.engine = MissionEngine(self.db_path)
        self.safety = SafetyPolicy()
        self.registry = SkillRegistry()
        self.registry.register(_EchoSkill())
        self.registry.register(_UnavailableSkill())
        self.registry.register(_SlowSkill())
        self.executor = MissionExecutor(
            engine=self.engine, safety=self.safety, registry=self.registry
        )

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_planner_excludes_unavailable_and_applies_defaults(self):
        summary = _build_skills_summary(self.registry)
        self.assertIn("echo_tool", summary)
        self.assertNotIn("offline_tool", summary)

        raw = json.dumps({
            "title": "Echo workflow",
            "steps": [
                {
                    "title": "Run echo",
                    "skill_name": "echo_tool",
                    "input_params": {"message": "hello"},
                },
                {
                    "title": "Try offline",
                    "skill_name": "offline_tool",
                    "input_params": {},
                },
            ],
        })
        result = plan_mission_result(
            "Echo hello and try offline",
            engine=self.engine,
            provider=_FakeProvider(raw),
            registry=self.registry,
            safety=self.safety,
        )
        self.assertIsNotNone(result.mission)
        s1, s2 = result.mission["steps"]
        self.assertEqual(s1["skill_name"], "echo_tool")
        self.assertEqual(json.loads(s1["input_params"])["count"], 1)
        self.assertIsNone(s2["skill_name"])
        self.assertTrue(any("unavailable" in w.lower() for w in result.warnings))

    def test_executor_does_not_retry_invalid_input_or_unavailable(self):
        m1 = self.engine.create(
            "Invalid params",
            steps=[{"title": "Bad", "skill_name": "echo_tool", "input_params": {}}],
        )
        res1 = self.executor.execute_mission(m1["id"])
        self.assertEqual(res1["status"], "failed")
        self.assertEqual(res1["error_category"], ERROR_INVALID_INPUT)
        s1 = self.engine.get(m1["id"])["steps"][0]
        self.assertEqual(s1["retry_count"], 0)
        self.assertEqual(s1["verification_outcome"], "invalid_input")

        m2 = self.engine.create(
            "Unavailable tool",
            steps=[{"title": "Off", "skill_name": "offline_tool", "input_params": {}}],
        )
        res2 = self.executor.execute_mission(m2["id"])
        self.assertEqual(res2["status"], "failed")
        self.assertEqual(res2["error_category"], ERROR_UNAVAILABLE)
        s2 = self.engine.get(m2["id"])["steps"][0]
        self.assertEqual(s2["retry_count"], 0)
        self.assertEqual(s2["verification_outcome"], "unavailable")

    def test_optional_timeout_blocks_dependent_and_reports_partial_success(self):
        mission = self.engine.create(
            "Timeout DAG",
            steps=[
                {"title": "Slow optional", "skill_name": "slow_tool", "input_params": {}, "is_optional": True},
                {"title": "Dependent", "skill_name": "echo_tool", "input_params": {"message": "skip"}, "depends_on": [1]},
                {"title": "Independent", "skill_name": "echo_tool", "input_params": {"message": "ok"}},
            ],
        )
        result = self.executor.execute_mission(mission["id"])
        self.assertEqual(result["status"], "partial_success")
        loaded = self.engine.get(mission["id"])
        self.assertEqual([s["status"] for s in loaded["steps"]], ["failed", "blocked", "completed"])
        self.assertEqual(loaded["steps"][0]["verification_outcome"], "timeout")
        self.assertEqual(loaded["steps"][2]["verification_outcome"], "verified")
        self.assertIn("partial_success", self.executor.format_final_report(mission["id"]))


if __name__ == "__main__":
    unittest.main()
