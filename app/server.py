import argparse
import datetime
import fcntl
import gzip
import hashlib
import hmac
import json
import mimetypes
import os
import re
import secrets
import sys
import tempfile
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse
from urllib.request import Request, urlopen

import autoresearch
import classifier
import dissect
import engines
import metrics
import paths
import pipeline
import prediction
import sponsor
from jobs import Jobs
from library import VERSION, atomic_json, is_relative_to, now, original_title, share_url
from store import DEFAULT_PROMPT, Store


def _load_history_series(project_dir: Path, days: int = 30) -> list:
    return metrics.load_history_series(metrics.metrics_dir(project_dir), days=days)


_EVENT_LOG_LOCK = threading.Lock()


def _log_http_event(log_file: Path, method: str, path: str, code: int, ms: float) -> None:
    if code < 400 and method != "POST" and ms < 200.0:
        return
    try:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        with _EVENT_LOG_LOCK:
            if log_file.is_file() and log_file.stat().st_size > 1024 * 1024:
                bak = log_file.with_suffix(".jsonl.1")
                log_file.replace(bak)
            line = json.dumps(
                {"ts": now(), "method": method, "path": path, "code": code, "ms": round(ms, 1)},
                ensure_ascii=False,
            ) + "\n"
            with log_file.open("a", encoding="utf-8") as fh:
                fh.write(line)
    except OSError:
        pass


def _load_growth_picks_summary(root: Path, full: bool = False) -> dict:
    p = root / ".ai" / "growth_picks.json"
    if not p.is_file():
        return {"idle_ai_total": 0, "missing_fans_count": 0, "top_picks": [], "sequels": []}
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        if full:
            return d
        return {
            "generated_at": d.get("generated_at", ""),
            "idle_ai_total": d.get("idle_ai_total", 0),
            "missing_fans_count": d.get("missing_fans_count", 0),
            "top_picks": (d.get("top_picks") or [])[:6],
            "sequels": d.get("sequels") or [],
        }
    except Exception:
        return {"idle_ai_total": 0, "missing_fans_count": 0, "top_picks": [], "sequels": []}


def _resolve_episode_media(project_dir: Path, stage: str, folder_name: str, kind: str) -> Path:
    stage_map = {"producing": "生产中", "ready": "生产中", "published": "已发布"}
    if stage not in stage_map:
        raise FileNotFoundError("invalid stage")
    name = unquote(folder_name)
    if "/" in name or "\\" in name or name in ("", ".", ".."):
        raise FileNotFoundError("invalid folder")
    base = (project_dir / stage_map[stage]).resolve()
    ep_dir = (base / name).resolve()
    if ep_dir.parent != base or not ep_dir.is_dir():
        raise FileNotFoundError("episode not found")
    assets = pipeline._find_episode_assets(ep_dir)
    if kind == "video" and assets["video"]:
        return ep_dir / assets["video"]["name"]
    if kind == "cover" and assets["cover"]:
        return ep_dir / assets["cover"]["name"]
    if kind.startswith("cover_"):
        ratio = kind[len("cover_"):]
        cov = (assets.get("covers") or {}).get(ratio)
        if cov:
            return ep_dir / cov["name"]
    raise FileNotFoundError("asset not found")


def _serve_file_with_range(handler: BaseHTTPRequestHandler, file_path: Path):
    if not file_path.is_file():
        handler.send_error(404)
        return
    size = file_path.stat().st_size
    ctype, _ = mimetypes.guess_type(str(file_path))
    ctype = ctype or "application/octet-stream"
    rng = handler.headers.get("Range")
    start, end = 0, size - 1
    status = 200
    if rng:
        m = re.match(r"bytes=(\d+)-(\d*)", rng)
        if m:
            start = int(m.group(1))
            if m.group(2):
                end = min(size - 1, int(m.group(2)))
            if start >= size or start > end:
                handler.send_response(416)
                handler.send_header("Content-Range", f"bytes */{size}")
                handler.end_headers()
                return
            status = 206
    length = end - start + 1
    handler.send_response(status)
    handler.send_header("Content-Type", ctype)
    handler.send_header("Accept-Ranges", "bytes")
    handler.send_header("Content-Length", str(length))
    if status == 206:
        handler.send_header("Content-Range", f"bytes {start}-{end}/{size}")
    if ctype.startswith("image/"):
        handler.send_header("Cache-Control", "public, max-age=300")
    else:
        handler.send_header("Cache-Control", "no-store")
    handler.end_headers()
    try:
        with file_path.open("rb") as f:
            f.seek(start)
            left = length
            while left > 0:
                chunk = f.read(min(256 * 1024, left))
                if not chunk:
                    break
                handler.wfile.write(chunk)
                left -= len(chunk)
    except (BrokenPipeError, ConnectionResetError):
        pass


def _enrich_dashboard_and_pipeline(dash: dict, pipe: dict):
    ep_by_vid = {}
    for stage_key in ("producing", "ready", "published"):
        for ep in pipe.get(stage_key) or []:
            qfn = quote(ep["folder_name"], safe="")
            ep["video_url"] = f"/api/media/ep/{stage_key}/video/{qfn}" if ep.get("assets", {}).get("video") else ""
            ep["cover_url"] = f"/api/media/ep/{stage_key}/cover/{qfn}" if ep.get("assets", {}).get("cover") else ""
            covs = ep.get("assets", {}).get("covers") or {}
            ep["cover_urls"] = {
                ratio: (f"/api/media/ep/{stage_key}/cover_{ratio}/{qfn}" if covs.get(ratio) else "")
                for ratio in ("3x4", "4x3", "16x9")
            }
            ep_by_vid[ep["video_id"]] = ep
    for v in dash.get("videos") or []:
        ep = ep_by_vid.get(v.get("id"))
        if ep:
            v["cover_url"] = ep.get("cover_url") or ""
            v["video_url"] = ep.get("video_url") or ""
            v["folder_name"] = ep.get("folder_name") or ""
            v["stage"] = ep.get("stage") or "published"
        dy = v.get("dy")
        if isinstance(dy, dict) and dy.get("rec_source_pct") is None:
            ps_list = ((dy.get("play_source") or {}).get("play_source")) or []
            hot = next((x.get("value") for x in ps_list if isinstance(x, dict) and x.get("key") == "homepage_hot"), None)
            if isinstance(hot, (int, float)):
                dy["rec_source_pct"] = round(hot * 100, 1)


def _asset_version(assets_dir: Path) -> str:
    parts = []
    for name in ("index.html", "app.js", "styles.css"):
        p = assets_dir / name
        try:
            st = p.stat()
            parts.append(f"{name}:{st.st_mtime_ns}:{st.st_size}")
        except OSError:
            parts.append(f"{name}:0:0")
    return hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:12]


def _data_revision(root: Path) -> str:
    parts = []
    for rel in (
        "config.json",
        "cases.json",
        "creators.json",
        "topics.json",
        "deals.json",
        "cocreate.json",
        "workbench.db",
        "workbench.db-wal",
        ".ai/wb_meta_sync.json",
        ".ai/metrics_briefings.json",
        ".ai/metrics_schedule_state.json",
        ".ai/service_checks.json",
    ):
        p = root / rel
        try:
            st = p.stat()
            parts.append(f"{rel}:{st.st_mtime_ns}:{st.st_size}")
        except OSError:
            parts.append(f"{rel}:0:0")
    proj = metrics.project_dir(root)
    mdir = metrics.metrics_dir(root)
    watch_paths = [
        mdir,
        mdir / "video_registry.json",
        mdir / "实验批台账.md",
        mdir / "当前生产指令.md",
        mdir / "prediction" / "model_state.json",
        mdir / "prediction" / "predictions.json",
        mdir / "prediction" / "features.json",
        mdir / "prediction" / "training_report.json",
        mdir / "prediction" / "public_priors.json",
        mdir / "workbench.db",
        mdir / "workbench.db-wal",
    ]
    for stage_name in ("生产中", "已发布"):
        sdir = proj / stage_name
        watch_paths.append(sdir)
        try:
            for child in sorted(sdir.iterdir(), key=lambda x: x.name):
                if child.is_dir() and not child.name.startswith("."):
                    watch_paths.append(child)
                    for marker in (".workbench_status.json", "发布文案.md", "策划方案.md", "文案与标题.md", "立项记录.md", "口播稿.md"):
                        mp = child / marker
                        if mp.exists():
                            watch_paths.append(mp)
                    try:
                        for f in sorted(child.iterdir(), key=lambda x: x.name):
                            if f.is_file() and f.suffix.lower() in (".mp4", ".png", ".jpg", ".jpeg", ".webp"):
                                watch_paths.append(f)
                    except OSError:
                        pass
        except OSError:
            pass
    try:
        latest_an = sorted(mdir.glob("*.analysis.json"), reverse=True)[:1]
        watch_paths.extend(latest_an)
    except OSError:
        pass
    for wp in watch_paths:
        try:
            st = wp.stat()
            parts.append(f"{wp.name}:{st.st_mtime_ns}:{st.st_size}")
        except OSError:
            parts.append(f"{wp.name}:0:0")
    raw_sig = "|".join(parts)
    return hashlib.sha256(raw_sig.encode("utf-8")).hexdigest()[:16]


AI_PROBE_OK_INTERVAL_SEC = 1800
AI_PROBE_FAIL_INTERVAL_SEC = 120


def _should_probe_ai(last_test, now_ts: float, ok_interval: float = AI_PROBE_OK_INTERVAL_SEC, fail_interval: float = AI_PROBE_FAIL_INTERVAL_SEC) -> bool:
    if not isinstance(last_test, dict) or not last_test.get("checked_at"):
        return True
    try:
        dt = datetime.datetime.fromisoformat(str(last_test["checked_at"]).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        age = max(0.0, now_ts - dt.timestamp())
    except (ValueError, TypeError):
        return True
    status = str(last_test.get("status") or "")
    if status == "success":
        return age >= ok_interval
    if status == "failed":
        return age >= fail_interval
    return True


def _pick_default_report_vid(dash: dict) -> str:
    videos = dash.get("videos") or []
    for v in videos:
        vid = str(v.get("id") or "").strip()
        if vid and (v.get("xhs") or v.get("dy") or v.get("wx") or v.get("bili")):
            return vid
    return str((videos[0] or {}).get("id") or "视频5") if videos else "视频5"


def _race_upstream_video(candidates, req_headers, timeout=4.0):
    """Race candidate (url, extra_headers) pairs in parallel; return first 200/206 (resp, url) or (None, '')."""
    if not candidates:
        return None, ""
    done = threading.Event()
    lock = threading.Lock()
    winner = [None, ""]

    def _worker(url, extra_hdrs):
        hdrs = {
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            **req_headers,
            **(extra_hdrs or {}),
        }
        resp = None
        try:
            resp = urlopen(Request(url, headers=hdrs), timeout=timeout)
            code = getattr(resp, "status", 200)
            if code in (200, 206):
                claimed = False
                with lock:
                    if winner[0] is None:
                        winner[0] = resp
                        winner[1] = url
                        claimed = True
                        done.set()
                if not claimed:
                    try:
                        resp.close()
                    except Exception:
                        pass
                return
            resp.close()
        except Exception:
            if resp is not None:
                try:
                    resp.close()
                except Exception:
                    pass

    threads = [threading.Thread(target=_worker, args=(u, eh), daemon=True) for u, eh in candidates]
    for th in threads:
        th.start()
    deadline = time.monotonic() + timeout + 0.3
    while not done.is_set() and time.monotonic() < deadline:
        if not any(th.is_alive() for th in threads):
            break
        done.wait(0.05)
    with lock:
        return winner[0], winner[1]


def _stream_remote_material_video(handler, mat, head_only=False):
    raw_url = str(mat.get("video_play_url") or "").strip()
    if not raw_url.startswith(("http://", "https://")):
        return handler.send_error(404)
    parsed = urlparse(raw_url)
    host = (parsed.hostname or "").lower()
    path = parsed.path or ""
    range_hdr = handler.headers.get("Range")
    req_headers = {"Range": range_hdr} if range_hdr else {}

    if host.endswith("xhscdn.com") and path.startswith("/"):
        round1 = [
            (f"https://sns-video-bd.xhscdn.com{path}", {}),
            (f"https://sns-video-hw.xhscdn.com{path}", {}),
        ]
        round2 = [
            (f"https://sns-video-bd.xhscdn.com{path}", {}),
            (f"https://sns-video-hw.xhscdn.com{path}", {}),
            (raw_url, {}),
        ]
    elif any(k in host for k in ("snssdk.com", "douyin", "amemv.com", "bytecdn", "zjcdn")):
        dy_hdr = {"Referer": "https://www.douyin.com/"}
        round1 = [(raw_url, dy_hdr)]
        round2 = [(raw_url, {"Referer": "https://www.douyin.com/", "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"})]
    else:
        round1 = [(raw_url, {})]
        round2 = [(raw_url, {})]

    resp, _ = _race_upstream_video(round1, req_headers, timeout=4.0)
    if resp is None:
        resp, _ = _race_upstream_video(round2, req_headers, timeout=5.0)
    if resp is None:
        return handler.send_error(502, "Upstream video unavailable")

    try:
        status = getattr(resp, "status", 200)
        handler.send_response(status)
        ct = resp.headers.get("Content-Type") or "video/mp4"
        if "octet-stream" in ct.lower():
            ct = "video/mp4"
        handler.send_header("Content-Type", ct)
        handler.send_header("Accept-Ranges", "bytes")
        handler.send_header("Cache-Control", "no-store")
        for hname in ("Content-Length", "Content-Range"):
            val = resp.headers.get(hname)
            if val:
                handler.send_header(hname, val)
        handler.end_headers()
        if head_only:
            return
        while True:
            chunk = resp.read(65536)
            if not chunk:
                break
            handler.wfile.write(chunk)
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError):
        return
    finally:
        try:
            resp.close()
        except Exception:
            pass


def _extract_video_id_from_folder(folder_name: str, res=None) -> str:
    if isinstance(res, dict) and res.get("video_id"):
        return str(res["video_id"]).strip()
    m_vid = re.match(r"^(视频0*\d+)", str(folder_name or ""))
    return f"视频{int(m_vid.group(1)[2:])}" if m_vid else ""


def serve(root, port=0, builder=None, workspace=None):
    if workspace:
        paths.set_workspace(workspace)
    root = Path(root).resolve()
    proj_dir = metrics.project_dir(root)
    dissect_cache_dir = root / ".ai" / "dissect_cache"
    http_log_file = root / ".ai" / "http_events.jsonl"

    store = Store(root, recover=True)
    if builder:
        store.update_settings({"builder": builder})
    # Load optional local UI-saved API credentials (0600, inside .ai/, never committed)
    _secrets_file = root / ".ai" / "secrets.json"
    def _load_local_secrets():
        if not _secrets_file.is_file():
            return {}
        try:
            obj = json.loads(_secrets_file.read_text(encoding="utf-8"))
            return obj if isinstance(obj, dict) else {}
        except Exception:
            return {}
    def _apply_openai_env(cfg_obj, sec_obj):
        bu = str(cfg_obj.get("openai_base_url") or "").strip()
        md = str(cfg_obj.get("openai_model") or "").strip()
        ak = str(sec_obj.get("openai_api_key") or "").strip()
        if bu:
            os.environ["OPENAI_BASE_URL"] = bu
        if md:
            os.environ["OPENAI_MODEL"] = md
        if ak:
            os.environ["OPENAI_API_KEY"] = ak
    _apply_openai_env(store.settings(), _load_local_secrets())
    store.close()
    # Ensure unified workbench.db contains metrics tables on fresh workspaces
    try:
        metrics_store_mod = __import__("metrics_store")
        _mc = metrics_store_mod.open_db(metrics_store_mod.db_path_for(metrics.metrics_dir(root)))
        _mc.close()
    except Exception:
        pass
    manager = Jobs(root)
    token = secrets.token_urlsafe(24)
    assets = Path(__file__).parent / "static"
    if not assets.is_dir():
        assets = Path(__file__).resolve().parents[1] / "assets"

    _asset_cache = {}
    _asset_cache_lock = threading.Lock()
    _compressible_types = ("application/json", "application/javascript", "text/css", "text/html", "image/svg+xml")

    def _read_static_asset(file_name: str):
        fpath = assets / file_name
        st = fpath.stat()
        sig = (st.st_mtime_ns, st.st_size)
        with _asset_cache_lock:
            cached = _asset_cache.get(file_name)
            if cached and cached[0] == sig:
                return cached[1]
        raw_text = fpath.read_text(encoding="utf-8")
        if file_name == "index.html":
            raw_text = raw_text.replace("__TOKEN__", token)
        raw_bytes = raw_text.encode("utf-8")
        gz_bytes = gzip.compress(raw_bytes, compresslevel=5) if len(raw_bytes) >= 1024 else None
        etag = '"' + hashlib.sha256(raw_bytes).hexdigest()[:16] + '"'
        val = (raw_bytes, gz_bytes, etag)
        with _asset_cache_lock:
            _asset_cache[file_name] = (sig, val)
        return val

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _req_ms(self) -> float:
            t0 = getattr(self, "_t0", None)
            return (time.perf_counter() - t0) * 1000.0 if t0 is not None else 0.0

        def _accepts_gzip(self) -> bool:
            return "gzip" in str(self.headers.get("Accept-Encoding") or "").lower()

        def reply(self, data, code=200, kind="application/json; charset=utf-8", etag=None, head_only=False):
            if etag and code == 200 and self.headers.get("If-None-Match") == etag:
                self.send_response(304)
                self.send_header("ETag", etag)
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                return
            b = data if isinstance(data, bytes) else data.encode("utf-8") if isinstance(data, str) else json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            use_gz = False
            if len(b) >= 1024 and self._accepts_gzip() and any(kind.startswith(ct) for ct in _compressible_types):
                b = gzip.compress(b, compresslevel=5)
                use_gz = True
            self._send_prepared(b, code=code, kind=kind, etag=etag, gzipped=use_gz, head_only=head_only)

        def _send_prepared(self, b: bytes, code=200, kind="application/json; charset=utf-8", etag=None, gzipped=False, head_only=False):
            try:
                self.send_response(code)
                self.send_header("Content-Type", kind)
                if gzipped:
                    self.send_header("Content-Encoding", "gzip")
                    self.send_header("Vary", "Accept-Encoding")
                if etag:
                    self.send_header("ETag", etag)
                self.send_header("Content-Length", str(len(b)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                if not head_only:
                    self.wfile.write(b)
                _log_http_event(http_log_file, self.command, self.path.split("?", 1)[0], code, self._req_ms())
            except (BrokenPipeError, ConnectionResetError):
                pass

        def host_ok(self):
            return self.headers.get("Host") == "127.0.0.1:" + str(self.server.server_port)

        def do_HEAD(self):
            self._handle_get(head_only=True)

        def do_GET(self):
            self._handle_get(head_only=False)

        def _handle_get(self, head_only=False):
            self._t0 = time.perf_counter()
            if not self.host_ok():
                return self.reply({"error": "仅供本机使用"}, 403, head_only=head_only)
            qs = parse_qs(self.path.split("?", 1)[1] if "?" in self.path else "")
            path = self.path.split("?", 1)[0]
            routes = {
                "/": ("index.html", "text/html; charset=utf-8"),
                "/app.js": ("app.js", "application/javascript; charset=utf-8"),
                "/styles.css": ("styles.css", "text/css; charset=utf-8"),
                "/favicon.svg": ("favicon.svg", "image/svg+xml"),
                "/favicon.ico": ("favicon.svg", "image/svg+xml"),
            }
            if path in routes:
                file, kind = routes[path]
                raw_bytes, gz_bytes, etag = _read_static_asset(file)
                if self.headers.get("If-None-Match") == etag:
                    self.send_response(304)
                    self.send_header("ETag", etag)
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    return
                if gz_bytes is not None and self._accepts_gzip():
                    return self._send_prepared(gz_bytes, kind=kind, etag=etag, gzipped=True, head_only=head_only)
                return self._send_prepared(raw_bytes, kind=kind, etag=etag, gzipped=False, head_only=head_only)
            if path.startswith("/icons/"):
                rel = unquote(path[len("/icons/"):])
                icons_dir = (assets / "icons").resolve()
                target = (icons_dir / rel).resolve()
                if not is_relative_to(target, icons_dir) or not target.is_file():
                    return self.send_error(404)
                return _serve_file_with_range(self, target)
            if path == "/api/health":
                return self.reply({
                    "ok": True,
                    "version": VERSION,
                    "data_revision": _data_revision(root),
                    "asset_version": _asset_version(assets),
                }, head_only=head_only)
            if path == "/api/setup/status":
                st = Store(root)
                try:
                    cfg = st.settings()
                    ai_info = engines.availability(cfg.get("builder") or "none")
                    has_key = bool(os.environ.get("OPENAI_API_KEY", "").strip() or str(_load_local_secrets().get("openai_api_key") or "").strip())
                    return self.reply({
                        "setup_completed": bool(cfg.get("setup_completed", False)),
                        "brand_name": cfg.get("brand_name") or cfg.get("account_name") or "",
                        "brand_sub": cfg.get("brand_sub") or "工作台",
                        "account_name": cfg.get("account_name") or "",
                        "audience": cfg.get("audience") or "",
                        "direction": cfg.get("direction") or "",
                        "scopes": cfg.get("scopes") or ["主账号", "副账号"],
                        "builder": cfg.get("builder") or "none",
                        "openai_base_url": str(cfg.get("openai_base_url") or os.environ.get("OPENAI_BASE_URL") or "").strip(),
                        "openai_model": str(cfg.get("openai_model") or os.environ.get("OPENAI_MODEL") or "").strip(),
                        "has_openai_key": has_key,
                        "ai_available": ai_info,
                        "features": cfg.get("features") or {
                            "sponsor": False,
                            "extra_platforms": False,
                            "getnote": False,
                            "tikhub": False,
                            "feishu": False,
                        },
                        "repo_root": str(paths.REPO_ROOT),
                        "workspace": str(proj_dir),
                        "bound_workspace": str(cfg.get("bound_workspace") or proj_dir),
                        "data_root": str(root),
                        "db_path": str(paths.unified_db_path(root)),
                    }, head_only=head_only)
                finally:
                    st.close()
            if path.startswith("/api/task/"):
                task = manager.get_task(unquote(path[len("/api/task/"):]))
                return self.reply(task or {"error": "任务不存在"}, 200 if task else 404, head_only=head_only)
            if path.startswith("/api/cache/"):
                rel = unquote(path[len("/api/cache/"):])
                target = (dissect_cache_dir / rel).resolve()
                if not is_relative_to(target, dissect_cache_dir.resolve()) or not target.is_file():
                    return self.send_error(404)
                return _serve_file_with_range(self, target)
            if path.startswith("/api/media/ep/"):
                parts = path[len("/api/media/ep/"):].split("/", 2)
                if len(parts) != 3:
                    return self.send_error(404)
                try:
                    fp = _resolve_episode_media(proj_dir, parts[0], parts[2], parts[1])
                    return _serve_file_with_range(self, fp)
                except FileNotFoundError:
                    return self.send_error(404)
            if path.startswith("/api/media/stream/"):
                if not self.host_ok():
                    return self.send_error(403)
                mid = unquote(path[len("/api/media/stream/"):]).strip()
                if not mid:
                    return self.send_error(404)
                st_tmp = Store(root, service_sink=manager.record_service)
                try:
                    mat = st_tmp.get("materials", mid)
                finally:
                    st_tmp.close()
                if not mat:
                    return self.send_error(404)
                items = dissect.scan_local_benchmarks(proj_dir, dissect_cache_dir)
                local = next((x for x in items if x.get("has_video") and x.get("mp4_path") and (
                    x.get("material_id") == mid
                )), None)
                if local:
                    return _serve_file_with_range(self, Path(local["mp4_path"]))
                return _stream_remote_material_video(self, mat, head_only=head_only)
            if path.startswith("/api/media/bm-cover/") or path.startswith("/api/media/bm-video/"):
                is_cover = path.startswith("/api/media/bm-cover/")
                bm_id = path.rsplit("/", 1)[-1]
                items = dissect.scan_local_benchmarks(proj_dir, dissect_cache_dir)
                found = next((x for x in items if x["id"] == bm_id), None)
                if not found:
                    return self.send_error(404)
                raw_p = found.get("cover_path" if is_cover else "mp4_path") or ""
                if not raw_p:
                    return self.send_error(404)
                p = Path(raw_p)
                return _serve_file_with_range(self, p)

            if path == "/api/prediction":
                full_flag = str((qs.get("full") or ["0"])[0]).lower() in ("1", "true")
                return self.reply(prediction.get_ui_payload(root, compact=(not full_flag)), head_only=head_only)
            if path == "/api/briefings":
                full_flag = str((qs.get("full") or ["0"])[0]).lower() in ("1", "true")
                limit = max(1, min(100, int((qs.get("limit") or ["14"])[0] or 14)))
                return self.reply({"briefings": metrics.load_briefings(root, limit=limit, include_snapshot=full_flag)}, head_only=head_only)
            if path == "/api/growth-picks":
                full_flag = str((qs.get("full") or ["0"])[0]).lower() in ("1", "true")
                return self.reply(_load_growth_picks_summary(root, full=full_flag), head_only=head_only)
            if path == "/api/events" and not head_only:
                if not self.host_ok():
                    return self.send_error(403)
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Connection", "keep-alive")
                    self.end_headers()
                    last_sig = None
                    ticks = 0
                    while not stop_scheduler.is_set() and ticks < 150:
                        cur_rev = _data_revision(root)
                        cur_asset = _asset_version(assets)
                        cur_active = bool(manager.has_any_active())
                        sig = (cur_rev, cur_asset, cur_active)
                        if sig != last_sig:
                            payload_s = json.dumps({"revision": cur_rev, "asset_version": cur_asset, "has_active": cur_active}, ensure_ascii=False, separators=(",", ":"))
                            self.wfile.write(f"event: state\ndata: {payload_s}\n\n".encode("utf-8"))
                            self.wfile.flush()
                            last_sig = sig
                        elif ticks % 8 == 0:
                            self.wfile.write(b": keepalive\n\n")
                            self.wfile.flush()
                        ticks += 1
                        stop_scheduler.wait(2.0)
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
                return

            store = Store(root, service_sink=manager.record_service)
            try:
                if path.startswith("/api/materials/"):
                    mid = unquote(path[len("/api/materials/"):]).strip()
                    mat = store.get("materials", mid) if mid else None
                    return self.reply(mat or {"error": "素材不存在"}, 200 if mat else 404, head_only=head_only)
                if path == "/api/pipeline/feishu-media":
                    stage = str((qs.get("stage") or [""])[0]).strip()
                    fname = unquote(str((qs.get("folder_name") or [""])[0]).strip())
                    limit = int((qs.get("limit") or ["35"])[0] or 35)
                    return self.reply(pipeline.list_feishu_media(root, stage=stage, folder_name=fname, limit=limit), head_only=head_only)
                if path == "/api/history":
                    vid = str((qs.get("video_id") or [""])[0]).strip()
                    if vid:
                        return self.reply({"video_id": vid, "series": metrics.load_video_timeseries(root, vid)}, head_only=head_only)
                    days = int((qs.get("days") or ["0"])[0] or 0)
                    return self.reply({"days": days, "history": _load_history_series(proj_dir, days=days)}, head_only=head_only)
                if path == "/api/pipeline/docs":
                    stage = (qs.get("stage") or ["producing"])[0].strip()
                    fname = (qs.get("folder_name") or [""])[0].strip()
                    ep_dir = pipeline._resolve_episode_dir(root, stage, fname)
                    docs = {}
                    for dname in ("策划方案.md", "口播稿.md"):
                        dp = ep_dir / dname
                        docs[dname] = dp.read_text(encoding="utf-8", errors="ignore") if dp.is_file() else ""
                    return self.reply({
                        "stage": stage,
                        "folder_name": fname,
                        "docs": docs,
                    }, head_only=head_only)
                if path == "/api/cocreate":
                    rows = sorted(
                        store.all("cocreate"),
                        key=lambda x: (str(x.get("updated_at") or ""), str(x.get("created_at") or "")),
                        reverse=True,
                    )
                    return self.reply({"items": rows}, head_only=head_only)
                if path == "/api/state":
                    rev = _data_revision(root)
                    state_etag = f'"{rev}"'
                    if self.headers.get("If-None-Match") == state_etag and not manager.has_any_active():
                        self.send_response(304)
                        self.send_header("ETag", state_etag)
                        self.send_header("Cache-Control", "no-store")
                        self.end_headers()
                        return
                    state = store.state(tasks=manager.recent_tasks(), services=manager.services(), include_tikhub=False)
                    for _tp in state.get("topics") or []:
                        if not _tp.get("first_frame_url"):
                            _refs = _tp.get("references") or []
                            if _refs:
                                _cf = dissect.get_cached_first_frame_url(dissect_cache_dir, _refs[0])
                                if _cf:
                                    _tp["first_frame_url"] = _cf
                    settings = state["settings"]
                    ai = engines.availability(settings["builder"])
                    ai["last_test"] = manager.ai_last_test(ai.get("provider") or settings["builder"])
                    dash = metrics.load_dashboard(root)
                    pipe = pipeline.scan_pipeline(root)
                    _enrich_dashboard_and_pipeline(dash, pipe)
                    benchmarks = dissect.scan_local_benchmarks(proj_dir, dissect_cache_dir)
                    ratchet = autoresearch.compute_ratchet(dash)
                    hist_series, fans_net, fan_growth = metrics.load_overview_series(root, dash, days=30)
                    default_rep_vid = _pick_default_report_vid(dash)
                    sched_enabled = bool(settings.get("metrics_schedule_enabled", True))
                    sched_times = metrics.normalize_schedule_times(settings.get("metrics_schedule_times"))
                    state.update(
                        version=VERSION,
                        data_revision=rev,
                        ai=ai,
                        default_prompt=DEFAULT_PROMPT,
                        dashboard=dash,
                        history=hist_series,
                        fans_net=fans_net,
                        fan_growth=fan_growth,
                        metrics_briefings=metrics.load_briefings(root, include_snapshot=False),
                        metrics_schedule={
                            **metrics.load_schedule_state(root),
                            "enabled": sched_enabled,
                            "times": sched_times,
                            "ai_brief": bool(settings.get("metrics_schedule_ai_brief", True)),
                            "next_run": metrics.next_schedule_run(sched_enabled, sched_times),
                        },
                        pipeline=pipe,
                        benchmarks=benchmarks,
                        ratchet=ratchet,
                        prediction=prediction.get_ui_payload(root, compact=True),
                        growth_picks=_load_growth_picks_summary(root, full=False),
                        tikhub_guard=store.tikhub_status(),
                        sample_brief=sponsor.SAMPLE_BRIEF,
                        sample_brief_analysis=sponsor.analyze_brief(sponsor.SAMPLE_BRIEF),
                        client_report=sponsor.build_client_report(dash, default_rep_vid),
                    )
                    return self.reply(state, etag=state_etag, head_only=head_only)
                return self.reply({"error": "未找到"}, 404, head_only=head_only)
            finally:
                store.close()

        def do_POST(self):
            self._t0 = time.perf_counter()
            origin = self.headers.get("Origin")
            expected = "http://127.0.0.1:" + str(self.server.server_port)
            got_tok = str(self.headers.get("X-Workbench-Token") or "")
            if not self.host_ok() or origin not in (None, expected) or not hmac.compare_digest(got_tok, token):
                return self.reply({"error": "请在工作台页面操作"}, 403)
            route_path = self.path.split("?", 1)[0]
            qs = parse_qs(self.path.split("?", 1)[1] if "?" in self.path else "")
            if route_path == "/api/dissect/upload":
                store = None
                tmp_upload = None
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 < length <= 300 * 1024 * 1024:
                        raise ValueError("视频文件为空或超过 300MB 上限")
                    topic_id = str((qs.get("topic_id") or [""])[0]).strip()
                    filename = unquote(str((qs.get("filename") or ["benchmark.mp4"])[0]).strip())
                    fd, tmp_name = tempfile.mkstemp(prefix=".upload-", suffix=".tmp", dir=str(dissect_cache_dir if dissect_cache_dir.is_dir() else None))
                    tmp_upload = Path(tmp_name)
                    left = length
                    with open(fd, "wb") as out_f:
                        while left > 0:
                            chunk = self.rfile.read(min(256 * 1024, left))
                            if not chunk:
                                break
                            out_f.write(chunk)
                            left -= len(chunk)
                    if left != 0:
                        raise ValueError("上传数据不完整")
                    store = Store(root, service_sink=manager.record_service)
                    topic = store.get("topics", topic_id) if topic_id else None
                    if topic_id and not topic:
                        raise ValueError("选题不存在")
                    material = None
                    if topic and (topic.get("references") or []):
                        material = store.get("materials", topic["references"][0])
                    episode_dir = None
                    if topic and topic.get("episode_id"):
                        pipe_now = pipeline.scan_pipeline(root)
                        for ep in (pipe_now.get("producing") or []) + (pipe_now.get("ready") or []) + (pipe_now.get("published") or []):
                            if ep.get("video_id") == topic.get("episode_id") and ep.get("path"):
                                episode_dir = Path(ep["path"])
                                break
                    saved = dissect.save_uploaded_benchmark(
                        proj_dir, dissect_cache_dir, tmp_upload,
                        filename=filename, topic=topic, material=material, episode_dir=episode_dir,
                    )
                    if saved and saved.get("mp4_path"):
                        try:
                            dissect.dissect_benchmark(proj_dir, dissect_cache_dir, saved["id"])
                            fresh = dissect.scan_local_benchmarks(proj_dir, dissect_cache_dir)
                            saved = next((x for x in fresh if x["id"] == saved["id"]), saved)
                        except Exception:
                            pass
                    if topic:
                        store.decide(topic_id, {"bm_id": saved["id"], "need_dissect": True})
                    return self.reply(saved)
                except (ValueError, TypeError, KeyError) as e:
                    return self.reply({"error": str(e)}, 400)
                except Exception as e:
                    return self.reply({"error": f"上传失败：{e}"}, 500)
                finally:
                    if tmp_upload and tmp_upload.exists():
                        try:
                            tmp_upload.unlink()
                        except OSError:
                            pass
                    if store:
                        store.close()
            if not self.headers.get("Content-Type", "").startswith("application/json"):
                return self.reply({"error": "需要JSON"}, 415)
            store = None
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 2 * 1024 * 1024:
                    raise ValueError("输入为空或过长")
                payload = json.loads(self.rfile.read(length))
                store = Store(root, service_sink=manager.record_service)
                settings = store.settings()
                if route_path == "/api/setup/complete":
                    updates = {}
                    for k in ("brand_name", "brand_sub", "account_name", "audience", "direction", "builder", "openai_base_url", "openai_model"):
                        if k in payload and isinstance(payload[k], str):
                            updates[k] = payload[k].strip()
                    if "features" in payload and isinstance(payload["features"], dict):
                        updates["features"] = {
                            k: bool(payload["features"].get(k))
                            for k in ("sponsor", "extra_platforms", "getnote", "tikhub", "feishu")
                        }
                    workspace_changed = False
                    req_ws = str(payload.get("workspace") or payload.get("bound_workspace") or "").strip()
                    if req_ws:
                        ws_path = Path(req_ws).expanduser().resolve()
                        if ws_path == paths.REPO_ROOT:
                            raise ValueError("工作目录不能与代码仓库根目录相同，请选择独立的业务目录（如 ./workspace）")
                        paths.ensure_workspace_dirs(ws_path)
                        updates["bound_workspace"] = str(ws_path)
                        workspace_changed = (ws_path != proj_dir)
                    updates["setup_completed"] = True
                    cfg = store.update_settings(updates)
                    if "openai_base_url" in updates:
                        if updates["openai_base_url"]:
                            os.environ["OPENAI_BASE_URL"] = updates["openai_base_url"]
                        else:
                            os.environ.pop("OPENAI_BASE_URL", None)
                    if "openai_model" in updates:
                        if updates["openai_model"]:
                            os.environ["OPENAI_MODEL"] = updates["openai_model"]
                        else:
                            os.environ.pop("OPENAI_MODEL", None)
                    sec = _load_local_secrets()
                    sec_dirty = False
                    if payload.get("clear_openai_key"):
                        sec.pop("openai_api_key", None)
                        os.environ.pop("OPENAI_API_KEY", None)
                        sec_dirty = True
                    elif isinstance(payload.get("openai_api_key"), str) and payload["openai_api_key"].strip():
                        sec["openai_api_key"] = payload["openai_api_key"].strip()
                        os.environ["OPENAI_API_KEY"] = sec["openai_api_key"]
                        sec_dirty = True
                    if sec_dirty:
                        _secrets_file.parent.mkdir(parents=True, exist_ok=True)
                        atomic_json(_secrets_file, sec)
                        try:
                            os.chmod(_secrets_file, 0o600)
                        except OSError:
                            pass
                    return self.reply({
                        "ok": True,
                        "config": cfg,
                        "repo_root": str(paths.REPO_ROOT),
                        "workspace": str(proj_dir),
                        "bound_workspace": str(cfg.get("bound_workspace") or proj_dir),
                        "workspace_changed": workspace_changed,
                        "data_root": str(root),
                        "db_path": str(paths.unified_db_path(root)),
                        "has_openai_key": bool(os.environ.get("OPENAI_API_KEY", "").strip()),
                        "ai_available": engines.availability(cfg.get("builder") or "none"),
                    })
                if route_path == "/api/classify/scope":
                    text = str(payload.get("text") or "")
                    mode = str(payload.get("mode") or "local").strip().lower()
                    target_type = str(payload.get("target_type") or "").strip().lower()
                    if mode == "ai":
                        res = classifier.classify_ai(store, text, target_hint=target_type)
                        ai_info = engines.availability(settings["builder"])
                        prov = ai_info.get("provider") or settings["builder"]
                        lbl = ai_info.get("label") or "CodeBuddy CLI"
                        conn = None
                        if res.get("error"):
                            conn = {
                                "status": "failed",
                                "provider": prov,
                                "label": lbl,
                                "message": engines.safe_error(res["error"]),
                                "checked_at": now(),
                            }
                            manager.record_service("ai:connection", conn)
                        elif res.get("called"):
                            conn = {
                                "status": "success",
                                "provider": prov,
                                "label": lbl,
                                "message": f"{lbl} 真实判别响应正常",
                                "checked_at": now(),
                            }
                            manager.record_service("ai:connection", conn)
                        res.pop("called", None)
                        if conn is not None:
                            res["ai_connection"] = conn
                        return self.reply(res)
                    return self.reply(classifier.classify_local(store, text, target_hint=target_type))
                if route_path == "/api/dissect":
                    bm_id = str(payload.get("id") or "")
                    res = dissect.dissect_benchmark(proj_dir, dissect_cache_dir, bm_id)
                    tid = str(payload.get("topic_id") or "").strip()
                    if tid and store.get("topics", tid):
                        store.decide(tid, {"bm_id": bm_id, "need_dissect": True})
                    return self.reply(res)
                if route_path == "/api/dissect/link":
                    tid = str(payload.get("topic_id") or "").strip()
                    bm_id = str(payload.get("bm_id") or "").strip()
                    if not tid or not store.get("topics", tid):
                        raise ValueError("选题不存在")
                    if bm_id:
                        items = dissect.scan_local_benchmarks(proj_dir, dissect_cache_dir)
                        target_bm = next((x for x in items if x["id"] == bm_id), None)
                        if not target_bm:
                            raise ValueError("所选本地对标原片不存在")
                        if target_bm.get("mp4_path") and not target_bm.get("dissected"):
                            try:
                                dissect.dissect_benchmark(proj_dir, dissect_cache_dir, bm_id)
                            except Exception:
                                pass
                    patch = {"bm_id": bm_id}
                    if bm_id:
                        patch["need_dissect"] = True
                    return self.reply(store.decide(tid, patch))
                if route_path == "/api/dissect/delete":
                    tid = str(payload.get("topic_id") or "").strip()
                    bm_id = str(payload.get("bm_id") or "").strip()
                    del_proj = bool(payload.get("delete_project_file", False))
                    tp = store.get("topics", tid) if tid else None
                    if not bm_id and tp:
                        bm_id = str(tp.get("bm_id") or "").strip()
                    res = dissect.delete_benchmark_media(
                        proj_dir, dissect_cache_dir,
                        topic_id=tid, bm_id=bm_id,
                        delete_project_file=del_proj,
                    )
                    if tp:
                        patch = {"need_dissect": False, "dissect_report": None}
                        if not res.get("in_project") or res.get("deleted_project_file"):
                            patch["bm_id"] = ""
                        if not tp.get("episode_id") and tp.get("decision") == "dissecting":
                            patch["decision"] = "pending"
                        store.decide(tid, patch)
                    return self.reply(res)
                if route_path == "/api/brief":
                    return self.reply(sponsor.analyze_brief(payload.get("brief", "")))
                if route_path == "/api/report":
                    dash = metrics.load_dashboard(root)
                    pipe = pipeline.scan_pipeline(root)
                    _enrich_dashboard_and_pipeline(dash, pipe)
                    return self.reply(sponsor.build_client_report(dash, str(payload.get("video_id") or "")))
                if route_path == "/api/quote":
                    rebate_raw = payload.get("rebate_pct")
                    rebate_val = 30.0 if rebate_raw is None or rebate_raw == "" else float(rebate_raw)
                    target_raw = payload.get("target_net")
                    target_val = 1000.0 if target_raw is None or target_raw == "" else float(target_raw)
                    return self.reply(sponsor.calc_pgy_quote(target_val, rebate_val))
                if route_path == "/api/collect/link":
                    text = payload.get("url", "")
                    share_url(text)
                    return self.reply({"task_id": manager.submit("link", {
                        "text": text,
                        "fetch_transcript": False,
                        "account_scope": payload.get("account_scope") or store.default_scope(),
                        "account_scopes": payload.get("account_scopes"),
                        "use_tikhub": bool(payload.get("use_tikhub", False)),
                        "is_ad_sample": bool(payload.get("is_ad_sample", False)),
                        "brand_name": str(payload.get("brand_name") or "").strip()[:60],
                        "settings": settings,
                    })}, 202)
                if route_path == "/api/materials/import-text":
                    return self.reply(store.import_structured_notes(
                        payload.get("text", ""),
                        account_scope=payload.get("account_scope") or store.default_scope(),
                        is_starter=bool(payload.get("is_starter", False)),
                        is_ad_sample=bool(payload.get("is_ad_sample", False)),
                        brand_name=str(payload.get("brand_name") or "").strip()[:60],
                        account_scopes=payload.get("account_scopes"),
                    ))
                if route_path == "/api/materials/update":
                    mid = payload.get("id", "")
                    if not mid:
                        raise ValueError("缺少素材ID")
                    return self.reply(store.update_material(mid, payload.get("patch", payload)))
                if route_path == "/api/materials/delete":
                    def _purge_orphan_topics(deleted_ids):
                        del_set = set(deleted_ids)
                        purged = []
                        def _apply(topics):
                            kept = []
                            changed = False
                            for tp in topics:
                                refs = tp.get("references") or []
                                if not refs or not any(r in del_set for r in refs):
                                    kept.append(tp)
                                    continue
                                changed = True
                                rem = [r for r in refs if r not in del_set]
                                if rem or tp.get("episode_id"):
                                    nxt = dict(tp)
                                    nxt["references"] = rem
                                    nxt["updated_at"] = now()
                                    kept.append(nxt)
                                else:
                                    dissect.cleanup_topic_benchmark_cache(dissect_cache_dir, topic_id=tp.get("id", ""), bm_id=str(tp.get("bm_id") or ""))
                                    purged.append(tp["id"])
                            return (kept if changed else None), purged
                        return store.mutate("topics", _apply)
                    ids = payload.get("ids")
                    if ids is not None:
                        if not isinstance(ids, list) or not ids or any(not isinstance(x, str) or not x for x in ids):
                            raise ValueError("请选择要删除的素材")
                        removed = store.delete_rows("materials", ids)
                        if not removed:
                            raise ValueError("所选素材不存在")
                        purged_topics = _purge_orphan_topics(removed)
                        return self.reply({"deleted": removed, "count": len(removed), "purged_topics": purged_topics})
                    mid = payload.get("id", "")
                    if not mid or not store.get("materials", mid):
                        raise ValueError("素材不存在")
                    store.delete_row("materials", mid)
                    purged_topics = _purge_orphan_topics([mid])
                    return self.reply({"deleted": mid, "count": 1, "purged_topics": purged_topics})
                if route_path == "/api/creators/save":
                    return self.reply(store.save_creator(payload))
                if route_path == "/api/creators/import-text":
                    return self.reply(store.import_structured_creator(
                        payload.get("text", ""),
                        account_scope=payload.get("account_scope") or store.default_scope(),
                        account_scopes=payload.get("account_scopes"),
                    ))
                if route_path == "/api/creators/delete":
                    cid = payload.get("id", "")
                    if not cid or not store.row("creators", cid):
                        raise ValueError("对标账号不存在")
                    store.delete_row("creators", cid)
                    return self.reply({"deleted": cid})
                if route_path == "/api/creators/star":
                    cid = payload.get("id", "")
                    def _toggle_star(items):
                        for idx, cr in enumerate(items):
                            if cr.get("id") == cid:
                                nxt = dict(cr)
                                nxt["starred"] = not bool(nxt.get("starred", False))
                                nxt["updated_at"] = now()
                                items[idx] = nxt
                                return items, nxt
                        raise ValueError("对标账号不存在")
                    return self.reply(store.mutate("creators", _toggle_star))
                if route_path == "/api/creators/scope":
                    return self.reply(store.update_creator_scope(
                        payload.get("id", ""),
                        scope=payload.get("account_scope", ""),
                        scopes=payload.get("account_scopes"),
                    ))
                if route_path == "/api/deals/save":
                    return self.reply(store.save_deal(payload))
                if route_path == "/api/deals/delete":
                    did = str(payload.get("id") or "").strip()
                    if not did or not store.row("deals", did):
                        raise ValueError("商单记录不存在")
                    store.delete_row("deals", did)
                    return self.reply({"deleted": did})
                if route_path == "/api/materials/extract":
                    mid = payload.get("material_id", "")
                    if not mid or not store.get("materials", mid):
                        raise ValueError("素材不存在")
                    return self.reply({"task_id": manager.submit("extract", {
                        "material_id": mid,
                        "topic_id": str(payload.get("topic_id") or "").strip(),
                        "bm_id": str(payload.get("bm_id") or "").strip(),
                        "engine": str(payload.get("engine") or "auto").strip().lower(),
                        "retry": bool(payload.get("retry", False)),
                    })}, 202)
                if route_path == "/api/collect/keywords":
                    queries = payload.get("keywords", settings["keywords"])
                    if not isinstance(queries, list) or not queries or len(queries) > 10 or any(not isinstance(x, str) or not x.strip() or len(x) > 60 for x in queries):
                        raise ValueError("请填写1—10个关键词")
                    return self.reply({"task_id": manager.submit("keywords", {"keywords": queries, "settings": settings})}, 202)
                if route_path == "/api/topics/from-material":
                    ids = payload.get("material_ids", [])
                    if not ids or len(ids) > 50 or not isinstance(ids, list) or any(not isinstance(key, str) for key in ids):
                        raise ValueError("请选择真实素材")
                    mat_map = {m["id"]: m for m in store.all("materials")}
                    if any(key not in mat_map for key in ids):
                        raise ValueError("所选素材不存在")
                    raw_kws_in = payload.get("keywords")
                    if isinstance(raw_kws_in, list):
                        kw_list = [" ".join(str(x or "").split()).strip()[:80] for x in raw_kws_in if str(x or "").strip()]
                    else:
                        kw_str = str(payload.get("keyword") or "").strip()
                        kw_list = [" ".join(x.split()).strip()[:80] for x in re.split(r"[\r\n]+", kw_str) if x.strip()]
                    keyword = kw_list[0] if kw_list else ""
                    added = reused = 0
                    results = []
                    need_frames = []
                    for key in ids:
                        m = mat_map[key]
                        ttl = original_title(m) or m.get("getnote_title") or m.get("title") or "待拟题对标"
                        topic, created = store.simple_topic(ttl, [key], "material", keyword=keyword)
                        if kw_list:
                            merged_kws = list(topic.get("keywords") or ([] if not topic.get("keyword") else [topic["keyword"]]))
                            changed_kws = False
                            for k_item in kw_list:
                                if k_item not in merged_kws:
                                    merged_kws.append(k_item)
                                    changed_kws = True
                            if changed_kws:
                                store.decide(topic["id"], {"keywords": merged_kws})
                        if not topic.get("first_frame_url") and m.get("video_play_url"):
                            need_frames.append((topic["id"], m))
                        results.append(topic["id"])
                        added += int(created)
                        reused += int(not created)
                    if need_frames:
                        def _fetch_frames(pairs):
                            st_bg = None
                            try:
                                st_bg = Store(root, service_sink=manager.record_service)
                                for t_id, mat_doc in pairs:
                                    furl = dissect.extract_remote_first_frame(dissect_cache_dir, mat_doc, sec=1.0)
                                    if furl:
                                        st_bg.decide(t_id, {"first_frame_url": furl})
                            except Exception:
                                pass
                            finally:
                                if st_bg:
                                    st_bg.close()
                        threading.Thread(target=_fetch_frames, args=(need_frames,), name="topic-frame-bg", daemon=True).start()
                    return self.reply({"added": added, "reused": reused, "topic_ids": results})
                if route_path == "/api/topics/create-keyword":
                    raw_kws_in = payload.get("keywords")
                    if isinstance(raw_kws_in, list):
                        kw_list = [" ".join(str(x or "").split()).strip()[:80] for x in raw_kws_in if str(x or "").strip()]
                    else:
                        kw_str = str(payload.get("keyword") or "").strip()
                        kw_list = [" ".join(x.split()).strip()[:80] for x in re.split(r"[\r\n]+", kw_str) if x.strip()]
                    kw_list = list(dict.fromkeys(kw_list))[:20]
                    if not kw_list:
                        raise ValueError("请填写选题")
                    allowed_sc = store.scopes()
                    req_sc = payload.get("account_scope")
                    scope = req_sc if req_sc in allowed_sc else allowed_sc[0]
                    added = reused = 0
                    results = []
                    for kw_item in kw_list:
                        topic, created = store.create_keyword_topic(kw_item, account_scope=scope)
                        results.append(topic["id"])
                        added += int(created)
                        reused += int(not created)
                    return self.reply({"added": added, "reused": reused, "topic_ids": results, "keywords": kw_list})
                if route_path == "/api/topics/derive":
                    sid = str(payload.get("source_topic_id") or "").strip()
                    raw_kws_in = payload.get("keywords")
                    if isinstance(raw_kws_in, list):
                        kw_list = [" ".join(str(x or "").split()).strip()[:80] for x in raw_kws_in if str(x or "").strip()]
                    else:
                        kw_str = str(payload.get("keyword") or "").strip()
                        kw_list = [" ".join(x.split()).strip()[:80] for x in re.split(r"[\r\n]+", kw_str) if x.strip()]
                    kw_list = list(dict.fromkeys(kw_list))[:20]
                    if not kw_list:
                        raise ValueError("请填写衍生选题")
                    added = reused = 0
                    results = []
                    for kw_item in kw_list:
                        topic, created = store.derive_topic(sid, kw_item)
                        results.append(topic["id"])
                        added += int(created)
                        reused += int(not created)
                    return self.reply({"added": added, "reused": reused, "topic_ids": results, "keywords": kw_list})
                if route_path == "/api/topics/remove-material":
                    mid = str(payload.get("material_id") or "").strip()
                    res = store.remove_material_from_topics(mid)
                    for tp in res["deleted_topics"]:
                        dissect.cleanup_topic_benchmark_cache(
                            dissect_cache_dir,
                            topic_id=tp.get("id", ""),
                            bm_id=str(tp.get("bm_id") or ""),
                        )
                    deleted_ids = [tp["id"] for tp in res["deleted_topics"]]
                    updated_ids = res["updated_topic_ids"]
                    return self.reply({
                        "material_id": mid,
                        "deleted_topic_ids": deleted_ids,
                        "updated_topic_ids": updated_ids,
                        "removed": len(deleted_ids) + len(updated_ids),
                    })
                if route_path == "/api/topics/first-frame":
                    tid = str(payload.get("id") or "").strip()
                    tp = store.get("topics", tid) if tid else None
                    if not tp:
                        raise ValueError("选题不存在")
                    refs = tp.get("references") or []
                    mat = store.get("materials", refs[0]) if refs else None
                    if not mat:
                        raise ValueError("选题缺少关联素材")
                    frame_url = dissect.extract_remote_first_frame(
                        dissect_cache_dir, mat, sec=1.0, force=bool(payload.get("force", False))
                    )
                    if not frame_url:
                        raise ValueError("未能截取第1秒画面（直链可能已失效）")
                    updated = store.decide(tid, {"first_frame_url": frame_url})
                    return self.reply({"topic": updated, "first_frame_url": frame_url})
                if route_path == "/api/topics/update":
                    tid = str(payload.get("id") or "").strip()
                    patch = dict(payload.get("patch") or {})
                    prev_tp = store.get("topics", tid) if tid else None
                    returning_to_lib = (patch.get("decision") == "pending" and patch.get("need_dissect") is False)
                    if returning_to_lib and prev_tp:
                        cleaned = dissect.cleanup_topic_benchmark_cache(dissect_cache_dir, topic_id=tid, bm_id=str(prev_tp.get("bm_id") or ""))
                        if cleaned.get("cleaned_keys") and str(prev_tp.get("bm_id") or "") in cleaned["cleaned_keys"]:
                            patch.setdefault("bm_id", "")
                    return self.reply(store.decide(tid, patch))
                if route_path == "/api/topics/enqueue":
                    tid = str(payload.get("id") or "").strip()
                    tp = store.get("topics", tid) if tid else None
                    if not tp:
                        raise ValueError("选题不存在")
                    patch = {"need_dissect": True}
                    if tp.get("decision") in (None, "", "pending"):
                        patch["decision"] = "dissecting"
                    updated_tp = store.decide(tid, patch)
                    task_id = ""
                    want_dl = bool(payload.get("download", True))
                    if want_dl:
                        bms_now = dissect.scan_local_benchmarks(proj_dir, dissect_cache_dir)
                        has_local = any(
                            (updated_tp.get("bm_id") and b["id"] == updated_tp.get("bm_id"))
                            or b.get("topic_id") == tid
                            for b in bms_now
                        )
                        ref_id = (updated_tp.get("references") or [""])[0]
                        ref_mat = store.get("materials", ref_id) if ref_id else None
                        if not has_local and ref_mat and (ref_mat.get("video_play_url") or ref_mat.get("cover_url")):
                            task_id = manager.submit("download_media", {"topic_id": tid, "material_id": ref_id, "force": False})
                    return self.reply({"topic": updated_tp, "task_id": task_id})
                if route_path == "/api/topics/analyze":
                    tid = str(payload.get("id") or "").strip()
                    if not tid or not store.get("topics", tid):
                        raise ValueError("选题不存在")
                    engines.resolve(settings["builder"])
                    return self.reply({"task_id": manager.submit("analyze_topic", {"topic_id": tid, "builder": settings["builder"]})}, 202)
                if route_path == "/api/topics/dissect-all":
                    tid = str(payload.get("id") or "").strip()
                    if not tid or not store.get("topics", tid):
                        raise ValueError("选题不存在")
                    engines.resolve(settings["builder"])
                    return self.reply({"task_id": manager.submit("dissect_pipeline", {
                        "topic_id": tid,
                        "bm_id": str(payload.get("bm_id") or "").strip(),
                        "builder": settings["builder"],
                        "force": bool(payload.get("force", False)),
                    })}, 202)
                if route_path == "/api/topics/dissect-report":
                    tid = str(payload.get("id") or "").strip()
                    tp_doc = store.get("topics", tid) if tid else None
                    if not tp_doc:
                        raise ValueError("选题不存在")
                    ref_id = (tp_doc.get("references") or [""])[0]
                    ref_mat = store.get("materials", ref_id) if ref_id else None
                    if not str((ref_mat or {}).get("source_content") or (ref_mat or {}).get("video_transcript") or "").strip():
                        raise ValueError("请先完成逐字稿提取与校对，再运行口播与结构分析（已禁止无稿猜测）")
                    engines.resolve(settings["builder"])
                    return self.reply({"task_id": manager.submit("dissect_report", {
                        "topic_id": tid,
                        "bm_id": str(payload.get("bm_id") or "").strip(),
                        "builder": settings["builder"],
                    })}, 202)
                if route_path == "/api/dissect/download":
                    tid = str(payload.get("topic_id") or "").strip()
                    if not tid or not store.get("topics", tid):
                        raise ValueError("选题不存在")
                    return self.reply({"task_id": manager.submit("download_media", {
                        "topic_id": tid,
                        "material_id": str(payload.get("material_id") or "").strip(),
                        "force": bool(payload.get("force", False)),
                    })}, 202)
                if route_path == "/api/topics/delete":
                    tid = str(payload.get("id") or "").strip()
                    prev_tp = store.get("topics", tid) if tid else None
                    if not tid or not prev_tp:
                        raise ValueError("选题不存在")
                    dissect.cleanup_topic_benchmark_cache(dissect_cache_dir, topic_id=tid, bm_id=str(prev_tp.get("bm_id") or ""))
                    store.delete_row("topics", tid)
                    return self.reply({"deleted": tid})
                if route_path == "/api/topics/cluster-keywords":
                    res = classifier.cluster_topic_keywords(store.all("topics"), cwd=str(proj_dir), timeout=50, force=bool(payload.get("force", False)))
                    return self.reply(res)
                if route_path == "/api/topics/apply-keyword-groups":
                    groups = payload.get("groups") or []
                    res = store.apply_keyword_groups(groups)
                    return self.reply(res)
                if route_path == "/api/topics/delete-keyword":
                    raw_kws = payload.get("keywords")
                    if not isinstance(raw_kws, list):
                        kw_one = str(payload.get("keyword") or "").strip()
                        raw_kws = [kw_one] if kw_one else []
                    mode = str(payload.get("mode") or "keyword_only").strip()
                    delete_topics = mode == "delete_topics"
                    res = store.delete_keyword_group(raw_kws, delete_topics=delete_topics)
                    for tp in res["deleted_topics"]:
                        dissect.cleanup_topic_benchmark_cache(
                            dissect_cache_dir,
                            topic_id=tp.get("id", ""),
                            bm_id=str(tp.get("bm_id") or ""),
                        )
                    return self.reply({
                        "deleted_topic_ids": [tp["id"] for tp in res["deleted_topics"]],
                        "updated": res["updated"],
                        "mode": mode,
                    })
                if route_path == "/api/pipeline/save-doc":
                    stage = str(payload.get("stage") or "producing").strip()
                    fname = str(payload.get("folder_name") or "").strip()
                    dname = str(payload.get("doc") or "").strip()
                    if dname not in ("策划方案.md", "口播稿.md"):
                        raise ValueError("仅支持保存 策划方案.md 或 口播稿.md")
                    content = str(payload.get("content") or "")
                    ep_dir = pipeline._resolve_episode_dir(root, stage, fname)
                    target = (ep_dir / dname).resolve()
                    if target.parent != ep_dir.resolve():
                        raise ValueError("非法的文档路径")
                    fd, tmp_name = tempfile.mkstemp(prefix=".doc_", suffix=".tmp", dir=str(ep_dir))
                    tmp_path = Path(tmp_name)
                    try:
                        with os.fdopen(fd, "w", encoding="utf-8") as fh:
                            fh.write(content)
                            fh.flush()
                            os.fsync(fh.fileno())
                        tmp_path.replace(target)
                    except Exception:
                        tmp_path.unlink(missing_ok=True)
                        raise
                    return self.reply({
                        "ok": True,
                        "stage": stage,
                        "folder_name": fname,
                        "doc": dname,
                        "size": len(content),
                    })
                if route_path == "/api/cocreate/create":
                    tid = str(payload.get("topic_id") or "").strip()
                    mid = str(payload.get("material_id") or "").strip()
                    title = str(payload.get("title") or "").strip()
                    force_new = bool(payload.get("force", False))
                    if tid:
                        tp = store.get("topics", tid)
                        if not tp:
                            raise ValueError("选题不存在")
                        title = title or str(tp.get("title") or "").strip()
                        if not mid and (tp.get("references") or []):
                            mid = str(tp["references"][0])
                        if not force_new:
                            existing = next((x for x in store.all("cocreate") if x.get("topic_id") == tid and not x.get("episode_id")), None)
                            if existing:
                                return self.reply({"session": existing, "reused": True})
                    elif mid:
                        mat = store.get("materials", mid)
                        if not mat:
                            raise ValueError("参考素材不存在")
                        title = title or str(original_title(mat) or mat.get("title") or "").strip()
                    if not title:
                        raise ValueError("请先从选题池或对标库选一个选题")
                    ts = now()
                    doc = {
                        "id": "cc:" + uuid.uuid4().hex[:14],
                        "topic_id": tid,
                        "material_id": mid,
                        "title": title[:160],
                        "emotion_note": str(payload.get("emotion_note") or "").strip()[:1000],
                        "status": "draft",
                        "questions": [],
                        "followups": [],
                        "angles": [],
                        "selected_angle_id": "",
                        "outline_text": "",
                        "script": "",
                        "hook_2s": "",
                        "hook_visual": "",
                        "cta_follow": "",
                        "publish_title": "",
                        "hashtags": [],
                        "episode_id": "",
                        "episode_folder": "",
                        "created_at": ts,
                        "updated_at": ts,
                    }
                    def _ins(items):
                        return [doc] + list(items), doc
                    saved = store.mutate("cocreate", _ins)
                    return self.reply({"session": saved, "reused": False})
                if route_path == "/api/cocreate/save":
                    cid = str(payload.get("id") or "").strip()
                    if not cid:
                        raise ValueError("缺少共创会话 ID")
                    allowed_str = ("title", "emotion_note", "selected_angle_id", "outline_text", "script", "hook_2s", "hook_visual", "cta_follow", "publish_title")
                    def _upd(items):
                        out = []
                        saved = None
                        for it in items:
                            if it.get("id") != cid:
                                out.append(it)
                                continue
                            nxt = dict(it)
                            for k in allowed_str:
                                if k in payload:
                                    nxt[k] = str(payload.get(k) or "").strip() if k in ("title", "selected_angle_id", "publish_title") else str(payload.get(k) or "")
                            if "questions" in payload and isinstance(payload["questions"], list):
                                cleaned_qs = []
                                for i, q in enumerate(payload["questions"][:12]):
                                    if isinstance(q, dict) and str(q.get("question") or "").strip():
                                        cleaned_qs.append({
                                            "index": i + 1,
                                            "dimension": str(q.get("dimension") or "").strip()[:12] or "深挖",
                                            "question": str(q.get("question") or "").strip(),
                                            "answer": str(q.get("answer") or ""),
                                        })
                                nxt["questions"] = cleaned_qs
                            if "hashtags" in payload:
                                raw_tags = payload["hashtags"]
                                if isinstance(raw_tags, str):
                                    raw_tags = [x.strip() for x in re.split(r"[\s,，]+", raw_tags) if x.strip()]
                                if isinstance(raw_tags, list):
                                    nxt["hashtags"] = [t if t.startswith("#") else "#" + t for t in (str(x).strip() for x in raw_tags) if t][:10]
                            nxt["updated_at"] = now()
                            saved = nxt
                            out.append(nxt)
                        return out, saved
                    saved = store.mutate("cocreate", _upd)
                    if not saved:
                        raise ValueError("共创会话不存在")
                    return self.reply({"session": saved})
                if route_path == "/api/cocreate/followup":
                    cid = str(payload.get("id") or "").strip()
                    txt = str(payload.get("text") or "").strip()
                    if not cid or not txt:
                        raise ValueError("请输入补充想法或追问内容")
                    def _add_fu(items):
                        out = []
                        saved = None
                        for it in items:
                            if it.get("id") != cid:
                                out.append(it)
                                continue
                            nxt = dict(it)
                            fups = list(nxt.get("followups") or [])
                            fups.append({"role": "user", "text": txt[:2000], "at": now()})
                            nxt["followups"] = fups[-40:]
                            nxt["updated_at"] = now()
                            saved = nxt
                            out.append(nxt)
                        return out, saved
                    saved = store.mutate("cocreate", _add_fu)
                    if not saved:
                        raise ValueError("共创会话不存在")
                    return self.reply({"session": saved})
                if route_path == "/api/cocreate/delete":
                    cid = str(payload.get("id") or "").strip()
                    if not cid or not store.get("cocreate", cid):
                        raise ValueError("共创会话不存在")
                    store.mutate("cocreate", lambda items: ([x for x in items if x.get("id") != cid], cid))
                    return self.reply({"deleted": cid})
                if route_path == "/api/cocreate/ai":
                    cid = str(payload.get("id") or "").strip()
                    step = str(payload.get("step") or "").strip()
                    if not cid or not store.get("cocreate", cid):
                        raise ValueError("共创会话不存在")
                    if step not in ("questions", "angles", "outline", "script"):
                        raise ValueError("不支持的共创步骤")
                    engines.resolve(settings["builder"])
                    return self.reply({"task_id": manager.submit("cocreate_run", {
                        "session_id": cid,
                        "step": step,
                        "builder": settings["builder"],
                    })}, 202)
                if route_path == "/api/cocreate/create-episode":
                    cid = str(payload.get("id") or "").strip()
                    sess = store.get("cocreate", cid)
                    if not sess:
                        raise ValueError("共创会话不存在")
                    if not str(sess.get("script") or "").strip() and not str(sess.get("outline_text") or "").strip():
                        raise ValueError("请先生成大纲或口播稿，再一键立项")
                    ep_title = str(payload.get("title") or sess.get("publish_title") or sess.get("title") or "").strip()
                    created = pipeline.create_episode_for_store(
                        root,
                        store,
                        title=ep_title,
                        topic_id=sess.get("topic_id") or None,
                        publish_date=str(payload.get("publish_date") or "").strip() or None,
                    )
                    prod_dir = (proj_dir / "生产中").resolve()
                    ep_dir = (prod_dir / str(created["folder_name"])).resolve()
                    if ep_dir.parent != prod_dir or not ep_dir.exists():
                        raise ValueError("期夹创建路径异常")
                    tags_line = " ".join(sess.get("hashtags") or [])
                    sel_angle = next((a for a in (sess.get("angles") or []) if a.get("id") == sess.get("selected_angle_id")), None)
                    qa_md = "\n".join(
                        f"- **Q{q.get('index')}（{q.get('dimension') or '深挖'}）**：{q.get('question')}\n  - 答：{q.get('answer') or '（未填）'}"
                        for q in (sess.get("questions") or [])
                        if str(q.get("answer") or "").strip()
                    )
                    script_md = (
                        f"# {ep_title} · 口播稿（B轨·共鸣原创）\n\n"
                        f"## 本期口播稿\n\n"
                        f"```text\n{str(sess.get('script') or sess.get('outline_text') or '').strip()}\n```\n\n"
                        f"## 屏幕文字\n\n"
                        f"- 前 2 秒画面：{str(sess.get('hook_visual') or '').strip() or '（待补）'}\n"
                        f"- 结尾关注引导：{str(sess.get('cta_follow') or '').strip() or '（待补）'}\n"
                    )
                    (ep_dir / "口播稿.md").write_text(script_md, encoding="utf-8")
                    plan_path = ep_dir / "策划方案.md"
                    plan_extra = (
                        f"\n\n## 共创工坊方案（B轨·共鸣原创）\n\n"
                        f"- **来源会话**：`{cid}`\n"
                        f"- **情绪/切入备注**：{str(sess.get('emotion_note') or '').strip() or '—'}\n"
                        f"- **独特观点**：{(sel_angle or {}).get('title') or '—'}（{(sel_angle or {}).get('insight') or ''}）\n"
                        f"- **共鸣避坑**：{(sel_angle or {}).get('avoid_anxiety') or '—'}\n"
                        f"- **前 2 秒钩子 / 画面**：{str(sess.get('hook_2s') or '').strip() or '—'} / {str(sess.get('hook_visual') or '').strip() or '—'}\n"
                        f"- **结尾关注引导**：{str(sess.get('cta_follow') or '').strip() or '—'}\n"
                        f"- **发布标题**：{str(sess.get('publish_title') or ep_title).strip()}\n"
                        f"- **话题**：{tags_line or '（待补）'}\n"
                        f"- **大纲**：\n\n{str(sess.get('outline_text') or '').strip() or '—'}\n\n"
                        f"### 共创核心问答摘要\n\n"
                        f"{qa_md or '- （无文字回答记录）'}\n"
                    )
                    if plan_path.exists():
                        plan_path.write_text(plan_path.read_text(encoding="utf-8") + plan_extra, encoding="utf-8")
                    else:
                        plan_path.write_text(f"# {ep_title} · 策划方案\n" + plan_extra, encoding="utf-8")
                    def _mark(items):
                        out = []
                        saved = None
                        for it in items:
                            if it.get("id") != cid:
                                out.append(it)
                                continue
                            nxt = dict(it)
                            nxt["status"] = "created"
                            nxt["episode_id"] = str(created.get("video_id") or "")
                            nxt["episode_folder"] = str(created.get("folder_name") or "")
                            nxt["updated_at"] = now()
                            saved = nxt
                            out.append(nxt)
                        return out, saved
                    updated_sess = store.mutate("cocreate", _mark)
                    return self.reply({"created": created, "session": updated_sess})
                if route_path == "/api/ai/generate":
                    ids = payload.get("material_ids", [])
                    if not isinstance(ids, list) or not 1 <= len(ids) <= 10:
                        raise ValueError("每次请选择1—10条素材")
                    count = payload.get("count", settings["topic_count"])
                    if type(count) is not int or not 1 <= count <= 10:
                        raise ValueError("每次生成1—10题")
                    engines.resolve(settings["builder"])
                    for key in ids:
                        m = store.get("materials", key)
                        if not m or not (m.get("title") or m.get("source_content") or m.get("description")):
                            raise ValueError("所选素材缺少有效标题或内容")
                    snapshot = {"builder": settings["builder"], "prompt": settings["prompt"], "material_ids": list(dict.fromkeys(ids)), "count": count}
                    return self.reply({"task_id": manager.submit("generate", snapshot)}, 202)
                if route_path == "/api/ai/test":
                    engines.resolve(settings["builder"])
                    return self.reply({"task_id": manager.submit("connection", {"builder": settings["builder"]})}, 202)
                if route_path == "/api/settings":
                    return self.reply(store.update_settings(payload))
                if route_path == "/api/account":
                    return self.reply(store.configure({k: v for k, v in payload.items() if k in ("direction", "audience", "formats")}))
                if route_path == "/api/metrics/refresh":
                    mode = payload.get("mode", "auto")
                    if mode not in ("auto", "full", "morning"):
                        raise ValueError("不支持的采集模式")
                    only_list = metrics.normalize_only_platforms(payload.get("only"))
                    return self.reply({"task_id": manager.submit("metrics_refresh", {
                        "mode": mode,
                        "skip_collect": bool(payload.get("skip_collect", False)),
                        "trigger": "manual",
                        "only": only_list,
                    })}, 202)
                if route_path == "/api/metrics/schedule":
                    patch = {}
                    if "enabled" in payload:
                        patch["metrics_schedule_enabled"] = bool(payload["enabled"])
                    if "times" in payload:
                        patch["metrics_schedule_times"] = payload["times"]
                    if "ai_brief" in payload:
                        patch["metrics_schedule_ai_brief"] = bool(payload["ai_brief"])
                    updated = store.update_settings(patch) if patch else store.settings()
                    en = bool(updated.get("metrics_schedule_enabled", True))
                    tms = metrics.normalize_schedule_times(updated.get("metrics_schedule_times"))
                    return self.reply({
                        **metrics.load_schedule_state(root),
                        "enabled": en,
                        "times": tms,
                        "ai_brief": bool(updated.get("metrics_schedule_ai_brief", True)),
                        "next_run": metrics.next_schedule_run(en, tms),
                    })
                if route_path == "/api/metrics/briefing":
                    return self.reply({"task_id": manager.submit("metrics_briefing", {"trigger": "manual"})}, 202)
                if route_path == "/api/metrics/prediction":
                    return self.reply(metrics.save_prediction(root, payload.get("id", ""), payload.get("boss_prediction", "")))
                if route_path == "/api/prediction/run":
                    vid = str(payload.get("video_id") or "").strip()
                    if not vid:
                        raise ValueError("缺少视频编号")
                    return self.reply({"task_id": manager.submit("prediction_run", {
                        "video_id": vid,
                        "force": bool(payload.get("force", False)),
                        "use_llm": bool(payload.get("use_llm", True)),
                    })}, 202)
                if route_path == "/api/prediction/retrain":
                    return self.reply({"task_id": manager.submit("prediction_retrain", {
                        "refresh_prospective": bool(payload.get("refresh_prospective", False)),
                    })}, 202)
                if route_path == "/api/tikhub/unlock":
                    return self.reply(store.unlock_tikhub(int(payload.get("minutes") or 30)))
                if route_path == "/api/tikhub/lock":
                    return self.reply(store.lock_tikhub())
                if route_path == "/api/pipeline/create":
                    created = pipeline.create_episode_for_store(
                        root,
                        store,
                        title=str(payload.get("title") or "").strip(),
                        topic_id=payload.get("topic_id"),
                        publish_date=str(payload.get("publish_date") or "").strip() or None,
                    )
                    return self.reply(created)
                if route_path == "/api/pipeline/delete-empty":
                    fname = str(payload.get("folder_name") or "").strip()
                    del_res = pipeline.delete_empty_episode(
                        root,
                        stage=str(payload.get("stage") or "producing").strip(),
                        folder_name=fname,
                    )
                    parsed_ep = pipeline._parse_episode_folder(fname)
                    del_vid = f"视频{parsed_ep[0]}" if parsed_ep else ""
                    del_title_nk = re.sub(r"[\s\W_丨]+", "", str(parsed_ep[2] if parsed_ep else "").lower())
                    released = []
                    if del_vid:
                        def _release_topics(topics):
                            changed = False
                            out = []
                            for tp in topics:
                                if str(tp.get("episode_id") or "").strip() != del_vid:
                                    out.append(tp)
                                    continue
                                nxt = dict(tp)
                                nxt["episode_id"] = ""
                                if nxt.get("decision") == "confirmed":
                                    nxt["decision"] = "pending"
                                used = list(nxt.get("used_keywords") or [])
                                if used:
                                    kept_used = [
                                        u for u in used
                                        if not del_title_nk or re.sub(r"[\s\W_丨]+", "", str(u).lower()) != del_title_nk
                                    ]
                                    if len(kept_used) == len(used) and len(used) == 1:
                                        kept_used = []
                                    nxt["used_keywords"] = kept_used
                                nxt["updated_at"] = now()
                                released.append(nxt.get("id"))
                                out.append(nxt)
                                changed = True
                            return (out if changed else None), released
                        released = store.mutate("topics", _release_topics) or []
                    del_res["released_topics"] = released
                    return self.reply(del_res)
                if route_path == "/api/pipeline/pull-feishu":
                    return self.reply(pipeline.pull_feishu_media(
                        root,
                        stage=str(payload.get("stage") or "producing").strip(),
                        folder_name=str(payload.get("folder_name") or "").strip(),
                        items=payload.get("items") or [],
                    ))
                if route_path == "/api/pipeline/open":
                    return self.reply(pipeline.reveal_in_finder(root, payload.get("stage", "producing"), payload.get("folder_name", "")))
                if route_path == "/api/pipeline/save-meta":
                    st = payload.get("stage", "ready")
                    fname = str(payload.get("folder_name") or "").strip()
                    cov_title_arg = str(payload.get("cover_title") or "") if "cover_title" in payload else None
                    cov_confirm_arg = bool(payload.get("confirm_cover")) if "confirm_cover" in payload else None
                    res = pipeline.save_publish_meta(
                        root,
                        stage=st,
                        folder_name=fname,
                        title=str(payload.get("title") or "").strip(),
                        body=str(payload.get("body") or "").strip(),
                        hashtags=str(payload.get("hashtags") or "").strip(),
                        cover_title=cov_title_arg,
                        confirm_cover=cov_confirm_arg,
                    )
                    if st in ("producing", "ready") and not bool(payload.get("skip_prediction", False)):
                        vid = _extract_video_id_from_folder(fname, res)
                        if vid:
                            manager.submit("prediction_run", {"video_id": vid, "force": True, "use_llm": True})
                    return self.reply(res)
                if route_path == "/api/pipeline/approve":
                    fname = str(payload.get("folder_name") or "").strip()
                    if not fname:
                        raise ValueError("缺少期夹名称")
                    res = pipeline.approve_episode(
                        root,
                        folder_name=fname,
                        force=bool(payload.get("force", False)),
                    )
                    vid = _extract_video_id_from_folder(fname, res)
                    if vid:
                        manager.submit("prediction_run", {"video_id": vid, "force": True, "use_llm": True})
                    return self.reply(res)
                if route_path == "/api/pipeline/verify-scheduled":
                    fname = str(payload.get("folder_name") or "").strip()
                    if not fname:
                        raise ValueError("缺少期夹名称")
                    st = str(payload.get("stage") or "ready").strip()
                    plats = payload.get("platforms") if isinstance(payload.get("platforms"), list) else None
                    res = pipeline.verify_scheduled_platforms(
                        root,
                        stage=st,
                        folder_name=fname,
                        title=str(payload.get("title") or "").strip(),
                        platforms=plats,
                    )
                    return self.reply(res)
                if route_path == "/api/pipeline/prefill-platforms":
                    fname = str(payload.get("folder_name") or "").strip()
                    if not fname:
                        raise ValueError("缺少期夹名称")
                    st = str(payload.get("stage") or "ready").strip()
                    force_push = bool(payload.get("force", False))
                    if st == "producing" and not force_push:
                        ep_folder = pipeline._resolve_episode_dir(root, st, fname)
                        pipeline._check_safety_before_move(ep_folder, data_root=root, force_recent=False)
                    plats = payload.get("platforms")
                    if not isinstance(plats, list) or not plats:
                        plats = ["dy", "wx", "xhs", "bili"]
                    return self.reply({"task_id": manager.submit("publish_prefill", {
                        "stage": st,
                        "folder_name": fname,
                        "title": str(payload.get("title") or "").strip(),
                        "body": str(payload.get("body") or "").strip(),
                        "hashtags": str(payload.get("hashtags") or "").strip(),
                        "platforms": [str(p).strip() for p in plats if str(p).strip()],
                        "force_replace": bool(payload.get("force_replace", False)),
                        "declaration": str(payload.get("declaration") or "personal_opinion").strip(),
                        "xhs_ai_note": bool(payload.get("xhs_ai_note", True)),
                        "enable_original": bool(payload.get("enable_original", True)),
                        "wx_hide_location": bool(payload.get("wx_hide_location", True)),
                        "bili_partition": str(payload.get("bili_partition") or "人工智能").strip(),
                        "bili_desc": str(payload.get("bili_desc") or "").strip(),
                        "schedule_at": str(payload.get("schedule_at") or "").strip(),
                        "schedule_jitter": max(0, min(30, int(payload.get("schedule_jitter") or 0))),
                        "platform_schedules": payload.get("platform_schedules") if isinstance(payload.get("platform_schedules"), dict) else {},
                        "auto_submit": bool(payload.get("auto_submit", False)),
                        "skip_scheduled": bool(payload.get("skip_scheduled", True)),
                        "force": force_push,
                    })}, 202)
                if route_path == "/api/pipeline/archive":
                    fname = str(payload.get("folder_name") or "").strip()
                    res = pipeline.archive_published(
                        root,
                        folder_name=fname,
                        publish_date=payload.get("publish_date"),
                        platforms=payload.get("platforms"),
                        template=payload.get("template", "auto"),
                        title_override=payload.get("title"),
                        force=bool(payload.get("force", False)),
                    )
                    vid = _extract_video_id_from_folder(fname, res)
                    if vid:
                        manager.submit("prediction_run", {"video_id": vid, "force": False, "use_llm": True})
                    return self.reply(res)
                return self.reply({"error": "未找到"}, 404)
            except pipeline.RecentWriteNeedsConfirm as e:
                return self.reply({"error": str(e), "can_force": True}, 409)
            except (ValueError, TypeError, KeyError) as e:
                return self.reply({"error": str(e)}, 400)
            except Exception as e:
                return self.reply({"error": f"执行失败：{e}"}, 500)
            finally:
                if store:
                    store.close()

    stop_scheduler = threading.Event()
    _ai_probe_lock = threading.Lock()
    _ai_probe_running = {"busy": False}
    _ai_probe_disabled = os.environ.get("WORKBENCH_DISABLE_AI_PROBE") == "1"

    def _run_ai_probe_async(builder_name: str):
        try:
            info = engines.availability(builder_name)
            if not info.get("installed"):
                return
            prov = info.get("provider") or builder_name
            lbl = info.get("label") or builder_name
            if prov == "none":
                return
            if manager.has_active("connection"):
                return
            started_ts = time.time()
            schema = {"type": "object", "additionalProperties": False, "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}
            try:
                with tempfile.TemporaryDirectory(prefix="ai-media-probe-") as tmpdir:
                    result = engines.run(builder_name, '仅返回JSON：{"ok":true}。不调用工具，不读取文件。', schema, Path(tmpdir), timeout=45)
                if result.get("ok") is not True:
                    raise ValueError(f"{lbl} 未返回有效响应")
                doc = {"status": "success", "provider": prov, "label": lbl, "message": f"{lbl} 自动探活通过", "checked_at": now()}
            except Exception as exc:
                doc = {"status": "failed", "provider": prov, "label": lbl, "message": engines.safe_error(str(exc)), "checked_at": now()}
            # Do not clobber a newer check written by a real business call during the probe
            cur_last = manager.ai_last_test(prov)
            if isinstance(cur_last, dict) and cur_last.get("checked_at"):
                try:
                    cur_dt = datetime.datetime.fromisoformat(str(cur_last["checked_at"]).replace("Z", "+00:00"))
                    if cur_dt.tzinfo is None:
                        cur_dt = cur_dt.replace(tzinfo=datetime.timezone.utc)
                    if cur_dt.timestamp() > started_ts:
                        return
                except (ValueError, TypeError):
                    pass
            if not stop_scheduler.is_set():
                manager.record_service("ai:connection", doc)
        finally:
            with _ai_probe_lock:
                _ai_probe_running["busy"] = False

    def _maybe_probe_ai(builder_name: str):
        if _ai_probe_disabled or not builder_name or builder_name == "none":
            return
        if manager.has_active("connection"):
            return
        info = engines.availability(builder_name)
        if not info.get("installed"):
            return
        prov = info.get("provider") or builder_name
        if not _should_probe_ai(manager.ai_last_test(prov), time.time()):
            return
        with _ai_probe_lock:
            if _ai_probe_running["busy"]:
                return
            _ai_probe_running["busy"] = True
        threading.Thread(target=_run_ai_probe_async, args=(builder_name,), name="ai-conn-probe", daemon=True).start()

    def _scheduler_loop():
        tz_cst = datetime.timezone(datetime.timedelta(hours=8))
        first_wait = 2
        while not stop_scheduler.wait(first_wait):
            first_wait = 20
            store = None
            try:
                try:
                    archived_auto = pipeline.auto_archive_due_episodes(root)
                    if archived_auto:
                        print(json.dumps({"auto_archived": [a.get("to") for a in archived_auto]}, ensure_ascii=False), flush=True)
                except Exception as arch_exc:
                    print(json.dumps({"auto_archive_error": engines.safe_error(str(arch_exc))}, ensure_ascii=False), flush=True)
                store = Store(root, service_sink=manager.record_service)
                cfg = store.settings()
                _maybe_probe_ai(str(cfg.get("builder") or "codebuddy"))
                if not cfg.get("metrics_schedule_enabled", True):
                    continue
                if manager.has_active("metrics_refresh"):
                    continue
                now_dt = datetime.datetime.now(tz_cst)
                times = metrics.normalize_schedule_times(cfg.get("metrics_schedule_times"))
                sched_st = metrics.load_schedule_state(root)
                last_dt = None
                if sched_st.get("last_run_at"):
                    try:
                        parsed_dt = datetime.datetime.fromisoformat(str(sched_st["last_run_at"]).replace("Z", "+00:00"))
                        if parsed_dt.tzinfo is None:
                            parsed_dt = parsed_dt.replace(tzinfo=tz_cst)
                        last_dt = parsed_dt.astimezone(tz_cst)
                    except (ValueError, TypeError):
                        last_dt = None
                for t in times:
                    hh, mm = map(int, t.split(":"))
                    slot_dt = now_dt.replace(hour=hh, minute=mm, second=0, microsecond=0)
                    diff = (now_dt - slot_dt).total_seconds()
                    if 0 <= diff <= 3600:
                        slot_key = slot_dt.strftime("%Y-%m-%d %H:%M")
                        if (
                            sched_st.get("last_trigger") == "manual"
                            and sched_st.get("last_status") == "success"
                            and last_dt
                            and (now_dt - last_dt).total_seconds() < 300
                        ):
                            continue
                        if metrics.claim_schedule_slot(root, slot_key, now_dt=now_dt):
                            manager.submit("metrics_refresh", {
                                "mode": "auto",
                                "trigger": "schedule",
                                "slot": t,
                                "slot_key": slot_key,
                            })
                            break
            except Exception as exc:
                print(json.dumps({"scheduler_error": engines.safe_error(str(exc))}, ensure_ascii=False), flush=True)
            finally:
                if store:
                    store.close()

    def _backfill_topic_first_frames():
        st = None
        try:
            st = Store(root, service_sink=manager.record_service)
            for tp in list(st.all("topics")):
                if stop_scheduler.is_set():
                    break
                if tp.get("first_frame_url"):
                    continue
                refs = tp.get("references") or []
                mat = st.get("materials", refs[0]) if refs else None
                if not mat or not mat.get("video_play_url"):
                    continue
                frame_url = dissect.extract_remote_first_frame(dissect_cache_dir, mat, sec=1.0)
                if frame_url:
                    st.decide(tp["id"], {"first_frame_url": frame_url})
        except Exception:
            pass
        finally:
            if st:
                st.close()

    threading.Thread(target=_backfill_topic_first_frames, name="topic-frame-backfill", daemon=True).start()

    sched_thread = threading.Thread(target=_scheduler_loop, name="metrics-scheduler", daemon=True)
    sched_thread.start()

    class QuietThreadingHTTPServer(ThreadingHTTPServer):
        allow_reuse_address = True

        def handle_error(self, request, client_address):
            exc = sys.exc_info()[1]
            if isinstance(exc, (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError)):
                return
            super().handle_error(request, client_address)

    server = QuietThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(json.dumps({"url": "http://127.0.0.1:" + str(server.server_port), "version": VERSION, "data": str(root), "workspace": str(proj_dir)}, ensure_ascii=False), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop_scheduler.set()
        server.server_close()
        manager.shutdown(wait=False)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--root", required=True)
    p.add_argument("--workspace", default=None)
    p.add_argument("--port", type=int, default=0)
    p.add_argument("--builder", choices=["codex", "codebuddy", "workbuddy", "openai_compat", "none"])
    a = p.parse_args()
    serve(a.root, a.port, a.builder, workspace=a.workspace)
