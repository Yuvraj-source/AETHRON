"""Phase 10.10 — Comprehensive System Stabilization Regression Tests.

Verifies the PEP 562 lazy export fix in ``core/intelligence/__init__.py``
eliminates all 11 previously failing standalone circular imports while
preserving public ``from core.intelligence import AethronOrchestrator``.
"""

from __future__ import annotations

import subprocess
import sys
import unittest

_PREVIOUSLY_BROKEN_MODULES = (
    "core.automation.skills",
    "core.missions.adaptive",
    "core.missions.mission_commands",
    "core.missions.mission_executor",
    "core.missions.mission_planner",
    "core.research",
    "core.research.evidence",
    "core.research.research_engine",
    "core.research.search_provider",
    "core.research.skill",
    "core.research.web_retrieval",
)


class TestPhase1010StabilityRepairs(unittest.TestCase):
    def test_01_public_lazy_imports_still_work(self) -> None:
        from core.intelligence import AethronOrchestrator, get_default_orchestrator

        self.assertTrue(callable(AethronOrchestrator))
        self.assertTrue(callable(get_default_orchestrator))

    def test_02_all_11_previously_broken_standalone_imports_succeed(self) -> None:
        for mod in _PREVIOUSLY_BROKEN_MODULES:
            with self.subTest(module=mod):
                proc = subprocess.run(
                    [sys.executable, "-c", f"import {mod}"],
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                self.assertEqual(
                    proc.returncode,
                    0,
                    f"Standalone import failed for {mod}: {(proc.stderr or '').strip()}",
                )


if __name__ == "__main__":
    unittest.main()
