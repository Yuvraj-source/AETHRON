"""Focused tests for Phase 4.2 Practical Automation MVP (Workflows A–F)."""

from __future__ import annotations

import tempfile
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch

from core.automation.files import (
    execute_organize_files,
    preview_organize_files,
    read_document,
    search_files,
)
from core.automation.vision import (
    analyze_image,
    capture_webcam_snapshot,
    check_vision_capabilities,
    compare_window_observations,
    is_vision_model_name,
    observe_active_window,
)
from core.intelligence.skills.builtin import BUILTIN_SKILLS, register_builtin_skills


def _write_minimal_pdf(path: Path, text: str) -> None:
    """Create a valid minimal single-page PDF with a FlateDecode text stream."""
    content = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode("latin-1")
    compressed = zlib.compress(content)
    pdf = (
        b"%PDF-1.4\n"
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n"
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n"
        b"3 0 obj << /Type /Page /Parent 2 0 R /Contents 4 0 R >> endobj\n"
        b"4 0 obj << /Filter /FlateDecode /Length " + str(len(compressed)).encode() + b" >>\n"
        b"stream\n" + compressed + b"\nendstream\nendobj\n"
        b"%%EOF\n"
    )
    path.write_bytes(pdf)


class AutomationMVPTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_01_all_automation_skills_registered(self):
        reg = register_builtin_skills()
        names = {s.name for s in reg.list_skills()}
        for expected in ("file_search", "document_read", "file_organize", "screen_observe", "camera_capture"):
            self.assertIn(expected, names)
        self.assertEqual(len(names), len(BUILTIN_SKILLS))

    def test_02_workflow_b_file_search_pdf(self):
        _write_minimal_pdf(self.root / "report_a.pdf", "Alpha quarterly report")
        _write_minimal_pdf(self.root / "notes_b.pdf", "Beta meeting notes")
        (self.root / "ignore.txt").write_text("not a pdf", encoding="utf-8")

        res = search_files(self.root, extension="pdf")
        self.assertEqual(res["status"], "ok")
        self.assertTrue(res["verified"])
        self.assertEqual([m["name"] for m in res["matches"]], ["notes_b.pdf", "report_a.pdf"])

        reg = register_builtin_skills()
        sr = reg.execute("file_search", {"root_dir": str(self.root), "extension": "pdf"})
        self.assertTrue(sr.success)
        self.assertTrue(sr.verified)
        self.assertIn("report_a.pdf", sr.output)

    def test_03_workflow_c_document_read_pdf_and_text(self):
        pdf_path = self.root / "sample.pdf"
        _write_minimal_pdf(pdf_path, "Solid state batteries improve EV safety")
        res = read_document(pdf_path)
        self.assertEqual(res["status"], "ok")
        self.assertTrue(res["verified"])
        self.assertIn("Solid state batteries improve EV safety", res["content"])

        txt_path = self.root / "readme.md"
        txt_path.write_text("# AETHRON Notes\nLocal-first automation.", encoding="utf-8")
        res_txt = read_document(txt_path)
        self.assertEqual(res_txt["status"], "ok")
        self.assertIn("Local-first automation", res_txt["content"])

    def test_04_file_organize_preview_approval_and_traversal_block(self):
        src = self.root / "draft.txt"
        src.write_text("hello", encoding="utf-8")
        moves = [
            {"src": "draft.txt", "dst": "organized/draft.txt"},
            {"src": "draft.txt", "dst": "../escape.txt"},
        ]
        prev = preview_organize_files(self.root, moves)
        self.assertEqual(len(prev["planned"]), 1)
        self.assertEqual(len(prev["rejected"]), 1)
        self.assertIn("escapes", prev["rejected"][0]["reason"].lower())

        blocked = execute_organize_files(self.root, moves, approved=False)
        self.assertEqual(blocked["status"], "approval_required")
        self.assertTrue(src.is_file())

        done = execute_organize_files(self.root, moves, approved=True)
        self.assertEqual(done["status"], "partial")
        self.assertTrue((self.root / "organized" / "draft.txt").is_file())
        self.assertFalse(src.exists())

    def test_05_workflow_d_vision_capability_honesty(self):
        self.assertFalse(is_vision_model_name("llama3.2:3b"))
        self.assertFalse(is_vision_model_name("llama3.2:1b"))
        self.assertTrue(is_vision_model_name("llama3.2-vision:11b"))
        self.assertTrue(is_vision_model_name("llava:7b"))

        img = self.root / "fake.png"
        img.write_bytes(b"\x89PNG\r\n\x1a\n")
        res = analyze_image(img, model="llama3.2:3b")
        self.assertEqual(res["status"], "unavailable")
        self.assertFalse(res["verified"])
        self.assertIn("not a vision-capable model", res["error"])

        win_before = {"title": "Desktop"}
        win_after = {"title": "Google Chrome", "dialog_detected": False}
        cmp = compare_window_observations(win_before, win_after)
        self.assertTrue(cmp["window_changed"])

    def test_06_workflow_e_camera_requires_explicit_permission(self):
        out = self.root / "cam.jpg"
        denied = capture_webcam_snapshot(out, explicit_permission=False)
        self.assertEqual(denied["status"], "permission_required")
        self.assertFalse(denied["verified"])

        with patch("core.automation.vision.importlib.util.find_spec", return_value=None):
            unavail = capture_webcam_snapshot(out, explicit_permission=True)
            self.assertEqual(unavail["status"], "unavailable")
            self.assertFalse(unavail["verified"])

    def test_07_workflow_f_safe_recovery_on_missing_resources(self):
        miss_search = search_files(self.root / "does_not_exist")
        self.assertEqual(miss_search["status"], "failed")
        self.assertFalse(miss_search["verified"])

        miss_doc = read_document(self.root / "missing.pdf")
        self.assertEqual(miss_doc["status"], "failed")
        self.assertFalse(miss_doc["verified"])

        reg = register_builtin_skills()
        sr = reg.execute("document_read", {"file_path": str(self.root / "missing.pdf")})
        self.assertFalse(sr.success)
        self.assertFalse(sr.verified)

    def test_08_real_window_observation_api(self):
        obs = observe_active_window()
        self.assertIn("available", obs)
        self.assertIn("dialog_detected", obs)


if __name__ == "__main__":
    unittest.main()
