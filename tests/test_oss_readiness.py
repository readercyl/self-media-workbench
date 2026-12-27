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
            self.assertEqual(paths.metrics_dir(data_dir), (ws / "数据").resolve())
            self.assertEqual(paths.collectors_dir(data_dir), (REPO_ROOT / "collectors").resolve())
            self.assertIsNone(paths.glossary_path(data_dir))
            self.assertIsNone(paths.voice_guide_path(data_dir))

    def test_get_workspace_does_not_hijack_parent(self):
        with tempfile.TemporaryDirectory() as td:
            parent = Path(td)
            (parent / "数据").mkdir()
            (parent / "生产中").mkdir()
            child = parent / "my_ws"
            child_data = child / "数据"
            child_data.mkdir(parents=True)
            paths.set_workspace(None)
            self.assertEqual(paths.get_workspace(child_data), child.resolve())

    def test_prediction_project_dir_resolves_unified_data_root(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            data_dir = ws / "数据"
            ep_dir = ws / "已发布" / "视频12-12.26-测试"
            data_dir.mkdir(parents=True)
            ep_dir.mkdir(parents=True)
            paths.set_workspace(None)
            self.assertEqual(prediction.project_dir_from_root(data_dir), ws.resolve())
            self.assertEqual(prediction._find_episode_dir(prediction.project_dir_from_root(data_dir), "视频12"), ep_dir.resolve())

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
            st = store_mod.Store(ws / "数据")
            try:
                cfg = st.settings()
                self.assertFalse(cfg["setup_completed"])
                self.assertEqual(cfg["builder"], "none")
                self.assertGreaterEqual(len(st.all("materials")), 1)
                updated = st.update_settings({"brand_name": "测试品牌", "setup_completed": True})
                self.assertTrue(updated["setup_completed"])
                self.assertEqual(updated["brand_name"], "测试品牌")
                self.assertTrue((ws / "数据" / "workbench.db").is_file())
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

    def test_unified_db_preserves_content_on_metrics_rebuild(self):
        collectors_dir = REPO_ROOT / "collectors"
        if str(collectors_dir) not in sys.path:
            sys.path.insert(0, str(collectors_dir))
        import metrics_store  # noqa: E402
        import unified_db  # noqa: E402

        with tempfile.TemporaryDirectory() as td:
            d = Path(td) / "数据"
            (d / "snapshots").mkdir(parents=True)
            store_mod.initialize(d, builder="none")
            st = store_mod.Store(d)
            st.material({"url": "https://www.xiaohongshu.com/explore/uni001", "title": "统一库测试"})
            st.close()
            self.assertEqual(metrics_store.db_path_for(d).resolve(), (d / "workbench.db").resolve())
            metrics_store.rebuild_db(d)
            info = unified_db.stats(d)
            self.assertTrue(info["exists"])
            self.assertEqual(info["wb_items"].get("materials"), 1)
            self.assertIn("videos", info["tables"])


if __name__ == "__main__":
    unittest.main()
