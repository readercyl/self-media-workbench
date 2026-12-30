#!/usr/bin/env python3
"""Regression & safety tests for SelfMediaWorkbench (stdlib unittest, isolated temp dirs)."""
import gzip
import http.client
import json
import os
import re
import sqlite3
import struct
import subprocess
import sys
import tempfile
import time
import unittest
import zlib
from pathlib import Path
from unittest import mock

WB_ROOT = Path(__file__).resolve().parent.parent
APP_DIR = WB_ROOT / "app"
METRICS_SCRIPTS = WB_ROOT.parent / "数据与复盘" / "scripts"
for p in (str(APP_DIR), str(METRICS_SCRIPTS)):
    if p not in sys.path:
        sys.path.insert(0, p)

import autoresearch
import dissect
import engines
import jobs
import library
import metrics
import metrics_store
import pipeline
import prediction
import providers
import public_pretrain
import server
import sponsor
import store as store_mod
import transcribe
from store import Store


def _make_png_bytes(width: int, height: int) -> bytes:
    """Minimal valid PNG header with IHDR for _read_image_size tests."""
    sig = b"\x89PNG\r\n\x1a\n"
    ihdr_data = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    ihdr = struct.pack(">I", len(ihdr_data)) + b"IHDR" + ihdr_data + struct.pack(">I", zlib.crc32(b"IHDR" + ihdr_data) & 0xFFFFFFFF)
    return sig + ihdr


def _make_webp_vp8_bytes(width: int, height: int) -> bytes:
    """Minimal RIFF WEBP VP8 (lossy) header."""
    # VP8 frame tag (3B) + start code (3B) + width/height LE16 (masked 14-bit)
    vp8_payload = b"\x00\x00\x00\x9d\x01\x2a" + struct.pack("<HH", width & 0x3FFF, height & 0x3FFF) + b"\x00" * 6
    vp8_chunk = b"VP8 " + struct.pack("<I", len(vp8_payload)) + vp8_payload
    riff_body = b"WEBP" + vp8_chunk
    return b"RIFF" + struct.pack("<I", len(riff_body)) + riff_body


class LibraryTests(unittest.TestCase):
    def test_atomic_json_roundtrip(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "sub" / "a.json"
            library.atomic_json(p, {"ok": True, "n": 42})
            self.assertEqual(json.loads(p.read_text(encoding="utf-8")), {"ok": True, "n": 42})
            self.assertEqual(list(p.parent.glob("*.tmp")), [])

    def test_parse_int_metric_edge_cases(self):
        self.assertIsNone(library.parse_int_metric("."))
        self.assertIsNone(library.parse_int_metric(""))
        self.assertIsNone(library.parse_int_metric(None))
        self.assertEqual(library.parse_int_metric(0), 0)
        self.assertEqual(library.parse_int_metric("0"), 0)
        self.assertEqual(library.parse_int_metric("1.2万"), 12000)
        self.assertEqual(library.parse_int_metric("2.5k"), 2500)
        self.assertEqual(library.parse_int_metric("1,234"), 1234)

    def test_extract_hashtags_preserves_hyphens(self):
        tags = library.extract_hashtags("聊聊 #AI-Agent 和 #Claude_Code 以及 #效率工具！")
        self.assertIn("#AI-Agent", tags)
        self.assertIn("#Claude_Code", tags)
        self.assertIn("#效率工具", tags)

    def test_normalize_keyword_key_strips_vertical_bar(self):
        self.assertEqual(library.normalize_keyword_key("AI丨工具 教程"), library.normalize_keyword_key("ai工具教程"))

    def test_is_relative_to_blocks_prefix_sibling(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td) / "icons"
            sibling = Path(td) / "icons_evil" / "x.png"
            base.mkdir()
            sibling.parent.mkdir()
            self.assertTrue(library.is_relative_to(base / "a.png", base))
            self.assertFalse(library.is_relative_to(sibling, base))


class EnginesTests(unittest.TestCase):
    def test_safe_error_redacts_query_tokens_and_cookie(self):
        raw = "GET https://example.com/a?token=SECRET123&api_key=KEY456&cookie=C789 failed"
        out = engines.safe_error(raw)
        self.assertNotIn("SECRET123", out)
        self.assertNotIn("KEY456", out)
        self.assertNotIn("C789", out)

    def test_extract_first_json_object_non_greedy(self):
        txt = 'noise {"a": 1, "b": {"c": 2}} trailing {"ignored": 9}'
        self.assertEqual(engines._extract_first_json_object(txt), {"a": 1, "b": {"c": 2}})
        with self.assertRaises(json.JSONDecodeError):
            engines._extract_first_json_object("no json here")


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)
        store_mod.initialize(self.root)
        self.store = Store(self.root)

    def tearDown(self):
        self.td.cleanup()

    def test_readonly_all_does_not_create_config(self):
        cfg_path = self.root / "config.json"
        before_mtime = cfg_path.stat().st_mtime_ns
        self.assertEqual(self.store.all("materials"), [])
        self.assertEqual(cfg_path.stat().st_mtime_ns, before_mtime)

    def test_mutate_is_atomic_and_material_preserves_none_metrics(self):
        rec = self.store.material({"url": "https://www.xiaohongshu.com/explore/abc123", "title": "测试", "metrics": {"likes": 120, "saves": 40}})
        mid = rec["id"]
        # Updating with None/omitted metric should preserve previous value
        updated = self.store.material({"url": "https://www.xiaohongshu.com/explore/abc123", "title": "测试2", "metrics": {"likes": None, "comments": 9}})
        self.assertEqual(updated["id"], mid)
        self.assertEqual(updated["metrics"]["likes"], 120)
        self.assertEqual(updated["metrics"]["saves"], 40)
        self.assertEqual(updated["metrics"]["comments"], 9)

    def test_import_structured_creator_dedups_within_batch(self):
        text = "\n".join([
            "博主名称：测试博主",
            "博主链接：https://www.xiaohongshu.com/user/profile/123",
            "笔记标题：第一篇爆款",
            "笔记链接：https://www.xiaohongshu.com/explore/dup001",
            "点赞量：100",
            "---",
            "笔记标题：第一篇爆款",
            "笔记链接：https://www.xiaohongshu.com/explore/dup001",
            "点赞量：120",
        ])
        res = self.store.import_structured_creator(text, account_scope="主账号")
        self.assertEqual(len(self.store.all("creators")), 1)
        self.assertEqual(res.get("added", 0) + res.get("updated", 0), 1)
        # Also verify multi-note creator intra-batch dedup in parse_structured_notes
        notes = store_mod.parse_structured_notes(text)
        self.assertEqual(len(notes), 2)
        self.store.material(notes[0])
        self.store.material(notes[1])
        self.assertEqual(len(self.store.all("materials")), 1)

    def test_tikhub_naive_unlock_and_atomic_limit(self):
        cfg = self.store.config()
        cfg["tikhub_enabled"] = True
        cfg["tikhub_monthly_limit"] = 1
        cfg["tikhub_unlocked_until"] = "2099-01-01T00:00:00"
        self.store._save_raw_config(cfg)
        st = self.store.tikhub_status()
        self.assertTrue(st["manual_unlocked"])
        self.store.reserve_tikhub_call("test")
        with self.assertRaises(Exception):
            self.store.reserve_tikhub_call("test2")

    def test_decide_normalizes_scope(self):
        m = self.store.material({"url": "https://www.xiaohongshu.com/explore/ref001", "title": "参考"})
        t, created = self.store.simple_topic("AI 效率", [m["id"]], keyword="AI")
        self.assertTrue(created)
        dec = self.store.decide(t["id"], {"decision": "confirmed", "account_scopes": ["主账号"]})
        self.assertEqual(dec["decision"], "confirmed")
        self.assertEqual(dec["account_scope"], "主账号")
        self.assertNotIn("account_scopes", dec)

    def test_apply_keyword_groups(self):
        m = self.store.material({"url": "https://www.xiaohongshu.com/explore/ref002", "title": "参考2"})
        self.store.simple_topic("工具", [m["id"]], keyword="AI丨工具")
        res = self.store.apply_keyword_groups([{"canonical": "效率工具", "keywords": ["AI工具"]}])
        self.assertIsInstance(res, dict)
        t = self.store.all("topics")[0]
        self.assertEqual(t.get("canonical_keyword"), "效率工具")

    def test_derive_topic_creates_independent_record_and_dedups(self):
        m = self.store.material({"url": "https://www.xiaohongshu.com/explore/ref003", "title": "母题素材"})
        src, _ = self.store.simple_topic("母题素材", [m["id"]], keyword="土豆姐选题")
        d1, c1 = self.store.derive_topic(src["id"], "土豆姐选题·翻译提示词，163、QQ邮箱")
        self.assertTrue(c1)
        self.assertNotEqual(d1["id"], src["id"])
        self.assertEqual(d1["references"], [m["id"]])
        self.assertEqual(d1["parent_topic_id"], src["id"])
        self.assertEqual(d1["keywords"], ["土豆姐选题·翻译提示词，163、QQ邮箱"])
        self.assertEqual(d1["title"], "母题素材")
        # Duplicate unlocked derive reuses existing record.
        d1_dup, c1_dup = self.store.derive_topic(src["id"], "土豆姐选题·翻译提示词，163、QQ邮箱")
        self.assertFalse(c1_dup)
        self.assertEqual(d1_dup["id"], d1["id"])
        # Confirming derived topic does not affect source topic.
        self.store.decide(d1["id"], {"decision": "confirmed", "episode_id": "视频99"})
        src_after = self.store.get("topics", src["id"])
        self.assertFalse(src_after.get("episode_id"))
        # Self-created topic derive preserves empty refs and uses keyword as title.
        s0, _ = self.store.create_keyword_topic("母题A")
        sd, sc = self.store.derive_topic(s0["id"], "母题A·子角度1")
        self.assertTrue(sc)
        self.assertEqual(sd["references"], [])
        self.assertEqual(sd["title"], "母题A·子角度1")
        self.assertEqual(sd["origin"], "manual_keyword")


class JobsTests(unittest.TestCase):
    def test_slim_task_drops_prompt_and_submit_keeps_active(self):
        with tempfile.TemporaryDirectory() as td:
            jm = jobs.Jobs(td)
            slim = jm._slim_task({"id": "t1", "kind": "generate", "submitted_prompt": "SECRET", "payload": {"prompt": "P", "settings": {"k": 1}, "x": 2}})
            self.assertNotIn("submitted_prompt", slim)
            self.assertNotIn("prompt", slim["payload"])
            self.assertNotIn("settings", slim["payload"])
            self.assertEqual(slim["payload"]["x"], 2)

            # Seed 35 tasks where the oldest is active; submit must NOT evict it.
            with jm.lock:
                jm.tasks["active0"] = {"id": "active0", "kind": "x", "status": "running", "payload": {}}
                jm.active["fp0"] = "active0"
                for i in range(34):
                    tid = f"done{i}"
                    jm.tasks[tid] = {"id": tid, "kind": "x", "status": "done", "payload": {}}
                    jm.task_order.append(tid)
                jm.task_order.append("active0")
            with mock.patch.object(jm.pool, "submit"):
                jm.submit("generate", {"k": "new"})
            self.assertIn("active0", jm.tasks)
            jm.shutdown(wait=False)


class PipelineSponsorDissectTests(unittest.TestCase):
    def test_safety_gate_blocks_recent_write(self):
        with tempfile.TemporaryDirectory() as td:
            ep = Path(td) / "视频99-12.22-测试"
            ep.mkdir()
            (ep / "策划方案.md").write_text("fresh", encoding="utf-8")
            with mock.patch("subprocess.run", return_value=mock.Mock(returncode=1, stdout="")):
                with self.assertRaises(pipeline.RecentWriteNeedsConfirm):
                    pipeline._check_safety_before_move(ep, data_root=None, force_recent=False)
                # Explicit force_recent allows when no process locks
                pipeline._check_safety_before_move(ep, data_root=None, force_recent=True)

    def test_read_image_size_png_and_webp_vp8(self):
        with tempfile.TemporaryDirectory() as td:
            png = Path(td) / "a.png"
            webp = Path(td) / "b.webp"
            png.write_bytes(_make_png_bytes(1080, 1440))
            webp.write_bytes(_make_webp_vp8_bytes(720, 1280))
            self.assertEqual(pipeline._read_image_size(png), (1080, 1440))
            self.assertEqual(pipeline._read_image_size(webp), (720, 1280))

    def test_create_episode_without_date_and_rename_on_schedule(self):
        self.assertEqual(pipeline._parse_episode_folder("视频16-纯标题"), (16, "", "纯标题"))
        self.assertEqual(pipeline._parse_episode_folder("视频16-01.02体验"), (16, "", "01.02体验"))
        self.assertEqual(pipeline._parse_episode_folder("视频12-12.26-带日期标题"), (12, "12.26", "带日期标题"))
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td)
            data_root = proj / "自媒体工作台" / "data"
            data_root.mkdir(parents=True)
            (proj / "数据与复盘").mkdir(parents=True)
            created = pipeline.create_episode(data_root, "新测试 标题")
            self.assertEqual(created["folder_name"], "视频01-新测试标题")
            self.assertEqual(created["expected_publish_date"], "")
            ep_dir = proj / "生产中" / "视频01-新测试标题"
            self.assertTrue(ep_dir.is_dir())
            with mock.patch("subprocess.run", return_value=mock.Mock(returncode=1, stdout="")):
                sched_res = pipeline.mark_scheduled_publish(
                    data_root, "producing", created["folder_name"], "2099-03-04 18:30", ["xhs"],
                )
            self.assertEqual(sched_res["folder_name"], "视频01-03.04-新测试标题")
            self.assertTrue((proj / "生产中" / "视频01-03.04-新测试标题").is_dir())

    def test_scheduled_publish_and_auto_archive_due(self):
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td)
            data_root = proj / "自媒体工作台" / "data"
            data_root.mkdir(parents=True)
            (proj / "数据与复盘").mkdir(parents=True)
            ep_future = proj / "生产中" / "视频98-12.26-未来定时"
            ep_future.mkdir(parents=True)
            with mock.patch("subprocess.run", return_value=mock.Mock(returncode=1, stdout="")):
                fut_res = pipeline.mark_scheduled_publish(
                    data_root, "producing", ep_future.name, "2099-12-31 18:30", ["xhs", "dy"],
                )
            ep_future_renamed = proj / "生产中" / "视频98-12.31-未来定时"
            self.assertEqual(fut_res["folder_name"], ep_future_renamed.name)
            self.assertEqual(pipeline.auto_archive_due_episodes(data_root), [])
            self.assertFalse(ep_future.exists())
            self.assertTrue(ep_future_renamed.is_dir())

            ep_due = proj / "生产中" / "视频97-12.25-旧占位标题"
            ep_due.mkdir(parents=True)
            (ep_due / "策划方案.md").write_text("# 策划\n- 发布标题：`最终发布 标题/测试*`\n", encoding="utf-8")
            old_ts = time.time() - 600
            os.utime(ep_due / "策划方案.md", (old_ts, old_ts))
            with mock.patch("subprocess.run", return_value=mock.Mock(returncode=1, stdout="")):
                sched_res = pipeline.mark_scheduled_publish(
                    data_root, "producing", ep_due.name, "2020-01-01 18:30", ["xhs", "dy", "wx", "bili"],
                )
            renamed_ep = proj / "生产中" / "视频97-01.01-最终发布标题测试"
            self.assertEqual(sched_res["folder_name"], renamed_ep.name)
            self.assertFalse(ep_due.exists())
            self.assertTrue(renamed_ep.is_dir())
            os.utime(renamed_ep / ".workbench_status.json", (old_ts, old_ts))
            with mock.patch("subprocess.run", return_value=mock.Mock(returncode=1, stdout="")), \
                 mock.patch.object(pipeline.classifier, "classify_template_ai", return_value={"template": "M2", "reason": "test"}):
                done = pipeline.auto_archive_due_episodes(data_root)
            self.assertEqual(len(done), 1)
            self.assertFalse(renamed_ep.exists())
            self.assertTrue((proj / "已发布" / "视频97-01.01-最终发布标题测试").is_dir())
            self.assertEqual(done[0]["to"], "已发布/视频97-01.01-最终发布标题测试")

    def test_sponsor_report_fields_and_zero_rebate(self):
        dash = {
            "videos": [{
                "id": "视频1",
                "title": "T",
                "publish_date": "2026-12-01",
                "xhs": {"views": 1000, "likes": 10, "trend": {"deltas": {"5": None}}, "portrait": {}},
                "wx": {"plays": 200, "thumb_like": 15, "comments": 3, "social_spread_rate_pct": None},
                "dy": {"plays": 500, "likes": 20, "shares": 7},
                "bili": {"plays": 100, "likes": 5, "favs": 2, "coins": 1},
            }]
        }
        rep = sponsor.build_client_report(dash, "视频1")
        self.assertEqual(rep["total_views"], 1800)
        self.assertEqual(rep["total_interact"], 10 + 15 + 3 + 20 + 7 + 5 + 2 + 1)
        self.assertEqual(rep["bili"]["plays"], 100)
        q = sponsor.calc_pgy_quote(1000, rebate_pct=0)
        self.assertEqual(q["rebate_pct"], 0.0)
        self.assertEqual(q["suggested_quote"], round(1000 / 0.9))

    def test_split_hashtags_and_finalize_prefill_merge(self):
        self.assertEqual(
            pipeline._split_hashtags("#AI提示词 #2026年终总结 #AI提示词 #普通人用AI"),
            ["AI提示词", "2026年终总结", "普通人用AI"],
        )
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td)
            data_root = proj / "自媒体工作台" / "data"
            ep = proj / "生产中" / "视频99-12.26-测试预填"
            ep.mkdir(parents=True)
            data_root.mkdir(parents=True)
            pipeline.finalize_prefill(
                data_root,
                "producing",
                ep.name,
                {"results": [{"platform": "xhs", "label": "小红书", "status": "ok", "reused_tab": True, "account": "示例账号", "message": "已填齐"}]},
            )
            pipeline.finalize_prefill(
                data_root,
                "producing",
                ep.name,
                {"results": [{"platform": "wx", "label": "视频号", "status": "warning", "reused_tab": True, "warnings": ["短标题超16字"], "message": "短标题超16字"}]},
            )
            meta = pipeline._read_status_meta(ep)
            self.assertEqual(meta["prefill_count"], 2)
            self.assertEqual(meta["prefill_platforms"]["xhs"]["status"], "ok")
            self.assertEqual(meta["prefill_platforms"]["wx"]["status"], "warning")

    def test_compute_platform_schedules_jitter_bili_and_dy_clamp(self):
        import datetime
        future = (datetime.datetime.now(library.CST).replace(tzinfo=None) + datetime.timedelta(days=2)).replace(hour=18, minute=30, second=0, microsecond=0)
        base_str = future.strftime("%Y-%m-%d %H:%M")
        res0 = pipeline.compute_platform_schedules(base_str, jitter=0)
        self.assertEqual(res0["xhs"][-5:], "18:32")
        self.assertEqual(res0["dy"][-5:], "18:29")
        self.assertEqual(res0["wx"][-5:], "18:29")
        self.assertEqual(res0["bili"][-5:], "18:25")

        res_j = pipeline.compute_platform_schedules(base_str, jitter=5)
        for pk, val in res_j.items():
            dt = datetime.datetime.strptime(val, "%Y-%m-%d %H:%M")
            diff = (dt - future).total_seconds() / 60
            if pk == "bili":
                self.assertEqual(dt.minute % 5, 0)
                self.assertTrue(-9 <= diff <= 5)
            else:
                self.assertTrue(-5 <= diff <= 5)

        soon = (datetime.datetime.now(library.CST).replace(tzinfo=None) + datetime.timedelta(minutes=40)).strftime("%Y-%m-%d %H:%M")
        res_soon = pipeline.compute_platform_schedules(soon, jitter=0)
        dy_dt = datetime.datetime.strptime(res_soon["dy"], "%Y-%m-%d %H:%M")
        now_naive = datetime.datetime.now(library.CST).replace(tzinfo=None)
        self.assertGreaterEqual((dy_dt - now_naive).total_seconds() / 60, 123)

        res_ov = pipeline.compute_platform_schedules(base_str, jitter=5, platform_schedules={"xhs": future.strftime("%Y-%m-%d 18:34"), "bili": future.strftime("%Y-%m-%d 18:27")})
        self.assertEqual(res_ov["xhs"][-5:], "18:34")
        self.assertEqual(res_ov["bili"][-5:], "18:25")

    def test_prefill_skip_scheduled_protects_completed_platform(self):
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td)
            data_root = proj / "自媒体工作台" / "data"
            ep = proj / "生产中" / "视频99-12.28-跳过测试"
            ep.mkdir(parents=True)
            (ep / "video.mp4").write_bytes(b"fake")
            (ep / "cover.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
            data_root.mkdir(parents=True)
            pipeline._write_status_meta(ep, {
                "stage": "ready",
                "prefill_platforms": {
                    "dy": {"platform": "dy", "label": "抖音", "status": "scheduled", "scheduled_at": "2026-12-28 17:09"},
                },
            })
            res = pipeline.prefill_publish_pages(
                data_root,
                stage="ready",
                folder_name=ep.name,
                title="跳过测试",
                hashtags="#测试",
                platforms=["dy"],
                skip_scheduled=True,
            )
            self.assertEqual(res["status"], "success")
            self.assertTrue(res.get("skipped_scheduled"))
            self.assertEqual(res["results"][0]["platform"], "dy")
            self.assertEqual(res["results"][0]["scheduled_at"], "2026-12-28 17:09")

    def test_dissect_candidate_urls_no_cross_domain_rewrite(self):
        urls = dissect._candidate_video_urls("https://cdn.example.com/v/1.mp4?sig=abc")
        self.assertTrue(all("xhscdn.com" not in u for u in urls))
        self.assertEqual(urls[0], "https://cdn.example.com/v/1.mp4?sig=abc")


class MetricsTests(unittest.TestCase):
    def test_to_float_rejects_nan_inf(self):
        self.assertIsNone(metrics._to_float("nan"))
        self.assertIsNone(metrics._to_float(float("inf")))
        self.assertEqual(metrics._to_float("-3.5", allow_negative=True), -3.5)
        self.assertIsNone(metrics._to_float("-3.5", allow_negative=False))

    def test_extract_daily_net_fans_list_format(self):
        raw = {
            "xhs": {
                "fans_data": {
                    "data": {
                        "fans_stat_num": [{"date": "2026-12-20", "num": 12}, {"date": "2026-12-21", "num": -2}]
                    }
                }
            }
        }
        res = metrics_store.extract_daily_net_fans(raw)
        self.assertIsInstance(res, dict)

    def test_persist_morning_does_not_overwrite_full_and_keeps_negative_delta(self):
        with tempfile.TemporaryDirectory() as td:
            mdir = Path(td)
            raw_full = {"xhs": {"fans": 100}, "dy": {}, "wx": {}, "bili": {}}
            analysis_full = {
                "date": "2026-12-20",
                "collected_at": "2026-12-20T22:10:00+08:00",
                "slot": "evening",
                "mode": "full",
                "account_summary": {"xhs": {"fans": 100}},
                "videos": [],
            }
            metrics_store.persist_daily_run(mdir, analysis_full, raw_snapshot=raw_full)

            # Next day lower followers -> negative delta must NOT be clamped to 0
            raw_day2 = {"xhs": {"fans": 95}, "dy": {}, "wx": {}, "bili": {}}
            analysis_day2 = {
                "date": "2026-12-21",
                "collected_at": "2026-12-21T22:10:00+08:00",
                "slot": "evening",
                "mode": "full",
                "account_summary": {"xhs": {"fans": 95}},
                "videos": [],
            }
            metrics_store.persist_daily_run(mdir, analysis_day2, raw_snapshot=raw_day2)

            # Morning partial for day 1 must not clobber full row
            analysis_am = {
                "date": "2026-12-20",
                "collected_at": "2026-12-20T10:10:00+08:00",
                "slot": "morning",
                "mode": "morning",
                "account_summary": {"xhs": {"fans": 10}},
                "videos": [],
            }
            metrics_store.persist_daily_run(mdir, analysis_am, raw_snapshot={"xhs": {"fans": 10}})

            conn = metrics_store.open_db_ro(mdir / "workbench.db")
            try:
                rows = conn.execute("SELECT date, xhs_fans, delta_fans FROM daily_totals ORDER BY date").fetchall()
            finally:
                conn.close()
            self.assertEqual(rows[0][1], 100)
            self.assertEqual(rows[1][1], 95)
            self.assertEqual(rows[1][2], -5)


class PredictionAndAutoresearchTests(unittest.TestCase):
    def test_fit_target_model_n0_centered_intercept(self):
        pw = {"a": 1.0, "b": 0.4}
        m = prediction.fit_target_model([], ["a", "b"], prior_b0=4.0, prior_w=pw, prior_sigma=0.3, mode="log")
        self.assertAlmostEqual(m["b0"], 4.0 + 0.5 * sum(pw.values()), places=4)

    def test_predict_episode_protects_calibrated_backtest(self):
        with tempfile.TemporaryDirectory() as td:
            data_root = Path(td) / "自媒体工作台" / "data"
            pdir = prediction.pred_dir(data_root)
            (pdir / "model_state.json").write_text(json.dumps({"version": "v1", "platforms": {"xhs": {}}}), encoding="utf-8")
            sentinel = {"video_id": "视频1", "calibrated": True, "mode": "oos_loo_backtest", "sentinel": "keep"}
            (pdir / "predictions.json").write_text(json.dumps({"视频1": sentinel}), encoding="utf-8")
            res = prediction.predict_episode(data_root, "视频1", force=True, use_llm=False, overwrite_backtest=False)
            self.assertEqual(res.get("sentinel"), "keep")

    def test_predict_episode_blocks_trained_video(self):
        with tempfile.TemporaryDirectory() as td:
            data_root = Path(td) / "自媒体工作台" / "data"
            pdir = prediction.pred_dir(data_root)
            (pdir / "model_state.json").write_text(json.dumps({
                "version": "v0.10.3",
                "trained_video_ids": ["视频12"],
                "platforms": {"xhs": {}},
            }), encoding="utf-8")
            sentinel = {"video_id": "视频12", "calibrated": False, "mode": "prospective_locked", "predictions": {"xhs": {}}, "sentinel": "locked"}
            (pdir / "predictions.json").write_text(json.dumps({"视频12": sentinel}), encoding="utf-8")
            res = prediction.predict_episode(data_root, "视频12", force=True, use_llm=False, overwrite_backtest=False)
            self.assertEqual(res.get("sentinel"), "locked")
            (pdir / "predictions.json").write_text("{}", encoding="utf-8")
            with self.assertRaises(ValueError):
                prediction.predict_episode(data_root, "视频12", force=True, use_llm=False, overwrite_backtest=False)

    def test_compact_metrics_summary_preserves_counts(self):
        ms = {
            "loo_loss": 0.55,
            "wf_loss": 0.61,
            "calibrated_xhs_count": 11,
            "mature_video_count": 12,
            "rounds_count": 12,
            "incremental_from": "v0.10.2",
            "loo_cv": {"by_platform": {"xhs": {"n": 11}}, "sub_metrics": {"xhs": {}}},
            "walk_forward": {"by_platform": {"xhs": {"n": 11}}, "sub_metrics": {"xhs": {}}},
        }
        compact = prediction._compact_metrics_summary(ms)
        self.assertEqual(compact["mature_video_count"], 12)
        self.assertEqual(compact["rounds_count"], 12)
        self.assertEqual(compact["calibrated_xhs_count"], 11)
        self.assertEqual(compact["incremental_from"], "v0.10.2")
        self.assertNotIn("sub_metrics", compact["loo_cv"])
        self.assertNotIn("sub_metrics", compact["walk_forward"])

    def test_incremental_training_recomputes_eval_and_report(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            data_root = ws / "数据"
            data_root.mkdir(parents=True)
            db_path = data_root / "workbench.db"
            conn = sqlite3.connect(str(db_path))
            conn.execute(
                "CREATE TABLE video_daily_metrics ("
                "video_id TEXT, platform TEXT, date TEXT, age_hours REAL, "
                "views REAL, likes REAL, favs REAL, comments REAL, shares REAL, net_fans REAL, "
                "ctr_pct REAL, exit2s_pct REAL, finish5s_pct REAL, exit3s_pct REAL, "
                "social_spread_pct REAL, completion_rate_pct REAL, purity_grade TEXT, metrics_json TEXT)"
            )
            feats = {}
            for i in range(1, 5):
                vid = f"视频{i}"
                feats[vid] = {"features": {k: round(0.3 + 0.1 * i, 2) for k in prediction.FEATURE_NAMES}, "source": "llm_content_only"}
                conn.execute(
                    "INSERT INTO video_daily_metrics VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (vid, "xhs", f"2026-12-0{i}", 75.0, 500 + i * 200, 10 + i * 5, 15 + i * 4, 2, 1, i, 4.0, 45.0, 25.0, None, None, None, "", json.dumps({"interaction_rate_pct": 5.0})),
                )
            conn.commit()
            conn.close()

            pdir = prediction.pred_dir(data_root)
            (pdir / "features.json").write_text(json.dumps(feats), encoding="utf-8")
            prev_model = prediction.fit_full_model(
                [(f"视频{i}", feats[f"视频{i}"]["features"], {"xhs": {"mature_72h": True, "h72": {"views": 500 + i * 200}}}) for i in range(1, 4)],
                prediction.FEATURE_SUBSETS["visual_core_7"], 1.8, "v0_general", version="v0.4.0",
            )
            prev_model["selected_subset"] = "visual_core_7"
            prev_model["metrics_summary"] = {"loo_cv": {"by_platform": {"xhs": {"n": 2}}}, "mature_video_count": 2, "rounds_count": 2}
            (pdir / "model_state.json").write_text(json.dumps(prev_model), encoding="utf-8")
            (pdir / "training_report.json").write_text(json.dumps({
                "generated_at": "2026-12-01T00:00:00+08:00",
                "model_version": "v0.4.0",
                "winner": {"subset": "visual_core_7"},
                "rounds": [{"round": "R1", "verdict": "KEEP"}, {"round": "R2", "verdict": "DISCARD"}],
            }), encoding="utf-8")
            locked = {"视频4": {"video_id": "视频4", "mode": "prospective_locked", "calibrated": False, "sentinel": "keep"}}
            (pdir / "predictions.json").write_text(json.dumps(locked), encoding="utf-8")

            res = prediction.run_incremental_training(data_root)
            mdl = res["model"]
            self.assertEqual(mdl["version"], "v0.4.1")
            self.assertEqual(mdl["metrics_summary"]["mature_video_count"], 4)
            self.assertEqual(mdl["metrics_summary"]["rounds_count"], 2)
            self.assertEqual(mdl["metrics_summary"]["loo_cv"]["by_platform"]["xhs"]["n"], 4)
            self.assertEqual(mdl["metrics_summary"]["walk_forward"]["by_platform"]["xhs"]["n"], 4)
            rep = json.loads((pdir / "training_report.json").read_text(encoding="utf-8"))
            self.assertEqual(rep["model_version"], "v0.4.1")
            self.assertEqual(rep["rounds_generated_at"], "2026-12-01T00:00:00+08:00")
            self.assertEqual(len(rep["rounds"]), 2)
            self.assertEqual(rep["loo_cv"]["metrics"]["by_platform"]["xhs"]["n"], 4)
            preds_after = json.loads((pdir / "predictions.json").read_text(encoding="utf-8"))
            self.assertEqual(preds_after["视频4"]["sentinel"], "keep")

    def test_extract_episode_features_records_semantic_error(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            data_root = ws / "数据"
            data_root.mkdir(parents=True)
            ep_dir = ws / "生产中" / "视频99-12.30-测试"
            ep_dir.mkdir(parents=True)
            (ep_dir / "口播稿.md").write_text("# 标题\n测试口播", encoding="utf-8")
            with mock.patch.object(prediction.engines, "run", side_effect=ValueError("401 Authentication required")):
                fdoc = prediction.extract_episode_features(data_root, "视频99", use_llm=True, builder="codebuddy")
            self.assertEqual(fdoc["source"], "heuristic_physical")
            self.assertIn("401", fdoc.get("semantic_error", ""))

    def test_extract_episode_features_syncs_service_sink(self):
        from unittest import mock
        events = []
        sink = lambda name, info: events.append((name, info))
        ok_resp = {k: 0.7 for k in (
            "topic_specificity", "hook_strength_3s", "talking_head_dynamic",
            "save_value_density", "share_trigger_score", "cover_thumb_stop",
            "title_hook_clarity", "tech_crowd_purity", "has_cta_or_loop",
        )}
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            data_root = ws / "数据"
            data_root.mkdir(parents=True)
            ep_dir = ws / "生产中" / "视频99-12.30-测试"
            ep_dir.mkdir(parents=True)
            (ep_dir / "口播稿.md").write_text("# 标题\n测试口播", encoding="utf-8")
            with mock.patch.object(prediction.engines, "run", return_value=ok_resp):
                fdoc = prediction.extract_episode_features(data_root, "视频99", use_llm=True, builder="codebuddy", service_sink=sink)
            self.assertEqual(fdoc["source"], "llm_content_only")
            self.assertEqual(events[-1][0], "ai:connection")
            self.assertEqual(events[-1][1]["status"], "success")
            with mock.patch.object(prediction.engines, "run", side_effect=ValueError("401 Authentication required")):
                prediction.extract_episode_features(data_root, "视频99", use_llm=True, builder="codebuddy", service_sink=sink)
            self.assertEqual(events[-1][1]["status"], "failed")

    def test_full_training_preserves_prospective_locked_for_mature(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            data_root = ws / "数据"
            data_root.mkdir(parents=True)
            conn = sqlite3.connect(str(data_root / "workbench.db"))
            conn.execute(
                "CREATE TABLE video_daily_metrics ("
                "video_id TEXT, platform TEXT, date TEXT, age_hours REAL, "
                "views REAL, likes REAL, favs REAL, comments REAL, shares REAL, net_fans REAL, "
                "ctr_pct REAL, exit2s_pct REAL, finish5s_pct REAL, exit3s_pct REAL, "
                "social_spread_pct REAL, completion_rate_pct REAL, purity_grade TEXT, metrics_json TEXT)"
            )
            feats = {}
            for i in range(1, 5):
                vid = f"视频{i}"
                feats[vid] = {"features": {k: round(0.2 + 0.15 * i, 2) for k in prediction.FEATURE_NAMES}, "source": "llm_content_only"}
                conn.execute(
                    "INSERT INTO video_daily_metrics VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (vid, "xhs", f"2026-12-0{i}", 75.0, 500 + i * 200, 10 + i * 5, 15 + i * 4, 2, 1, i, 4.0, 45.0, 25.0, None, None, None, "", json.dumps({"interaction_rate_pct": 5.0})),
                )
            conn.commit()
            conn.close()
            pdir = prediction.pred_dir(data_root)
            (pdir / "features.json").write_text(json.dumps(feats), encoding="utf-8")
            sentinel_preds = {"xhs": {"views": {"p20": 100, "p50": 200, "p80": 300}}}
            (pdir / "predictions.json").write_text(json.dumps({
                "视频4": {
                    "video_id": "视频4",
                    "mode": "prospective_locked",
                    "model_version": "v0.10.2",
                    "locked_at": "2026-12-20T10:00:00+08:00",
                    "feature_source": "llm_content_only",
                    "predictions": sentinel_preds,
                    "calibrated": False,
                }
            }), encoding="utf-8")
            res = prediction.run_full_training_experiment(data_root, bump_version=False, refresh_prospective=True)
            preds_after = res["predictions"]
            self.assertEqual(preds_after["视频1"]["mode"], "oos_loo_backtest")
            self.assertEqual(preds_after["视频4"]["mode"], "prospective_locked")
            self.assertEqual(preds_after["视频4"]["model_version"], "v0.10.2")
            self.assertEqual(preds_after["视频4"]["predictions"], sentinel_preds)

    def test_should_probe_ai_intervals(self):
        import server as srv
        import datetime as dt
        now_ts = dt.datetime(2026, 12, 30, 10, 0, 0, tzinfo=dt.timezone.utc).timestamp()
        self.assertTrue(srv._should_probe_ai(None, now_ts))
        fresh_ok = {"status": "success", "checked_at": "2026-12-30T09:45:00+00:00"}
        stale_ok = {"status": "success", "checked_at": "2026-12-30T09:20:00+00:00"}
        fresh_fail = {"status": "failed", "checked_at": "2026-12-30T09:59:00+00:00"}
        stale_fail = {"status": "failed", "checked_at": "2026-12-30T09:57:00+00:00"}
        self.assertFalse(srv._should_probe_ai(fresh_ok, now_ts))
        self.assertTrue(srv._should_probe_ai(stale_ok, now_ts))
        self.assertFalse(srv._should_probe_ai(fresh_fail, now_ts))
        self.assertTrue(srv._should_probe_ai(stale_fail, now_ts))

    def test_autoresearch_handles_null_delta_5(self):
        dash = {
            "account_summary": {"xhs": {"home_views_7d": "1,200"}},
            "videos": [{"id": "视频1", "title": "T", "xhs": {"trend": {"deltas": {"5": None}}, "portrait": {"grade": "高纯"}}}],
        }
        r = autoresearch.compute_ratchet(dash)
        self.assertIsInstance(r, dict)


class LiveReadOnlyServerTests(unittest.TestCase):
    """Read-only verification against the isolated in-process server (no mutation to live data/)."""

    @classmethod
    def setUpClass(cls):
        cls.td = tempfile.TemporaryDirectory()
        cls.root = Path(cls.td.name) / "自媒体工作台" / "data"
        cls.root.mkdir(parents=True)
        store_mod.initialize(cls.root)
        env = dict(os.environ)
        env.pop("PYTHONPATH", None)
        env["WORKBENCH_DISABLE_AI_PROBE"] = "1"
        cls.proc = subprocess.Popen(
            [sys.executable, str(APP_DIR / "server.py"), "--root", str(cls.root), "--port", "0"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        line = cls.proc.stdout.readline()
        if not line:
            err = cls.proc.stderr.read()
            cls.proc.kill()
            raise RuntimeError(f"server failed to start: {err}")
        info = json.loads(line)
        cls.port = int(info["url"].rsplit(":", 1)[1])

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        try:
            cls.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            cls.proc.kill()
            cls.proc.wait(timeout=5)
        finally:
            if cls.proc.stdout:
                cls.proc.stdout.close()
            if cls.proc.stderr:
                cls.proc.stderr.close()
        cls.td.cleanup()

    def _req(self, method: str, path: str, headers=None, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            resp = conn.getresponse()
            data = resp.read()
            return resp.status, dict(resp.getheaders()), data
        finally:
            conn.close()

    def test_security_head_gzip_etag_and_traversal(self):
        st, hdr, raw = self._req("GET", "/api/health")
        self.assertEqual(st, 200)
        self.assertLess(len(raw), 200)

        st_h, hdr_h, raw_h = self._req("HEAD", "/api/health")
        self.assertEqual(st_h, 200)
        self.assertEqual(raw_h, b"")

        # Bad Host header rejected on POST
        st_bad, _, _ = self._req("POST", "/api/config", headers={"Host": "evil.example", "Content-Type": "application/json"}, body=b"{}")
        self.assertEqual(st_bad, 403)

        # Missing token rejected on POST
        st_tok, _, _ = self._req("POST", "/api/config", headers={"Content-Type": "application/json"}, body=b"{}")
        self.assertEqual(st_tok, 403)

        # Path traversal blocked
        st_tr, _, _ = self._req("GET", "/icons/../app.js")
        self.assertEqual(st_tr, 404)

        # gzip + ETag / 304 on /app.js
        st_js, hdr_js, gz_js = self._req("GET", "/app.js", headers={"Accept-Encoding": "gzip"})
        self.assertEqual(st_js, 200)
        self.assertEqual(hdr_js.get("Content-Encoding"), "gzip")
        self.assertGreater(len(gzip.decompress(gz_js)), len(gz_js))
        etag = hdr_js.get("ETag")
        self.assertTrue(etag)
        st_304, _, b_304 = self._req("GET", "/app.js", headers={"Accept-Encoding": "gzip", "If-None-Match": etag})
        self.assertEqual(st_304, 304)
        self.assertEqual(b_304, b"")

        # /api/state compact & /api/prediction endpoints
        st_s, _, raw_s = self._req("GET", "/api/state")
        self.assertEqual(st_s, 200)
        state = json.loads(raw_s.decode("utf-8"))
        for k in ("config", "creators", "materials", "topics", "dashboard", "pipeline", "prediction", "metrics_briefings"):
            self.assertIn(k, state)
        self.assertEqual(self._req("GET", "/api/prediction")[0], 200)
        self.assertEqual(self._req("GET", "/api/prediction?full=1")[0], 200)
        self.assertEqual(self._req("GET", "/api/briefings")[0], 200)

    def test_douyin_material_and_creator_ingest(self):
        from app import store

        with tempfile.TemporaryDirectory() as tmp:
            store.initialize(tmp)
            st = store.Store(tmp)

            # Douyin material with numeric aweme_id succeeds and gets dy: prefix + english platform enum
            dy_mat = st.material(
                {
                    "platform": "douyin",
                    "note_id": "7456123456789012345",
                    "url": "https://www.douyin.com/video/7456123456789012345",
                    "title": "抖音视频测试",
                    "author": "同昵称作者",
                    "metrics": {"likes": 120, "saves": 30, "comments": 5},
                }
            )
            self.assertEqual(dy_mat["id"], "dy:7456123456789012345")
            self.assertEqual(dy_mat["platform"], "douyin")

            # Structured KV import accepts Douyin aliases
            parsed = store.parse_structured_notes(
                "作品ID：7456123456789012399\n"
                "作品链接：https://www.douyin.com/video/7456123456789012399\n"
                "作品标题：KV抖音测试\n"
                "作品内容：正文第一行 #AI工具\n"
                "作者昵称：抖音达人\n"
                "点赞量：88\n"
            )
            self.assertEqual(len(parsed), 1)
            self.assertEqual(parsed[0]["id"], "dy:7456123456789012399")
            self.assertEqual(parsed[0]["platform"], "douyin")

            # Creator import isolates Douyin and XHS creators with the same name and skips pgy_url for Douyin
            res_dy = st.import_structured_creator(
                "作者sec_uid：MS4wLjABAAAAdy001\n"
                "抖音号：dy_001\n"
                "作者昵称：同昵称作者\n"
                "作者链接：https://www.douyin.com/user/MS4wLjABAAAAdy001\n"
                "获赞：5555\n"
            )
            self.assertEqual(res_dy["added"], 1)
            self.assertEqual(res_dy["items"][0]["id"], "dy_creator:MS4wLjABAAAAdy001")
            self.assertEqual(res_dy["items"][0]["platform"], "douyin")
            self.assertNotIn("pgy_url", res_dy["items"][0])

            res_xhs = st.import_structured_creator(
                "博主ID：5e539a000000000001008331\n"
                "小红书号：xhs_001\n"
                "博主昵称：同昵称作者\n"
                "主页链接：https://www.xiaohongshu.com/user/profile/5e539a000000000001008331\n"
            )
            self.assertEqual(res_xhs["added"], 1)
            self.assertEqual(res_xhs["items"][0]["platform"], "xiaohongshu")
            self.assertEqual(len(st._read_table("creators")), 2)

            # Invalid XHS note_id still fails fast
            with self.assertRaises(ValueError):
                st.material({"note_id": "not-valid-id", "url": "https://www.xiaohongshu.com/explore/bad"})


class GetNoteCleanupTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)
        store_mod.initialize(self.root)
        self.store = Store(self.root)

    def tearDown(self):
        self.store.close()
        self.td.cleanup()

    def test_collect_deletes_created_note_and_clears_getnote_id(self):
        url = "https://www.xiaohongshu.com/explore/671234567890abcdef123456"
        calls = []

        def fake_cli_json(args, timeout=45):
            calls.append(list(args))
            if args[0] == "save":
                return {"success": True, "data": {"note": {"note_id": "900100200300400500", "title": "测试视频"}}}
            if args[0] == "note" and args[1] != "delete":
                return {"success": True, "data": {"note": {"note_id": "900100200300400500", "title": "测试视频", "content": "摘要", "web_page": {"url": url, "content": "这里是完整口播逐字稿内容"}}}}
            if args[:2] == ["note", "delete"]:
                return {"success": True, "data": {}}
            raise AssertionError(f"unexpected cli call: {args}")

        with mock.patch.object(providers, "cli_json", side_effect=fake_cli_json), \
             mock.patch.object(providers, "_GETNOTE_IDEMPOTENCY_SUPPORTED", False):
            res = providers.collect(self.store, url, provider="auto", max_calls=0)

        self.assertTrue(res["operation_success"])
        self.assertTrue(res["has_original_content"])
        self.assertEqual(res["provider_checks"]["getnote"]["cleanup"], {"deleted": True, "note_id": "900100200300400500"})
        self.assertIn(["note", "delete", "900100200300400500", "--yes"], calls)
        saved = self.store.get("materials", res["id"])
        self.assertTrue(saved.get("getnote_deleted"))
        self.assertNotIn("getnote_id", saved)
        self.assertEqual(saved.get("deleted_getnote_id"), "900100200300400500")
        self.assertIn("完整口播逐字稿", saved.get("source_content", ""))

    def test_collect_deletes_created_note_even_when_empty(self):
        url = "https://www.xiaohongshu.com/explore/671234567890abcdef123457"
        calls = []

        def fake_cli_json(args, timeout=45):
            calls.append(list(args))
            if args[0] == "save":
                return {"success": True, "data": {"note": {"note_id": "900100200300400501", "title": "空内容", "content": "只有摘要", "web_page": {"url": url, "content": ""}}}}
            if args[:2] == ["note", "delete"]:
                return {"success": True, "data": {}}
            raise AssertionError(f"unexpected cli call: {args}")

        with mock.patch.object(providers, "cli_json", side_effect=fake_cli_json), \
             mock.patch.object(providers, "_GETNOTE_IDEMPOTENCY_SUPPORTED", False):
            res = providers.collect(self.store, url, provider="auto", max_calls=0)

        self.assertEqual(res["provider_checks"]["getnote"]["cleanup"], {"deleted": True, "note_id": "900100200300400501"})
        self.assertIn(["note", "delete", "900100200300400501", "--yes"], calls)

    def test_collect_skips_delete_for_existing_getnote_id(self):
        url = "https://www.xiaohongshu.com/explore/671234567890abcdef123458"
        calls = []

        def fake_cli_json(args, timeout=45):
            calls.append(list(args))
            if args[0] == "note" and args[1] != "delete":
                return {"success": True, "data": {"note": {"note_id": "900100200300400502", "title": "已有笔记", "web_page": {"url": url, "content": "已有原文"}}}}
            raise AssertionError(f"should not delete existing note: {args}")

        with mock.patch.object(providers, "cli_json", side_effect=fake_cli_json):
            res = providers.collect(self.store, url, provider="auto", existing_getnote_id="900100200300400502", max_calls=0)

        self.assertTrue(res["operation_success"])
        self.assertNotIn("cleanup", res["provider_checks"]["getnote"])

    def test_collect_keeps_transcript_and_id_when_delete_fails(self):
        url = "https://www.xiaohongshu.com/explore/671234567890abcdef123459"

        def fake_cli_json(args, timeout=45):
            if args[0] == "save":
                return {"success": True, "data": {"note": {"note_id": "900100200300400503", "title": "删除失败", "web_page": {"url": url, "content": "保留原文内容"}}}}
            if args[:2] == ["note", "delete"]:
                raise providers.ProviderError("getnote_failed：网络抖动")
            raise AssertionError(f"unexpected cli call: {args}")

        with mock.patch.object(providers, "cli_json", side_effect=fake_cli_json), \
             mock.patch.object(providers, "_GETNOTE_IDEMPOTENCY_SUPPORTED", False):
            res = providers.collect(self.store, url, provider="auto", max_calls=0)

        self.assertTrue(res["has_original_content"])
        self.assertFalse(res["provider_checks"]["getnote"]["cleanup"]["deleted"])
        self.assertTrue(any("getnote_cleanup_failed" in x for x in res["issues"]))
        saved = self.store.get("materials", res["id"])
        self.assertEqual(saved.get("getnote_id"), "900100200300400503")
        self.assertFalse(saved.get("getnote_deleted"))

    def test_public_pretrain_deletes_note_after_sampling(self):
        pdir = prediction.pred_dir(self.root)
        pdir.mkdir(parents=True, exist_ok=True)
        feat_path = pdir / "public_features.json"
        feat_path.write_text(json.dumps({
            "BM-001": {
                "ref_code": "BM-001",
                "url": "https://www.xiaohongshu.com/explore/671234567890abcdef123460",
                "physical": {"duration_sec": 30},
                "metrics_public": {"likes": 100},
                "transcript_status": "not_requested",
                "transcript": "",
            }
        }, ensure_ascii=False), encoding="utf-8")

        deleted_ids = []

        def fake_run(cmd, capture_output=True, text=True, timeout=65):
            if cmd[:2] == ["getnote", "save"]:
                return subprocess.CompletedProcess(
                    cmd, 0,
                    stdout=json.dumps({"success": True, "data": {"note": {"note_id": "900100200300400504", "original_text": "这是一段足够长的测试逐字稿内容超过二十个字符"}}}),
                    stderr="",
                )
            raise AssertionError(f"unexpected subprocess call: {cmd}")

        def fake_delete(nid, timeout=30):
            deleted_ids.append(nid)
            return True, ""

        with mock.patch.object(public_pretrain.subprocess, "run", side_effect=fake_run), \
             mock.patch.object(public_pretrain.providers, "delete_getnote", side_effect=fake_delete), \
             mock.patch.object(public_pretrain.time, "sleep"):
            res = public_pretrain.sample_getnote_transcripts(self.root, n_samples=1)

        self.assertEqual(res["ok"], 1)
        self.assertEqual(deleted_ids, ["900100200300400504"])
        updated = json.loads(feat_path.read_text(encoding="utf-8"))
        self.assertTrue(updated["BM-001"]["getnote_deleted"])
        self.assertEqual(updated["BM-001"]["transcript_status"], "ok")

    def test_finalize_prefill_protects_scheduled_unless_force_replace(self):
        proj = metrics.project_dir(self.root)
        ep_dir = proj / "生产中" / "视频20-测试保护定时"
        ep_dir.mkdir(parents=True, exist_ok=True)
        (ep_dir / ".workbench_status.json").write_text(json.dumps({
            "stage": "ready",
            "scheduled_publish_at": "2026-12-30T16:08:00+08:00",
            "scheduled_platforms": ["dy"],
            "prefill_platforms": {
                "dy": {
                    "platform": "dy",
                    "label": "抖音",
                    "status": "scheduled",
                    "scheduled_at": "2026-12-30 16:08",
                    "warnings": [],
                    "message": "已定时",
                },
            },
        }, ensure_ascii=False), encoding="utf-8")

        # Non-force retry failure MUST NOT wipe existing scheduled record
        out1 = pipeline.finalize_prefill(
            self.root,
            "ready",
            ep_dir.name,
            {"results": [{"platform": "dy", "label": "抖音", "status": "error", "message": "页面超时"}]},
            force_replace=False,
        )
        ep_dir_after = proj / "生产中" / out1["folder_name"]
        saved = json.loads((ep_dir_after / ".workbench_status.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["prefill_platforms"]["dy"]["status"], "scheduled")
        self.assertEqual(saved["prefill_platforms"]["dy"]["scheduled_at"], "2026-12-30 16:08")
        self.assertIn("页面超时", saved["prefill_platforms"]["dy"].get("last_retry_note", ""))

        # Explicit force_replace=True allows updating status
        out2 = pipeline.finalize_prefill(
            self.root,
            "ready",
            ep_dir_after.name,
            {"results": [{"platform": "dy", "label": "抖音", "status": "warning", "message": "重新核对中"}]},
            force_replace=True,
        )
        saved2 = json.loads((proj / "生产中" / out2["folder_name"] / ".workbench_status.json").read_text(encoding="utf-8"))
        self.assertEqual(saved2["prefill_platforms"]["dy"]["status"], "warning")

    def test_publish_prefill_job_uses_renamed_folder_for_finalize(self):
        mgr = jobs.Jobs(self.root)
        task = {
            "id": "t-rename",
            "payload": {
                "stage": "producing",
                "folder_name": "视频21-旧名",
                "title": "测试标题",
                "platforms": ["xhs"],
                "force_replace": False,
            },
        }
        fake_res = {
            "status": "success",
            "folder": "视频21-12.30-新名",
            "platforms": [],
            "results": [{"platform": "xhs", "label": "小红书", "status": "scheduled", "scheduled_at": "2026-12-30 16:03"}],
        }
        with mock.patch.object(pipeline, "prefill_publish_pages", return_value=fake_res), \
             mock.patch.object(pipeline, "finalize_prefill", return_value={"folder_name": "视频21-12.30-新名"}) as m_fin:
            out = mgr.publish_prefill(self.store, task)
        self.assertEqual(m_fin.call_args.args[2], "视频21-12.30-新名")
        self.assertEqual(m_fin.call_args.kwargs.get("force_replace"), False)
        self.assertEqual(out["finalize"]["folder_name"], "视频21-12.30-新名")

    def test_prefill_dedup_skips_found_and_downgrades_auto_submit_on_error(self):
        proj = metrics.project_dir(self.root)
        ep_dir = proj / "生产中" / "视频22-查重护栏"
        ep_dir.mkdir(parents=True, exist_ok=True)
        (ep_dir / "demo.mp4").write_bytes(b"mp4")
        (ep_dir / "封面-3x4.png").write_bytes(_make_png_bytes(300, 400))

        # 1) Found but unconfirmed scheduled -> MUST skip upload (no subprocess spawn) & mark warning
        fake_ver = {
            "folder_name": ep_dir.name,
            "results": [{"platform": "xhs", "label": "小红书", "found": True, "status": "warning", "scheduled_at": "", "message": "后台已有作品未确认定时"}],
        }
        with mock.patch.object(pipeline.paths, "find_bin", return_value="/usr/bin/true"), \
             mock.patch.object(pipeline, "_check_safety_before_move", return_value=None), \
             mock.patch.object(pipeline, "verify_scheduled_platforms", return_value=fake_ver), \
             mock.patch.object(pipeline.subprocess, "Popen") as m_popen:
            res = pipeline.prefill_publish_pages(
                self.root, stage="producing", folder_name=ep_dir.name,
                title="查重护栏测试", hashtags="#AI", platforms=["xhs"],
                auto_submit=True, skip_scheduled=True, force=True,
            )
        m_popen.assert_not_called()
        self.assertEqual(res["status"], "partial")
        self.assertEqual(res["results"][0]["status"], "warning")

        # 2) Dedup raises -> auto_submit MUST be downgraded to False & warning attached
        captured_src = []
        class _FakeProc:
            returncode = 0
            def __init__(self, *a, **kw):
                self._buf = []
                self.stdin = mock.Mock(write=lambda s: captured_src.append(s), close=lambda: None)
                self.stdout = mock.Mock(read=lambda: 'PREFILL_RESULT:{"results":[{"platform":"xhs","label":"小红书","status":"ok","message":"已填齐","warnings":[]}]}\n', close=lambda: None)
                self.stderr = mock.Mock(read=lambda: "", close=lambda: None)
            def poll(self): return 0

        with mock.patch.object(pipeline.paths, "find_bin", return_value="/usr/bin/true"), \
             mock.patch.object(pipeline, "_check_safety_before_move", return_value=None), \
             mock.patch.object(pipeline, "verify_scheduled_platforms", side_effect=RuntimeError("boom")), \
             mock.patch.object(pipeline.subprocess, "Popen", side_effect=_FakeProc):
            res2 = pipeline.prefill_publish_pages(
                self.root, stage="producing", folder_name=ep_dir.name,
                title="查重护栏测试", hashtags="#AI", platforms=["xhs"],
                auto_submit=True, skip_scheduled=True, force=True,
            )
        self.assertTrue(captured_src and '"autoSubmit": false' in captured_src[0])
        self.assertIn("boom", res2["dedup_error"])
        self.assertEqual(res2["results"][0]["status"], "warning")
        self.assertTrue(any("前置查重异常" in w for w in res2["results"][0]["warnings"]))


class DissectAndTranscribeTests(unittest.TestCase):
    def test_build_benchmark_item_sets_dissected_flag(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cache = root / "cache"
            cache.mkdir()
            mp4 = root / "demo.mp4"
            mp4.write_bytes(b"\x00" * 64)
            item_raw = dissect._build_benchmark_item(
                mp4, cache, scope="topic", episode="选题待立项", stage="topic",
                author="测试", date_str="2026-12-30", title="测试片",
            )
            self.assertFalse(item_raw["dissected"])
            key = item_raw["id"]
            (cache / f"hook_{key}.mp4").write_bytes(b"\x00" * 32)
            (cache / f"meta_{key}.json").write_text(json.dumps({
                "width": 1080, "height": 1920,
                "frames": [{"index": 0, "sec": 0.2, "tag": "0.2s 首帧钩子", "url": f"/api/cache/frames_{key}/f00.jpg"}],
            }), encoding="utf-8")
            item_cut = dissect._build_benchmark_item(
                mp4, cache, scope="topic", episode="选题待立项", stage="topic",
                author="测试", date_str="2026-12-30", title="测试片",
            )
            self.assertTrue(item_cut["dissected"])
            self.assertTrue(item_cut["has_hook_clip"])

    def test_split_oral_sentences_breaks_wall_of_text(self):
        dense = "每天一分钟学习一个AI小知识。今天我们来讲到底如何开始使用AI智能体！首先你需要一台电脑，下载一个AI软件。"
        segs = transcribe.split_oral_sentences(dense)
        self.assertGreaterEqual(len(segs), 3)
        self.assertTrue(segs[0]["text"].startswith("每天一分钟"))
        self.assertIsNone(segs[0]["start"])

    def test_dissect_report_blocks_missing_transcript(self):
        with tempfile.TemporaryDirectory() as td:
            data_root = Path(td) / "数据"
            data_root.mkdir()
            store_mod.initialize(data_root, builder="none")
            st = Store(data_root)
            try:
                m = st.material({"url": "https://www.xiaohongshu.com/explore/abc123def456abc123def456", "title": "测试视频"})
                tp, _ = st.simple_topic("测试选题", [m["id"]], "material")
                mgr = jobs.Jobs(data_root)
                task = {"id": "task:test", "kind": "dissect_report", "payload": {"topic_id": tp["id"], "builder": "none"}}
                with self.assertRaises(ValueError) as ctx:
                    mgr.dissect_report(st, task)
                self.assertIn("逐字稿", str(ctx.exception))
            finally:
                st.close()

    def test_whisper_model_path_prefers_env_and_configured(self):
        with tempfile.TemporaryDirectory() as td:
            env_dir = Path(td) / "env-whisper"
            cfg_dir = Path(td) / "cfg-whisper"
            env_dir.mkdir()
            cfg_dir.mkdir()
            (env_dir / "model.bin").write_bytes(b"1")
            (cfg_dir / "model.bin").write_bytes(b"1")
            with mock.patch.dict(os.environ, {"WORKBENCH_WHISPER_MODEL": str(env_dir)}):
                self.assertEqual(transcribe.paths.whisper_model_path(configured=str(cfg_dir)), env_dir.resolve())
            with mock.patch.dict(os.environ, {"WORKBENCH_WHISPER_MODEL": ""}):
                self.assertEqual(transcribe.paths.whisper_model_path(configured=str(cfg_dir)), cfg_dir.resolve())

    def test_load_dissect_prompt_reads_skill_template(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            data_root = ws / "数据"
            tpl_dir = ws / "skills" / "拆爆款" / "references"
            data_root.mkdir(parents=True)
            tpl_dir.mkdir(parents=True)
            (tpl_dir / "校对与分析模板.md").write_text(
                "<!-- PROOFREAD_PROMPT_START -->\n测试校对模板\n<!-- PROOFREAD_PROMPT_END -->\n"
                "<!-- ANALYSIS_PROMPT_START -->\n测试分析模板\n<!-- ANALYSIS_PROMPT_END -->\n",
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {"WORKBENCH_DISSECT_PROMPTS": ""}):
                transcribe.paths.set_workspace(None)
                self.assertEqual(transcribe.paths.load_dissect_prompt("PROOFREAD_PROMPT", data_root), "测试校对模板")
                self.assertEqual(transcribe.paths.load_dissect_prompt("ANALYSIS_PROMPT", data_root), "测试分析模板")

    def test_dissect_pipeline_skips_completed_steps(self):
        with tempfile.TemporaryDirectory() as td:
            data_root = Path(td) / "数据"
            data_root.mkdir()
            store_mod.initialize(data_root, builder="none")
            st = Store(data_root)
            try:
                m = st.material({
                    "url": "https://www.xiaohongshu.com/explore/abc123def456abc123def457",
                    "title": "已完成视频",
                    "source_content": "第一句。\n第二句。",
                    "transcript_proofread_at": "2026-12-30T12:00:00+00:00",
                })
                tp, _ = st.simple_topic("已完成选题", [m["id"]], "material")
                st.decide(tp["id"], {"dissect_report": {
                    "hook_quote": "第一句。", "hook_type": "直接开头",
                    "structure_segments": [{"span": "0-3s", "part": "开场", "detail": "抛主题"}],
                    "copyable_lines": ["第一句。"], "has_transcript": True,
                }})
                mgr = jobs.Jobs(data_root)
                with mock.patch.object(mgr, "extract", side_effect=AssertionError("should skip extract")), \
                     mock.patch.object(mgr, "dissect_report", side_effect=AssertionError("should skip analysis")):
                    res = mgr.dissect_pipeline(st, {"id": "task:p", "kind": "dissect_pipeline", "payload": {"topic_id": tp["id"], "builder": "none"}})
                self.assertEqual(res["status"], "success")
                self.assertTrue(res["has_transcript"])
            finally:
                st.close()

    def test_recent_tasks_always_includes_active(self):
        with tempfile.TemporaryDirectory() as td:
            mgr = jobs.Jobs(Path(td))
            with mgr.lock:
                mgr.tasks["active:1"] = {"id": "active:1", "kind": "dissect_pipeline", "status": "running", "progress": "拆解中", "progress_pct": 48, "payload": {"topic_id": "t1"}}
                mgr.active["fp-active"] = "active:1"
                mgr.task_order.append("active:1")
                for i in range(25):
                    tid = f"done:{i}"
                    mgr.tasks[tid] = {"id": tid, "kind": "extract", "status": "success", "progress": "已完成", "payload": {}}
                    mgr.task_order.insert(0, tid)
            rows = mgr.recent_tasks(limit=20)
            self.assertEqual(rows[0]["id"], "active:1")
            self.assertEqual(rows[0]["progress_pct"], 48)


if __name__ == "__main__":
    unittest.main(verbosity=2)
