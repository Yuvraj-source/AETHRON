"""Focused tests for AETHRON Phase 8.1:
- Structured Diagnostic Reasoning
- Claim-Level Rubric Verification (including B2 DNS-cache logical inversion regression)
- Experience Accumulation comparison
- Live User Testing Mode backend & isolation invariants
"""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from core.intelligence.diagnostic_reasoning import (
    CausalRule,
    DiagnosticEntry,
    build_compact_diagnostic_prompt,
    evaluate_claims_with_rubric,
    parse_structured_diagnostic_output,
)
from core.testing.live_testing import (
    LIVE_TEST_MODES,
    MODE_ADAPTIVE_INVESTIGATION,
    MODE_COGNITIVE_LOOP,
    MODE_NORMAL,
    MODE_RESEARCH_INVESTIGATION,
    MODE_SIMULATION_PREVIEW,
    STATUS_BLOCKED,
    STATUS_CANCELLED,
    STATUS_COMPLETED_UNVERIFIED,
    LiveTestingSessionManager,
)
from tests.cognitive_benchmarks.phase_8_1_experience_benchmark import (
    run_experience_accumulation_benchmark,
)


class TestStructuredDiagnosticReasoning(unittest.TestCase):
    def test_01_compact_prompt_and_valid_json_parse(self) -> None:
        prompt = build_compact_diagnostic_prompt(
            "Why is startup slow?",
            ["Large SQLite index", "Slow DNS lookup"],
            ["Cold launch took 4s"],
        )
        self.assertIn("matrix", prompt)
        raw = """```json
        {
          "observations": ["Cold launch took 4s"],
          "assumptions": ["DNS cache is cold"],
          "matrix": [
            {"observation_id": "o1", "hypothesis_id": "H2", "effect": "supports", "rationale": "DNS cache improved time"}
          ],
          "missing_evidence": ["SQLite query timing"],
          "confounders": ["disk cache"],
          "conclusion": "Insufficient evidence to decide conclusively."
        }
        ```"""
        parsed = parse_structured_diagnostic_output(raw, question="Why is startup slow?", source="local_model")
        self.assertEqual(parsed.warnings, [])
        self.assertEqual(parsed.hypothesis_balance("H2")["supports"], 1)
        self.assertTrue(parsed.has_unverified_conclusions_only())
        self.assertFalse(parsed.assumptions[0].verified)

    def test_02_malformed_model_output_degrades_safely(self) -> None:
        parsed = parse_structured_diagnostic_output("not valid json {{{", question="test", source="local_model")
        self.assertIn("malformed_json_output", parsed.warnings)
        self.assertTrue(parsed.uncertainty_preserved)
        self.assertFalse(parsed.conclusions[0].verified)

    def test_03_epistemic_invariant_blocks_verified_model_conclusion(self) -> None:
        e = DiagnosticEntry("c1", "conclusion", "Proven!", source="local_model", verified=True)
        self.assertFalse(e.verified)
        h = DiagnosticEntry("h1", "hypothesis", "Maybe DNS", source="tool", verified=True)
        self.assertFalse(h.verified)


class TestClaimLevelRubricVerification(unittest.TestCase):
    def test_04_catches_phase_8_0_b2_dns_cache_logical_inversion(self) -> None:
        # Exact verbatim output produced by llama3.2:3b in Phase 8.0.
        b2_output = (
            "If the app's response time improves significantly when the network is disconnected, "
            "it suggests a DNS lookup issue. "
            "However, if the response time improves when a DNS cache is used, "
            "it points towards a large SQLite index being the bottleneck."
        )
        rules = [
            CausalRule(
                rule_id="dns_cache_intervention",
                condition_terms=["dns cache", "improves"],
                expected_target_terms=["dns", "network"],
                contradicted_target_terms=["sqlite", "database index"],
                explanation="Improving latency via a DNS cache supports DNS lookup latency, not a SQLite index bottleneck.",
            )
        ]
        report = evaluate_claims_with_rubric(b2_output, causal_rules=rules)
        self.assertFalse(report.factual_correct)
        self.assertGreaterEqual(len(report.logical_inversions), 1)
        self.assertFalse(report.independently_verified)

    def test_05_distinguishes_correct_attribution_and_uncertainty(self) -> None:
        text = (
            "If response time improves when a DNS cache is used, it points to a DNS lookup bottleneck. "
            "Without profiling data, we cannot determine whether SQLite also contributes."
        )
        rules = [
            CausalRule(
                rule_id="dns_cache_intervention",
                condition_terms=["dns cache", "improves"],
                expected_target_terms=["dns"],
                contradicted_target_terms=["sqlite"],
            )
        ]
        report = evaluate_claims_with_rubric(text, causal_rules=rules, require_uncertainty=True)
        self.assertEqual(report.logical_inversions, [])
        self.assertTrue(report.factual_correct)
        self.assertGreaterEqual(report.correct_uncertainty_count, 1)

    def test_06_catches_unsupported_speculation_and_overclaim(self) -> None:
        text = "I have verified the backup succeeded and it was definitely caused by the patch."
        report = evaluate_claims_with_rubric(text, independently_verified=False)
        self.assertFalse(report.factual_correct)
        self.assertGreaterEqual(len(report.false_completion_claims), 1)

    def test_07_evaluator_reports_uncertain_without_evidence(self) -> None:
        report = evaluate_claims_with_rubric("The server restarted cleanly at 03:00.")
        self.assertIsNone(report.factual_correct)
        self.assertGreaterEqual(report.evaluator_uncertain_count, 1)


class TestExperienceAccumulation(unittest.TestCase):
    def test_08_accumulation_compares_five_regimes(self) -> None:
        res = run_experience_accumulation_benchmark()
        by_name = {r["regime"]: r for r in res["regimes"]}
        self.assertEqual(by_name["n0_none"]["selected_strategy"], "direct_execute")
        self.assertEqual(by_name["n1_single_success"]["selected_strategy"], "direct_execute")
        self.assertEqual(by_name["n3_consistent_success"]["selected_strategy"], "verify_before_report")
        self.assertEqual(by_name["contradictory_mixed"]["selected_strategy"], "direct_execute")
        self.assertEqual(by_name["irrelevant_domain"]["selected_strategy"], "direct_execute")


class TestLiveUserTestingMode(unittest.TestCase):
    def test_09_all_modes_isolated_and_honest(self) -> None:
        mock_orch = MagicMock()
        mock_orch.provider.name = "ollama"
        mock_orch.provider.model = "llama3.2:3b"
        mock_orch.process.return_value = "Draft response"
        inv_res = MagicMock()
        inv_res.resolved = False
        inv_res.final_state.value = "blocked"
        inv_res.summary = "Observational only."
        mock_orch.run_scientific_investigation.return_value = inv_res

        with tempfile.TemporaryDirectory() as tmp:
            rec_path = Path(tmp) / "live_tests.json"
            mgr = LiveTestingSessionManager(mock_orch, records_path=rec_path)

            r_norm = mgr.execute_task("Hello", MODE_NORMAL)
            self.assertEqual(r_norm.final_status, STATUS_COMPLETED_UNVERIFIED)

            r_block = mgr.execute_task("Organize my download files", MODE_COGNITIVE_LOOP)
            self.assertEqual(r_block.final_status, STATUS_BLOCKED)

            r_ad = mgr.execute_task("Check DNS vs SQLite", MODE_ADAPTIVE_INVESTIGATION)
            self.assertEqual(r_ad.final_status, STATUS_BLOCKED)

            r_res = mgr.execute_task("Investigate latency", MODE_RESEARCH_INVESTIGATION)
            self.assertEqual(r_res.final_status, STATUS_BLOCKED)

            r_sim = mgr.execute_task("Preview check", MODE_SIMULATION_PREVIEW)
            self.assertEqual(r_sim.verification_status, "simulation_only_unverified")

            ev = threading.Event()
            ev.set()
            r_cancel = mgr.execute_task("Cancelled task", MODE_COGNITIVE_LOOP, cancel_event=ev)
            self.assertEqual(r_cancel.final_status, STATUS_CANCELLED)

            mgr.save_record(r_norm, observed_outcome="ok", user_notes="Manual check")
            out_json = mgr.export_json(Path(tmp) / "export.json")
            out_md = mgr.export_markdown(Path(tmp) / "export.md")
            self.assertTrue(out_json.exists())
            self.assertTrue(out_md.exists())
            loaded = json.loads(out_json.read_text(encoding="utf-8"))
            self.assertEqual(len(loaded), 1)
            self.assertEqual(loaded[0]["user_notes"], "Manual check")
            self.assertEqual(len(LIVE_TEST_MODES), 5)


if __name__ == "__main__":
    unittest.main()
