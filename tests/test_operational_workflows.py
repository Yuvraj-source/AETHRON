"""Phase 4.4 end-to-end operational workflow tests through real Core stack.

Executes multi-step tasks through ``AethronOrchestrator`` -> ``MissionEngine``
-> ``MissionExecutor`` -> ``SkillRegistry`` (using real built-in skills) on
isolated temporary directories and temporary SQLite databases.
"""

from __future__ import annotations

import gc
import http.server
import tempfile
import threading
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch

from core.automation.browser import check_browser_capabilities
from core.automation.vision import capture_webcam_snapshot, check_vision_capabilities
from core.intelligence.orchestrator import AethronOrchestrator
from core.intelligence.providers.base import AIProvider, AIProviderCapability, AIResponse
from core.intelligence.safety import SafetyPolicy
from core.intelligence.skills.builtin import register_builtin_skills
from core.intelligence.verification import EVIDENCE_MISSION_OUTCOME, STATUS_VERIFIED
from core.memory import memory_store
from core.missions.mission_engine import MissionEngine
from core.missions.mission_executor import MissionExecutor


def _make_pdf(path: Path, text: str) -> None:
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode("latin-1")
    comp = zlib.compress(stream)
    path.write_bytes(
        b"%PDF-1.4\n1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n"
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n"
        b"3 0 obj << /Type /Page /Parent 2 0 R /Contents 4 0 R >> endobj\n"
        b"4 0 obj << /Filter /FlateDecode /Length " + str(len(comp)).encode() + b" >>\n"
        b"stream\n" + comp + b"\nendstream\nendobj\n%%EOF\n"
    )


class _SimpleHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(
            b"<html><head><title>AETHRON Live Test</title></head>"
            b"<body><p>Operational webpage inspection confirmed.</p>"
            b"<a href='/docs'>Docs</a></body></html>"
        )

    def log_message(self, format, *args):
        return


class _StubProvider(AIProvider):
    def __init__(self):
        super().__init__(model="stub")

    @property
    def name(self):
        return "ollama"

    @property
    def capabilities(self):
        return {AIProviderCapability.CHAT, AIProviderCapability.JSON_OUTPUT}

    def is_available(self):
        return True

    def chat(self, messages, **options):
        return AIResponse(content="ok", provider=self.name, model=self.model)

    def extract_memories(self, user_message):
        return []

    def plan_mission(self, user_goal):
        return {}


class OperationalWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _SimpleHandler)
        cls._port = cls._server.server_address[1]
        cls._thread = threading.Thread(target=cls._server.serve_forever, daemon=True)
        cls._thread.start()

    @classmethod
    def tearDownClass(cls):
        cls._server.shutdown()
        cls._server.server_close()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.mem_db = self.root / "mem.db"
        self.mission_db = self.root / "missions.db"
        self._mem_patch = patch.object(memory_store, "DB_PATH", self.mem_db)
        self._mem_patch.start()
        self.engine = MissionEngine(self.mission_db)
        self.registry = register_builtin_skills()
        self.executor = MissionExecutor(
            engine=self.engine, safety=SafetyPolicy(), registry=self.registry
        )
        self.orch = AethronOrchestrator(
            provider=_StubProvider(),
            mission_engine=self.engine,
            skill_registry=self.registry,
            mission_executor=self.executor,
        )

    def tearDown(self):
        self._mem_patch.stop()
        gc.collect()
        try:
            self._tmp.cleanup()
        except Exception:
            pass

    def test_01_multistep_pdf_search_read_and_report_through_orchestrator(self):
        pdf = self.root / "energy_notes.pdf"
        _make_pdf(pdf, "Solid-state batteries offer higher energy density and safety.")
        out_name = "pdf_summary.md"

        mission = self.engine.create(
            "Find PDF, read it, and save report",
            steps=[
                {"title": "Find PDFs", "skill_name": "file_search", "input_params": {"root_dir": str(self.root), "extension": "pdf"}},
                {"title": "Read PDF", "skill_name": "document_read", "input_params": {"file_path": str(pdf)}, "depends_on": [1]},
                {
                    "title": "Save Report",
                    "skill_name": "report_save",
                    "input_params": {
                        "root_dir": str(self.root),
                        "filename": out_name,
                        "content": "# Summary\nSolid-state batteries offer higher energy density and safety.\n",
                        "overwrite": True,
                    },
                    "depends_on": [2],
                },
            ],
        )
        # Approve report_save step (system_change skill) explicitly.
        self.executor.approve_step_by_position(mission["id"], 3)

        reply = self.orch.process(f"start mission {mission['id']}")
        self.assertIn("pdf_summary.md", reply)
        self.assertTrue((self.root / out_name).is_file())

        trace = self.orch.get_cognitive_trace(1)[0]
        self.assertEqual(trace["path"], "mission_execute")
        self.assertEqual(trace["status"], STATUS_VERIFIED)
        self.assertTrue(trace["verified"])
        self.assertEqual(trace["evidence_kind"], EVIDENCE_MISSION_OUTCOME)

    def test_02_multistep_webpage_inspect_and_save_report(self):
        url = f"http://127.0.0.1:{self._port}/"
        mission = self.engine.create(
            "Inspect page and save report",
            steps=[
                {"title": "Inspect Page", "skill_name": "browser_inspect", "input_params": {"url": url}},
                {
                    "title": "Save Web Report",
                    "skill_name": "report_save",
                    "input_params": {
                        "root_dir": str(self.root),
                        "filename": "web_report.md",
                        "content": f"# Web Inspection\nSource: {url}\n",
                    },
                    "depends_on": [1],
                },
            ],
        )
        self.executor.approve_step_by_position(mission["id"], 2)
        self.orch.process(f"start mission {mission['id']}")
        self.assertTrue((self.root / "web_report.md").is_file())
        m = self.engine.get(mission["id"])
        self.assertEqual(m["status"], "completed")

    def test_03_partial_failure_preserves_completed_step_and_blocks_downstream(self):
        (self.root / "a.pdf").write_bytes(b"%PDF-1.4\n%%EOF\n")
        mission = self.engine.create(
            "Partial failure check",
            steps=[
                {"title": "Find PDFs", "skill_name": "file_search", "input_params": {"root_dir": str(self.root), "extension": "pdf"}},
                {"title": "Invalid URL", "skill_name": "browser_inspect", "input_params": {"url": "ftp://invalid.example"}, "depends_on": [1]},
                {"title": "Save Report", "skill_name": "report_save", "input_params": {"root_dir": str(self.root), "filename": "never.md", "content": "x"}, "depends_on": [2]},
            ],
        )
        self.executor.approve_step_by_position(mission["id"], 3)
        self.orch.process(f"start mission {mission['id']}")
        m = self.engine.get(mission["id"])
        statuses = {s["position"]: s["status"] for s in m["steps"]}
        self.assertEqual(statuses[1], "completed")
        self.assertEqual(statuses[2], "failed")
        self.assertEqual(statuses[3], "blocked")
        self.assertFalse((self.root / "never.md").exists())

    def test_04_consequential_file_organize_requires_approval(self):
        src = self.root / "note.txt"
        src.write_text("keep safe", encoding="utf-8")
        mission = self.engine.create(
            "Organize files",
            steps=[
                {
                    "title": "Move file",
                    "skill_name": "file_organize",
                    "input_params": {"root_dir": str(self.root), "moves": [{"src": "note.txt", "dst": "sub/note.txt"}], "approved": True},
                }
            ],
        )
        out = self.executor.execute_mission(mission["id"])
        self.assertEqual(out["status"], "waiting_for_approval")
        self.assertTrue(src.is_file())

    def test_05_cancelled_mission_never_executes(self):
        mission = self.engine.create(
            "Cancelled",
            steps=[{"title": "Find", "skill_name": "file_search", "input_params": {"root_dir": str(self.root)}}],
        )
        self.engine.cancel(mission["id"])
        out = self.executor.execute_mission(mission["id"])
        self.assertEqual(out["status"], "cancelled")
        self.assertEqual(self.engine.get(mission["id"])["steps"][0]["status"], "pending")

    def test_06_honest_hardware_and_dependency_status_checks(self):
        bc = check_browser_capabilities()
        self.assertTrue(bc["readonly_http_inspector_available"])
        cam = capture_webcam_snapshot(self.root / "c.jpg", explicit_permission=False)
        self.assertEqual(cam["status"], "permission_required")
        vc = check_vision_capabilities(ollama_base_url="http://127.0.0.1:1", timeout=0.5)
        self.assertFalse(vc["vision_available"])


if __name__ == "__main__":
    unittest.main()
