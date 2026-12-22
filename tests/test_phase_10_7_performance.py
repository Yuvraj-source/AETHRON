"""Phase 10.7 — Performance Optimization & Circular-Import Regression Tests."""

from __future__ import annotations

import json
import unittest
from unittest.mock import MagicMock, patch

from core.intelligence.brain import _ollama_chat
from core.intelligence.providers.base import AIMessage
from core.intelligence.providers.ollama import OllamaProvider


class TestPhase107Performance(unittest.TestCase):
    def test_01_windows_apps_imports_cleanly_without_circular_import(self) -> None:
        # Importing windows_apps in isolation must not trigger circular ImportError.
        import core.automation.windows_apps as wa

        self.assertTrue(callable(wa.discover_registry_app_paths))
        self.assertTrue(callable(wa.clear_registry_app_cache))

    def test_02_registry_cache_avoids_repeated_scans_and_clears(self) -> None:
        import core.automation.windows_apps as wa

        wa.clear_registry_app_cache()
        first = wa.discover_registry_app_paths(use_cache=True)
        second = wa.discover_registry_app_paths(use_cache=True)
        self.assertEqual(first, second)
        # Returned dict is a defensive copy (mutating it must not corrupt cache).
        second["__test_mutation__"] = "bad"
        third = wa.discover_registry_app_paths(use_cache=True)
        self.assertNotIn("__test_mutation__", third)
        wa.clear_registry_app_cache()

    def test_03_ollama_chat_forwards_model_and_keep_alive(self) -> None:
        captured = {}

        class _FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps({"message": {"content": "OK"}}).encode("utf-8")

        def _fake_urlopen(req, timeout=None):
            captured["payload"] = json.loads(req.data.decode("utf-8"))
            captured["timeout"] = timeout
            return _FakeResp()

        with patch("core.intelligence.brain.urllib.request.urlopen", side_effect=_fake_urlopen):
            out = _ollama_chat([{"role": "user", "content": "hi"}], model="custom:3b", keep_alive="15m")

        self.assertEqual(out, "OK")
        self.assertEqual(captured["payload"]["model"], "custom:3b")
        self.assertEqual(captured["payload"]["keep_alive"], "15m")

    def test_04_ollama_provider_passes_configured_model_and_keep_alive(self) -> None:
        prov = OllamaProvider(model="llama3.2:3b", keep_alive="20m")
        with patch("core.intelligence.providers.ollama._ollama_chat", return_value="OK") as mock_chat:
            res = prov.chat([AIMessage(role="user", content="ping")])
        self.assertEqual(res.content, "OK")
        mock_chat.assert_called_once_with(
            [{"role": "user", "content": "ping"}],
            timeout=180,
            model="llama3.2:3b",
            keep_alive="20m",
        )


if __name__ == "__main__":
    unittest.main()
