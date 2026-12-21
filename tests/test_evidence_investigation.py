"""Deterministic tests for Phase 7.7 Evidence-Grounded Investigation & Hypothesis Revision."""

from __future__ import annotations

import gc
import tempfile
import unittest
from pathlib import Path

from core.intelligence.evidence_investigation import (
    EvidenceItem,
    EvidenceType,
    ManagedHypothesis,
    mark_duplicate_evidence,
    revise_hypothesis_with_evidence,
    summarize_investigation_evidence,
)


class TestEvidenceInvestigation(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmpdir.name)

    def tearDown(self) -> None:
        gc.collect()
        self._tmpdir.cleanup()

    def test_01_model_interpretation_never_external_verified(self) -> None:
        ev = EvidenceItem(
            "e1", "Model thinks file exists", "ollama:llama3.2:3b", "llm_generate",
            EvidenceType.LIVE_MODEL_INTERPRETATION, "h1", relationship="supports", verified=True,
        )
        self.assertFalse(ev.verified)
        self.assertFalse(ev.direct_observation)
        self.assertEqual(ev.source_reliability, "low")

        h = ManagedHypothesis("h1", "File exists", "fs")
        rev = revise_hypothesis_with_evidence(h, ev)
        self.assertIsNotNone(rev)
        self.assertLessEqual(h.confidence, 0.40)
        self.assertNotEqual(h.status, "supported")

    def test_02_duplicate_evidence_does_not_inflate_confidence(self) -> None:
        e1 = EvidenceItem("e1", "Same report line", "src_a", "fetch", EvidenceType.RETRIEVED_DOCUMENT, "h1")
        e2 = EvidenceItem("e2", "Same report line", "src_a", "fetch", EvidenceType.RETRIEVED_DOCUMENT, "h1")
        mark_duplicate_evidence([e1, e2])
        self.assertFalse(e1.is_duplicate)
        self.assertTrue(e2.is_duplicate)

        h = ManagedHypothesis("h1", "Claim", "mech")
        revise_hypothesis_with_evidence(h, e1)
        c_after_1 = h.confidence
        revise_hypothesis_with_evidence(h, e2)
        self.assertEqual(h.confidence, c_after_1)

    def test_03_real_filesystem_evidence_revises_competing_hypotheses(self) -> None:
        target = self.tmp / "data_check.txt"
        target.write_text("actual payload", encoding="utf-8")
        exists = target.exists() and target.stat().st_size > 0

        h_missing = ManagedHypothesis("h_missing", "File is missing", "absence")
        h_present = ManagedHypothesis("h_present", "File is present and non-empty", "presence")

        e_miss = EvidenceItem(
            "em", f"exists={exists}, bytes={target.stat().st_size}", str(target.name),
            "path_stat", EvidenceType.INDEPENDENTLY_VERIFIED, "h_missing",
            relationship="contradicts" if exists else "supports", verified=True,
        )
        e_pres = EvidenceItem(
            "ep", f"exists={exists}, bytes={target.stat().st_size}", str(target.name),
            "path_stat", EvidenceType.INDEPENDENTLY_VERIFIED, "h_present",
            relationship="supports" if exists else "contradicts", verified=True,
        )
        revise_hypothesis_with_evidence(h_missing, e_miss)
        revise_hypothesis_with_evidence(h_present, e_pres)
        self.assertEqual(h_missing.status, "contradicted")
        self.assertEqual(h_present.status, "supported")
        self.assertEqual(len(h_present.revision_history), 1)
        self.assertFalse(h_present.is_fact)

    def test_04_confounder_caps_confidence_and_blocks_supported(self) -> None:
        h = ManagedHypothesis("h1", "A causes B", "mech")
        ev = EvidenceItem(
            "e1", "Observed B after A", "tool", "check",
            EvidenceType.INDEPENDENTLY_VERIFIED, "h1",
            relationship="supports", confounders=["hidden_c"], verified=True,
        )
        revise_hypothesis_with_evidence(h, ev)
        self.assertLessEqual(h.confidence, 0.50)
        self.assertNotEqual(h.status, "supported")

    def test_05_simulation_cannot_establish_supported_status(self) -> None:
        h = ManagedHypothesis("h1", "Sim claim", "sim")
        ev = EvidenceItem(
            "e1", "Shadow world matched", "shadow", "simulate",
            EvidenceType.DETERMINISTIC_SIMULATION, "h1", relationship="supports", verified=True,
        )
        revise_hypothesis_with_evidence(h, ev)
        self.assertEqual(h.status, "tentative")
        self.assertFalse(ev.verified)

    def test_06_secret_redaction_and_summary(self) -> None:
        ev = EvidenceItem(
            "e1", "Found api_key=sk-1234567890abcdef1234", "log", "read",
            EvidenceType.TOOL_EXECUTION, "h1", relationship="weak_info",
        )
        self.assertNotIn("sk-1234567890abcdef1234", ev.content_summary)
        self.assertIn("[REDACTED]", ev.content_summary)
        h = ManagedHypothesis("h1", "Check log", "m")
        revise_hypothesis_with_evidence(h, ev)
        summary = summarize_investigation_evidence([h], [ev])
        self.assertEqual(summary["total_revisions"], 1)
        self.assertEqual(summary["duplicate_count"], 0)


if __name__ == "__main__":
    unittest.main()
