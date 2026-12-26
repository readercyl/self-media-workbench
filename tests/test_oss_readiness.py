#!/usr/bin/env python3
"""Open-source readiness tests: path isolation, pluggable engines, demo bootstrap, prediction stability."""
import io
import json
import os
import sys
import tempfile
import unittest
import warnings
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
APP_DIR = REPO_ROOT / "app"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import engines  # noqa: E402
import paths  # noqa: E402
import prediction  # noqa: E402
import start  # noqa: E402
import store as store_mod  # noqa: E402


class TestOpenSourceReadiness(unittest.TestCase):
    def tearDown(self):
        paths.set_workspace(None)

    def test_explicit_workspace_isolation(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td) / "biz_ws"
            data_dir = Path(td) / "separate_data"
            ws.mkdir()
            data_dir.mkdir()
            paths.set_workspace(ws)
            self.assertEqual(paths.get_workspace(data_dir), ws.resolve())
            self.assertEqual(paths.metrics_dir(data_dir), (ws / "数据与复盘").resolve())
            self.assertEqual(paths.collectors_dir(data_dir), (REPO_ROOT / "collectors").resolve())
            self.assertIsNone(paths.glossary_path(data_dir))
            self.assertIsNone(paths.voice_guide_path(data_dir))

    def test_engines_none_and_openai_compat(self):
        avail_none = engines.availability("none")
        self.assertTrue(avail_none["installed"])
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(ValueError):
                engines.run("none", "hi", {"type": "object"}, td)

            fake_body = json.dumps({
                "choices": [{"message": {"content": '{"ok": true, "answer": "demo"}'}}]
            }).encode("utf-8")

            class _FakeResp:
                def __enter__(self):
                    return self

                def __exit__(self, *a):
                    return False

                def read(self):
                    return fake_body

            with mock.patch.dict(os.environ, {
                "OPENAI_BASE_URL": "http://127.0.0.1:9999/v1",
                "OPENAI_API_KEY": "test-key",
                "OPENAI_MODEL": "demo-model",
            }):
                self.assertTrue(engines.availability("openai_compat")["installed"])
                with mock.patch("urllib.request.urlopen", return_value=_FakeResp()):
                    out = engines.run("openai_compat", "ping", {"type": "object"}, td)
                self.assertEqual(out, {"ok": True, "answer": "demo"})

    def test_demo_workspace_bootstrap_and_setup_fields(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td) / "demo_ws"
            start.ensure_demo_workspace(ws)
            st = store_mod.Store(ws / "data")
            try:
                cfg = st.settings()
                self.assertFalse(cfg["setup_completed"])
                self.assertEqual(cfg["builder"], "none")
                self.assertGreaterEqual(len(st.all("materials")), 1)
                updated = st.update_settings({"brand_name": "测试品牌", "setup_completed": True})
                self.assertTrue(updated["setup_completed"])
                self.assertEqual(updated["brand_name"], "测试品牌")
            finally:
                st.close()

    def test_prediction_fit_no_runtime_warning(self):
        feat_names = ["a", "b", "c"]
        samples = [({"a": 0.2, "b": 0.8, "c": 0.5}, 100.0), ({"a": 0.9, "b": 0.1, "c": 0.6}, 500.0), ({"a": 0.5, "b": 0.5, "c": 0.5}, 250.0)]
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", RuntimeWarning)
            res = prediction.fit_target_model(samples, feat_names, 5.0, {"a": 0.1, "b": 0.1, "c": 0.1}, prior_sigma=0.5, lam=2.0, mode="log")
        self.assertEqual(len(caught), 0, f"Unexpected RuntimeWarnings: {[str(w.message) for w in caught]}")
        self.assertEqual(res["n_samples"], 3)


if __name__ == "__main__":
    unittest.main()
