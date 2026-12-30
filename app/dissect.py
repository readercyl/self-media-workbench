#!/usr/bin/env python3
"""Visual hook clipper, aspect-aware keyframe dissector & media downloader using local ffmpeg/ffprobe."""
import datetime
import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse
from urllib.request import Request, urlopen

FFMPEG = "/opt/homebrew/bin/ffmpeg"
FFPROBE = "/opt/homebrew/bin/ffprobe"
SUPPORTED_VIDEO_EXTS = {".mp4", ".mov", ".m4v"}
SUPPORTED_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
_UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"


def pool_dir(cache_dir: Path) -> Path:
    """Return directory storing standalone pre-episode benchmark videos under data/.ai/benchmarks/."""
    return cache_dir.parent / "benchmarks"


def _safe_filename_part(s: str, max_len: int = 36) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\r\n]+', "", str(s or "")).strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned[:max_len] or "未命名"


def _load_meta_with_cache(key: str, cache_dir: Path) -> tuple:
    sheet_path = cache_dir / f"sheet_{key}.jpg"
    hook_path = cache_dir / f"hook_{key}.mp4"
    meta_path = cache_dir / f"meta_{key}.json"
    meta = None
    if meta_path.is_file():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            for f in (meta.get("frames") or []):
                if isinstance(f, dict) and str(f.get("url", "")).startswith("/api/next/cache/"):
                    f["url"] = f["url"].replace("/api/next/cache/", "/api/cache/", 1)
            if hook_path.is_file():
                meta["hook_clip_url"] = f"/api/cache/hook_{key}.mp4"
            else:
                meta.pop("hook_clip_url", None)
        except Exception:
            meta = None
    return (sheet_path.is_file() or hook_path.is_file()) and meta is not None, meta


def time_iso() -> str:
    return datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S")


def _orientation_of(w: int, h: int) -> str:
    if w > 0 and h > 0:
        if w > h:
            return "landscape"
        if h > w:
            return "portrait"
        return "square"
    return "portrait"


def _parse_bm_filename(stem: str) -> tuple:
    parts = stem.split("-", 2)
    if len(parts) >= 3:
        return parts[0], parts[1], parts[2]
    if len(parts) == 2:
        return parts[0], "", parts[1]
    return "未知博主", "", stem


def _build_benchmark_item(
    media_path: Path,
    cache_dir: Path,
    *,
    scope: str,
    episode: str,
    stage: str,
    author: str,
    date_str: str,
    title: str,
    topic_id: str = "",
    material_id: str = "",
    cover_only: bool = False,
) -> Dict[str, Any]:
    key = hashlib.sha1(str(media_path.resolve()).encode("utf-8")).hexdigest()[:12]
    if cover_only:
        cover = media_path
        has_sheet, meta, hook_ok = False, None, False
        width, height, orientation = 0, 0, "portrait"
    else:
        cover = None
        for ext in (".jpg", ".jpeg", ".png", ".webp"):
            cand = media_path.with_suffix(ext)
            if cand.is_file():
                cover = cand
                break
        has_sheet, meta = _load_meta_with_cache(key, cache_dir)
        hook_ok = (cache_dir / f"hook_{key}.mp4").is_file()
        width = int((meta or {}).get("width") or 0)
        height = int((meta or {}).get("height") or 0)
        orientation = str((meta or {}).get("orientation") or _orientation_of(width, height))
    frames_ok = bool(meta and isinstance(meta.get("frames"), list) and len(meta.get("frames") or []) > 0)
    dissected_ok = bool(not cover_only and (hook_ok or has_sheet) and frames_ok)
    return {
        "id": key,
        "scope": scope,
        "topic_id": topic_id,
        "material_id": material_id,
        "episode": episode,
        "stage": stage,
        "filename": media_path.name,
        "author": author,
        "date": date_str,
        "title": title,
        "has_video": not cover_only,
        "size_mb": round(media_path.stat().st_size / (1024 * 1024), 2 if cover_only else 1),
        "mp4_path": "" if cover_only else str(media_path),
        "cover_path": str(cover) if cover else "",
        "has_sheet": has_sheet,
        "has_hook_clip": hook_ok,
        "dissected": dissected_ok,
        "hook_clip_url": f"/api/cache/hook_{key}.mp4" if hook_ok else "",
        "sheet_url": f"/api/cache/sheet_{key}.jpg" if (not cover_only and (cache_dir / f"sheet_{key}.jpg").is_file()) else "",
        "cover_url": f"/api/media/bm-cover/{key}" if cover else "",
        "video_url": "" if cover_only else f"/api/media/bm-video/{key}",
        "width": width,
        "height": height,
        "orientation": orientation,
        "meta": meta,
    }


def scan_local_benchmarks(project_dir: Path, cache_dir: Path) -> List[Dict[str, Any]]:
    """Scan all local benchmark videos from standalone pre-episode pool and episode folders."""
    items: List[Dict[str, Any]] = []

    pdir = pool_dir(cache_dir)
    if pdir.is_dir():
        videos = [
            p for p in sorted(pdir.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True)
            if p.is_file() and p.suffix.lower() in SUPPORTED_VIDEO_EXTS
        ]
        for mp4 in videos:
            sidecar_path = mp4.with_suffix(".json")
            sidecar = {}
            if sidecar_path.is_file():
                try:
                    sidecar = json.loads(sidecar_path.read_text(encoding="utf-8"))
                except Exception:
                    sidecar = {}
            items.append(_build_benchmark_item(
                mp4, cache_dir,
                scope="topic",
                episode="选题待立项",
                stage="topic",
                author=str(sidecar.get("author") or "待补充作者"),
                date_str=str(sidecar.get("captured_at") or "")[:10],
                title=str(sidecar.get("title") or mp4.stem),
                topic_id=str(sidecar.get("topic_id") or ""),
                material_id=str(sidecar.get("material_id") or ""),
            ))

    for stage_dir in ("生产中", "已发布"):
        base = project_dir / stage_dir
        if not base.is_dir():
            continue
        for ep in sorted(base.iterdir(), key=lambda p: p.name, reverse=True):
            if not ep.is_dir() or ep.name.startswith("."):
                continue
            bm_dir = ep / "对标原片"
            if not bm_dir.is_dir():
                continue
            vids = sorted(
                p for p in bm_dir.iterdir()
                if p.is_file() and p.suffix.lower() in SUPPORTED_VIDEO_EXTS
            )
            video_stems = {p.stem for p in vids}
            for mp4 in vids:
                author, date_str, title = _parse_bm_filename(mp4.stem)
                items.append(_build_benchmark_item(
                    mp4, cache_dir,
                    scope="episode",
                    episode=ep.name,
                    stage=stage_dir,
                    author=author,
                    date_str=date_str,
                    title=title,
                ))
            imgs = sorted(
                p for p in bm_dir.iterdir()
                if p.is_file() and p.suffix.lower() in SUPPORTED_IMAGE_EXTS and p.stem not in video_stems
            )
            for img in imgs:
                author, date_str, title = _parse_bm_filename(img.stem)
                items.append(_build_benchmark_item(
                    img, cache_dir,
                    scope="episode",
                    episode=ep.name,
                    stage=stage_dir,
                    author=author,
                    date_str=date_str,
                    title=title,
                    cover_only=True,
                ))
    return items


def _candidate_video_urls(raw_url: str) -> List[str]:
    u = str(raw_url or "").strip()
    if not u.startswith(("http://", "https://")):
        return []
    parsed = urlparse(u)
    host = (parsed.hostname or "").lower()
    path = parsed.path or ""
    out: List[str] = [u]
    # Only try XHS CDN mirror fallback for actual xhscdn URLs.
    if host.endswith("xhscdn.com") and path.startswith("/"):
        for mirror in ("https://sns-video-bd.xhscdn.com", "https://sns-video-hw.xhscdn.com"):
            cand = f"{mirror}{path}"
            if cand not in out:
                out.append(cand)
    return out


def _candidate_cover_urls(raw_url: str) -> List[str]:
    u = str(raw_url or "").strip()
    if not u.startswith(("http://", "https://")):
        return []
    parsed = urlparse(u)
    out = [u]
    if parsed.query:
        clean_u = f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
        if clean_u not in out:
            out.append(clean_u)
    return out


def _download_from_candidates(
    urls: List[str],
    dest_no_ext: Path,
    default_ext: str,
    min_bytes: int,
    allowed_prefixes: tuple,
    timeout: int = 45,
    max_bytes: int = 300 * 1024 * 1024,
) -> Optional[Path]:
    last_err = ""
    for url in urls:
        tmp = dest_no_ext.with_name(f".{dest_no_ext.name}.{os.getpid()}.dl.tmp")
        try:
            req = Request(url, headers={"User-Agent": _UA, "Accept": "*/*"})
            with urlopen(req, timeout=timeout) as resp:
                status = getattr(resp, "status", 200)
                if status not in (200, 206):
                    last_err = f"HTTP {status}"
                    continue
                ctype = str(resp.headers.get("Content-Type") or "").lower()
                if ctype.startswith("text/html") or (allowed_prefixes and not any(ctype.startswith(p) for p in allowed_prefixes)):
                    last_err = f"非预期类型 {ctype or 'unknown'}"
                    continue
                ext = default_ext
                if "image/png" in ctype:
                    ext = ".png"
                elif "image/webp" in ctype:
                    ext = ".webp"
                elif "image/jpeg" in ctype or "image/jpg" in ctype:
                    ext = ".jpg"
                elif "video/quicktime" in ctype:
                    ext = ".mov"
                total = 0
                with tmp.open("wb") as fh:
                    while True:
                        chunk = resp.read(128 * 1024)
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > max_bytes:
                            raise ValueError(f"文件超过大小上限（>{max_bytes // (1024 * 1024)}MB）")
                        fh.write(chunk)
                if total < min_bytes:
                    tmp.unlink(missing_ok=True)
                    last_err = f"文件过小（{total} B）"
                    continue
                final_path = dest_no_ext.with_suffix(ext)
                tmp.replace(final_path)
                return final_path
        except Exception as e:
            last_err = str(e)
            tmp.unlink(missing_ok=True)
    if last_err:
        raise ValueError(last_err)
    return None


def download_material_media(
    project_dir: Path,
    cache_dir: Path,
    topic: Optional[Dict[str, Any]] = None,
    material: Optional[Dict[str, Any]] = None,
    episode_dir: Optional[Path] = None,
    force: bool = False,
) -> Dict[str, Any]:
    """Download remote benchmark video and cover from material metadata into local cache or episode folder."""
    if not material:
        raise ValueError("当前选题缺少关联对标素材，请手动上传本地视频")
    title = _safe_filename_part((topic or {}).get("title") or material.get("title") or "对标素材", 28)
    author = _safe_filename_part(material.get("author") or "对标参考", 20)
    date_tag = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).strftime("%Y%m%d")
    topic_id = str((topic or {}).get("id") or "")
    mat_id = str(material.get("id") or "")

    existing_mp4: Optional[Path] = None
    if episode_dir and episode_dir.is_dir():
        bm_dir = episode_dir / "对标原片"
        bm_dir.mkdir(parents=True, exist_ok=True)
        vids = sorted(p for p in bm_dir.iterdir() if p.is_file() and p.suffix.lower() in SUPPORTED_VIDEO_EXTS)
        if vids and not force:
            existing_mp4 = vids[0]
        dest_no_ext = existing_mp4.with_suffix("") if existing_mp4 else (bm_dir / f"{author}-{date_tag}-{title}")
    else:
        pdir = pool_dir(cache_dir)
        pdir.mkdir(parents=True, exist_ok=True)
        uid = hashlib.sha1((topic_id or mat_id or title).encode("utf-8")).hexdigest()[:8]
        for old_json in pdir.glob("*.json"):
            try:
                sc = json.loads(old_json.read_text(encoding="utf-8"))
                if (topic_id and sc.get("topic_id") == topic_id) or (not topic_id and mat_id and sc.get("material_id") == mat_id):
                    cand = next((old_json.with_suffix(e) for e in SUPPORTED_VIDEO_EXTS if old_json.with_suffix(e).is_file()), None)
                    if cand and not force:
                        existing_mp4 = cand
                        break
                    if force:
                        if cand:
                            cand.unlink(missing_ok=True)
                        for ce in (".jpg", ".jpeg", ".png", ".webp"):
                            old_json.with_suffix(ce).unlink(missing_ok=True)
                        old_json.unlink(missing_ok=True)
            except Exception:
                pass
        dest_no_ext = existing_mp4.with_suffix("") if existing_mp4 else (pdir / f"bm_{uid}_{_safe_filename_part(title, 20)}")

    errors: List[str] = []
    video_path = existing_mp4
    video_downloaded = False
    if not video_path:
        vid_urls = _candidate_video_urls(material.get("video_play_url") or "")
        if not vid_urls:
            errors.append("该素材未采集到视频直链")
        else:
            try:
                video_path = _download_from_candidates(
                    vid_urls, dest_no_ext, ".mp4", 8192, ("video/", "application/octet-stream"), timeout=60,
                )
                video_downloaded = bool(video_path)
            except Exception as e:
                errors.append(f"原视频下载失败（{e}）")

    existing_cover = next((dest_no_ext.with_suffix(e) for e in (".jpg", ".jpeg", ".png", ".webp") if dest_no_ext.with_suffix(e).is_file()), None)
    cover_path = existing_cover
    cover_downloaded = False
    if not cover_path or force:
        cov_urls = _candidate_cover_urls(material.get("cover_url") or "")
        if cov_urls:
            try:
                cover_path = _download_from_candidates(
                    cov_urls, dest_no_ext, ".jpg", 1024, ("image/", "application/octet-stream"), timeout=25,
                )
                cover_downloaded = bool(cover_path)
            except Exception as e:
                errors.append(f"原封面下载失败（{e}）")

    if video_path and not cover_path and Path(FFMPEG).is_file():
        poster = video_path.with_suffix(".jpg")
        subprocess.run(
            [FFMPEG, "-y", "-v", "error", "-ss", "0.2", "-i", str(video_path), "-frames:v", "1", "-vf", "scale='min(720,iw)':-2", "-q:v", "2", str(poster)],
            capture_output=True, text=True, timeout=15, check=False,
        )
        if poster.is_file():
            cover_path = poster

    if not video_path:
        msg = "；".join(errors) if errors else "未获取到可下载原片，请点原帖查看或本地上传 .mp4"
        raise ValueError(msg)

    if not (episode_dir and episode_dir.is_dir()):
        sidecar = {
            "topic_id": topic_id,
            "material_id": mat_id,
            "title": str((topic or {}).get("title") or material.get("title") or title),
            "author": str(material.get("author") or "待补充作者"),
            "source_url": str(material.get("url") or ""),
            "cover_source_url": str(material.get("cover_url") or ""),
            "video_source_url": str(material.get("video_play_url") or ""),
            "captured_at": time_iso(),
        }
        video_path.with_suffix(".json").write_text(json.dumps(sidecar, ensure_ascii=False, indent=2), encoding="utf-8")

    new_key = hashlib.sha1(str(video_path.resolve()).encode("utf-8")).hexdigest()[:12]
    items = scan_local_benchmarks(project_dir, cache_dir)
    found = next((x for x in items if x["id"] == new_key), None)
    if not found:
        raise ValueError("视频已保存但索引失败，请刷新重试")
    return {
        "benchmark": found,
        "video_downloaded": video_downloaded,
        "cover_downloaded": cover_downloaded,
        "reused_existing": bool(existing_mp4),
        "warnings": errors,
    }


def save_uploaded_benchmark(
    project_dir: Path,
    cache_dir: Path,
    raw_bytes,
    filename: str = "",
    topic: Optional[Dict[str, Any]] = None,
    material: Optional[Dict[str, Any]] = None,
    episode_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Save an uploaded local benchmark video (bytes or Path) without destroying prior media before replace succeeds."""
    src_path = Path(raw_bytes) if isinstance(raw_bytes, (str, Path)) else None
    if src_path is not None:
        if not src_path.is_file() or src_path.stat().st_size == 0:
            raise ValueError("上传的视频文件为空")
    elif not raw_bytes:
        raise ValueError("上传的视频文件为空")
    ext = Path(filename or "benchmark.mp4").suffix.lower()
    if ext not in SUPPORTED_VIDEO_EXTS:
        raise ValueError("仅支持 .mp4 / .mov / .m4v 本地视频文件")

    title = _safe_filename_part((topic or {}).get("title") or (material or {}).get("title") or Path(filename).stem, 32)
    author = _safe_filename_part((material or {}).get("author") or "对标参考", 20)
    date_tag = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).strftime("%Y%m%d")

    def _write_upload(dest_file: Path):
        tmp_f = dest_file.with_name(f".{dest_file.name}.{os.getpid()}.tmp")
        try:
            if src_path is not None:
                shutil.copyfile(src_path, tmp_f)
            else:
                tmp_f.write_bytes(raw_bytes)
            tmp_f.replace(dest_file)
        except Exception:
            tmp_f.unlink(missing_ok=True)
            raise

    if episode_dir and episode_dir.is_dir():
        bm_dir = episode_dir / "对标原片"
        bm_dir.mkdir(parents=True, exist_ok=True)
        out_name = f"{author}-{date_tag}-{title}{ext}"
        dest = bm_dir / out_name
        _write_upload(dest)
        poster = dest.with_suffix(".jpg")
    else:
        pdir = pool_dir(cache_dir)
        pdir.mkdir(parents=True, exist_ok=True)
        topic_id = str((topic or {}).get("id") or "")
        uid = hashlib.sha1((topic_id or title).encode("utf-8")).hexdigest()[:8]
        stem = f"bm_{uid}_{_safe_filename_part(title, 20)}"
        dest = pdir / f"{stem}{ext}"
        _write_upload(dest)
        poster = dest.with_suffix(".jpg")
        # Only prune OTHER stale standalone files for the same topic AFTER the new file is safely on disk.
        if topic_id:
            for old_json in pdir.glob("*.json"):
                if old_json == dest.with_suffix(".json"):
                    continue
                try:
                    sc = json.loads(old_json.read_text(encoding="utf-8"))
                    if sc.get("topic_id") == topic_id:
                        for oe in SUPPORTED_VIDEO_EXTS:
                            old_json.with_suffix(oe).unlink(missing_ok=True)
                        for ce in (".jpg", ".jpeg", ".png", ".webp"):
                            old_json.with_suffix(ce).unlink(missing_ok=True)
                        old_json.unlink(missing_ok=True)
                except Exception:
                    pass
        sidecar = {
            "topic_id": topic_id,
            "material_id": str((material or {}).get("id") or ((topic or {}).get("references") or [""])[0]),
            "title": str((topic or {}).get("title") or (material or {}).get("title") or title),
            "author": str((material or {}).get("author") or "待补充作者"),
            "source_url": str((material or {}).get("url") or ""),
            "captured_at": time_iso(),
        }
        tmp_sc = dest.with_suffix(".json.tmp")
        tmp_sc.write_text(json.dumps(sidecar, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp_sc.replace(dest.with_suffix(".json"))

    if material and material.get("cover_url") and not next((dest.with_suffix(e) for e in (".jpg", ".jpeg", ".png", ".webp") if dest.with_suffix(e).is_file()), None):
        try:
            _download_from_candidates(
                _candidate_cover_urls(material["cover_url"]),
                dest.with_suffix(""),
                ".jpg",
                1024,
                ("image/", "application/octet-stream"),
                timeout=20,
            )
        except Exception:
            pass

    if Path(FFMPEG).is_file() and not next((dest.with_suffix(e) for e in (".jpg", ".jpeg", ".png", ".webp") if dest.with_suffix(e).is_file()), None):
        subprocess.run(
            [FFMPEG, "-y", "-v", "error", "-ss", "0.2", "-i", str(dest), "-frames:v", "1", "-vf", "scale='min(720,iw)':-2", "-q:v", "2", str(poster)],
            capture_output=True, text=True, timeout=15, check=False,
        )

    new_key = hashlib.sha1(str(dest.resolve()).encode("utf-8")).hexdigest()[:12]
    items = scan_local_benchmarks(project_dir, cache_dir)
    found = next((x for x in items if x["id"] == new_key), None)
    if not found:
        raise ValueError("视频保存后未能索引，请重试")
    return found


def promote_benchmark_to_episode(
    project_dir: Path,
    cache_dir: Path,
    topic: Dict[str, Any],
    ep_folder_name: str,
    ep_stage_dir: str = "生产中",
    author_hint: str = "",
) -> Optional[str]:
    """Move standalone pre-episode benchmark video & dissection cache into newly created episode folder."""
    pdir = pool_dir(cache_dir)
    if not pdir.is_dir():
        return None

    topic_id = str(topic.get("id") or "")
    bm_id = str(topic.get("bm_id") or "")
    target_src = None
    for p in pdir.iterdir():
        if not p.is_file() or p.suffix.lower() not in SUPPORTED_VIDEO_EXTS:
            continue
        k = hashlib.sha1(str(p.resolve()).encode("utf-8")).hexdigest()[:12]
        if bm_id and k == bm_id:
            target_src = p
            break
        side = p.with_suffix(".json")
        if side.is_file() and topic_id:
            try:
                sc = json.loads(side.read_text(encoding="utf-8"))
                if sc.get("topic_id") == topic_id:
                    target_src = p
                    break
            except Exception:
                pass

    if not target_src:
        return None

    old_key = hashlib.sha1(str(target_src.resolve()).encode("utf-8")).hexdigest()[:12]
    side_data = {}
    side_path = target_src.with_suffix(".json")
    if side_path.is_file():
        try:
            side_data = json.loads(side_path.read_text(encoding="utf-8"))
        except Exception:
            side_data = {}

    author = _safe_filename_part(author_hint or side_data.get("author") or "对标参考", 20)
    title = _safe_filename_part(topic.get("title") or side_data.get("title") or target_src.stem, 28)
    date_tag = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).strftime("%Y%m%d")

    ep_bm_dir = project_dir / ep_stage_dir / ep_folder_name / "对标原片"
    ep_bm_dir.mkdir(parents=True, exist_ok=True)
    dest_mp4 = ep_bm_dir / f"{author}-{date_tag}-{title}{target_src.suffix.lower()}"
    shutil.move(str(target_src), str(dest_mp4))

    for ext in (".jpg", ".jpeg", ".png", ".webp"):
        old_cover = target_src.with_suffix(ext)
        if old_cover.is_file():
            shutil.move(str(old_cover), str(dest_mp4.with_suffix(ext)))
            break
    side_path.unlink(missing_ok=True)

    new_key = hashlib.sha1(str(dest_mp4.resolve()).encode("utf-8")).hexdigest()[:12]
    if new_key != old_key:
        old_sheet = cache_dir / f"sheet_{old_key}.jpg"
        new_sheet = cache_dir / f"sheet_{new_key}.jpg"
        if old_sheet.is_file():
            shutil.move(str(old_sheet), str(new_sheet))
        old_hook = cache_dir / f"hook_{old_key}.mp4"
        new_hook = cache_dir / f"hook_{new_key}.mp4"
        if old_hook.is_file():
            shutil.move(str(old_hook), str(new_hook))
        old_frames = cache_dir / f"frames_{old_key}"
        new_frames = cache_dir / f"frames_{new_key}"
        if old_frames.is_dir():
            if new_frames.exists():
                shutil.rmtree(new_frames)
            shutil.move(str(old_frames), str(new_frames))
        old_meta = cache_dir / f"meta_{old_key}.json"
        new_meta = cache_dir / f"meta_{new_key}.json"
        if old_meta.is_file():
            try:
                m = json.loads(old_meta.read_text(encoding="utf-8"))
                for f in (m.get("frames") or []):
                    if isinstance(f, dict) and isinstance(f.get("url"), str):
                        f["url"] = f["url"].replace(f"frames_{old_key}/", f"frames_{new_key}/")
                if m.get("hook_clip_url"):
                    m["hook_clip_url"] = f"/api/cache/hook_{new_key}.mp4"
                new_meta.write_text(json.dumps(m, ensure_ascii=False, indent=2), encoding="utf-8")
                old_meta.unlink(missing_ok=True)
            except Exception:
                shutil.move(str(old_meta), str(new_meta))
    return new_key


def probe_video(mp4_path: Path) -> Dict[str, Any]:
    cmd = [
        FFPROBE, "-v", "error",
        "-show_entries", "format=duration,size,bit_rate:stream=codec_type,codec_name,width,height,r_frame_rate",
        "-of", "json", str(mp4_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=20, check=True)
    raw = json.loads(res.stdout or "{}")
    fmt = raw.get("format") or {}
    streams = raw.get("streams") or []
    vstream = next((s for s in streams if s.get("codec_type") == "video"), {})
    astream = next((s for s in streams if s.get("codec_type") == "audio"), {})
    duration = round(float(fmt.get("duration") or 0), 2)
    fps = 30.0
    rfr = str(vstream.get("r_frame_rate") or "30/1")
    if "/" in rfr:
        a, b = rfr.split("/", 1)
        try:
            fps = round(float(a) / max(1.0, float(b)), 2)
        except Exception:
            fps = 30.0
    return {
        "duration_sec": duration,
        "width": int(vstream.get("width") or 0),
        "height": int(vstream.get("height") or 0),
        "fps": fps,
        "video_codec": vstream.get("codec_name") or "",
        "audio_codec": astream.get("codec_name") or "",
        "has_audio": bool(astream),
        "size_mb": round(int(fmt.get("size") or mp4_path.stat().st_size) / (1024 * 1024), 1),
    }


def _sample_hook_timestamps(dur: float) -> List[Dict[str, Any]]:
    """Sample 3 golden hook keyframes at 0.2s, 1.5s, and 2.8s (clamped safely for short clips)."""
    dur = max(0.6, dur)
    raw_pts = [0.2, 1.5, 2.8] if dur >= 3.0 else [min(0.2, dur * 0.15), round(dur * 0.5, 1), max(0.3, round(dur - 0.15, 1))]
    labels = ("0.2s 首帧钩子", "1.5s 留人窗口", "2.8s 前3s收束")
    out = []
    for idx, t in enumerate(raw_pts):
        clamped = round(min(max(0.1, t), max(0.2, dur - 0.1)), 1)
        out.append({"index": idx, "sec": clamped, "tag": labels[idx], "is_hook": True})
    return out


def migrate_dir_cache_keys(cache_dir: Path, old_dir: Path, new_dir: Path) -> int:
    """Migrate dissect_cache artifacts when an episode folder moves across stages."""
    bm_dir = new_dir / "对标原片"
    if not cache_dir.is_dir() or not bm_dir.is_dir():
        return 0
    old_bm_base = old_dir / "对标原片"
    moved = 0
    for f in bm_dir.iterdir():
        if not f.is_file() or f.suffix.lower() not in SUPPORTED_VIDEO_EXTS:
            continue
        old_key = hashlib.sha1(str((old_bm_base / f.name).resolve()).encode("utf-8")).hexdigest()[:12]
        new_key = hashlib.sha1(str(f.resolve()).encode("utf-8")).hexdigest()[:12]
        if old_key == new_key:
            continue
        for prefix, ext in (("sheet_", ".jpg"), ("hook_", ".mp4"), ("meta_", ".json")):
            src_a = cache_dir / f"{prefix}{old_key}{ext}"
            dst_a = cache_dir / f"{prefix}{new_key}{ext}"
            if src_a.is_file() and not dst_a.exists():
                shutil.move(str(src_a), str(dst_a))
                moved += 1
        old_frames = cache_dir / f"frames_{old_key}"
        new_frames = cache_dir / f"frames_{new_key}"
        if old_frames.is_dir() and not new_frames.exists():
            shutil.move(str(old_frames), str(new_frames))
            moved += 1
        meta_p = cache_dir / f"meta_{new_key}.json"
        if meta_p.is_file():
            try:
                m = json.loads(meta_p.read_text(encoding="utf-8"))
                m["hook_clip_url"] = f"/api/cache/hook_{new_key}.mp4"
                for fr in m.get("frames") or []:
                    if isinstance(fr, dict) and isinstance(fr.get("url"), str):
                        fr["url"] = fr["url"].replace(f"frames_{old_key}", f"frames_{new_key}")
                tmp_m = meta_p.with_suffix(".json.tmp")
                tmp_m.write_text(json.dumps(m, ensure_ascii=False, indent=2), encoding="utf-8")
                tmp_m.replace(meta_p)
            except Exception:
                pass
    return moved


def dissect_benchmark(project_dir: Path, cache_dir: Path, bm_id: str) -> Dict[str, Any]:
    """Extract standalone 0-3s hook MP4 clip + aspect-aware 3 hook frames (0.2s/1.5s/2.8s) + pacing cues."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    items = scan_local_benchmarks(project_dir, cache_dir)
    target = next((x for x in items if x["id"] == bm_id), None)
    if not target:
        raise ValueError(f"未找到本地对标原片：{bm_id}")
    if not target.get("mp4_path"):
        raise ValueError("该对标仅含封面图片，无本地原视频可拆解")
    mp4 = Path(target["mp4_path"])
    meta = probe_video(mp4)
    dur = max(0.6, float(meta["duration_sec"] or 10.0))
    width = int(meta.get("width") or 0)
    height = int(meta.get("height") or 0)
    orientation = _orientation_of(width, height)

    # 1. Standalone 0-3s hook video clip (exact timing, faststart for instant browser looping)
    hook_dur = round(min(3.0, dur), 2)
    hook_path = cache_dir / f"hook_{bm_id}.mp4"
    hook_tmp = cache_dir / f".hook_{bm_id}.tmp.mp4"
    hook_cmd = [
        FFMPEG, "-y", "-v", "error",
        "-ss", "0", "-t", str(hook_dur),
        "-i", str(mp4),
        "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
    ]
    if meta.get("has_audio"):
        hook_cmd += ["-c:a", "aac", "-b:a", "128k"]
    else:
        hook_cmd += ["-an"]
    hook_cmd += ["-movflags", "+faststart", str(hook_tmp)]
    subprocess.run(hook_cmd, capture_output=True, text=True, timeout=60, check=True)
    hook_tmp.replace(hook_path)

    # 2. Extract 3 aspect-preserving golden hook keyframes directly from the 3s hook clip (avoids 3 full source seeks).
    frames_dir = cache_dir / f"frames_{bm_id}"
    frames_dir.mkdir(parents=True, exist_ok=True)
    for stale in frames_dir.glob("f*.jpg"):
        stale.unlink(missing_ok=True)
    timestamps = _sample_hook_timestamps(dur)
    frames_meta = []
    for pt in timestamps:
        fname = f"f{pt['index']:02d}.jpg"
        fpath = frames_dir / fname
        seek_sec = min(float(pt["sec"]), max(0.0, hook_dur - 0.08))
        cmd = [
            FFMPEG, "-y", "-v", "error",
            "-ss", f"{seek_sec:.3f}",
            "-i", str(hook_path),
            "-frames:v", "1",
            "-vf", "scale='min(720,iw)':-2",
            "-q:v", "2",
            str(fpath),
        ]
        subprocess.run(cmd, capture_output=True, text=True, timeout=20, check=True)
        if not fpath.is_file() or fpath.stat().st_size == 0:
            raise ValueError(f"抽帧失败（{seek_sec:.2f}s 未输出有效画面）")
        frames_meta.append({
            **pt,
            "url": f"/api/cache/frames_{bm_id}/{fname}",
        })

    orientation_hint = {
        "landscape": "横版原片，竖屏成片需裁切或上下留白排版",
        "square": "方版原片，竖屏上下补标题与字幕区",
    }.get(orientation, "竖版原片，可直接参考构图")
    pace_tag = "快节奏短爆款" if dur <= 45 else ("中节奏干货" if dur <= 120 else "深度长口播")
    route_hint = "可直走实拍/混剪快线" if orientation == "portrait" else "建议画中画或动效重构竖屏"

    meta["orientation"] = orientation
    meta["orientation_hint"] = orientation_hint
    meta["hook_clip_url"] = f"/api/cache/hook_{bm_id}.mp4"
    meta["hook_duration_sec"] = hook_dur
    meta["grid"] = "0–3s 黄金切片 + 三联关键帧（0.2s / 1.5s / 2.8s）"
    meta["pace_tag"] = pace_tag
    meta["route_hint"] = route_hint
    meta["frames"] = frames_meta
    meta["dissected_at"] = time_iso()

    meta_path = cache_dir / f"meta_{bm_id}.json"
    meta_tmp = cache_dir / f".meta_{bm_id}.tmp.json"
    meta_tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    meta_tmp.replace(meta_path)

    return {
        "id": bm_id,
        "title": target["title"],
        "author": target["author"],
        "hook_clip_url": meta["hook_clip_url"],
        "sheet_url": "",
        "meta": meta,
    }


def cleanup_topic_benchmark_cache(cache_dir: Path, topic_id: str = "", bm_id: str = "") -> dict:
    """Delete standalone downloaded benchmark video/cover/sidecar and dissect cache for a topic.

    Only touches pre-episode files under data/.ai/benchmarks/ and their matching dissect_cache entries;
    never touches episode folders under 生产中 / 已发布.
    """
    tid = str(topic_id or "").strip()
    bid = str(bm_id or "").strip()
    pdir = pool_dir(cache_dir)
    removed_files = []
    keys_to_clean = set()
    if pdir.is_dir() and (tid or bid):
        for sidecar in list(pdir.glob("*.json")):
            try:
                info = json.loads(sidecar.read_text(encoding="utf-8"))
            except Exception:
                info = {}
            stem = sidecar.stem
            media_candidates = [
                sidecar.with_suffix(ext)
                for ext in (*SUPPORTED_VIDEO_EXTS, *SUPPORTED_IMAGE_EXTS)
                if sidecar.with_suffix(ext).is_file()
            ]
            cand_keys = {
                hashlib.sha1(str(p.resolve()).encode("utf-8")).hexdigest()[:12]
                for p in media_candidates
            }
            matched = (tid and str(info.get("topic_id") or "").strip() == tid) or (bid and bid in cand_keys)
            if not matched:
                continue
            keys_to_clean.update(cand_keys)
            for p in [*media_candidates, sidecar]:
                try:
                    p.unlink(missing_ok=True)
                    removed_files.append(p.name)
                except Exception:
                    pass
    if cache_dir.is_dir() and keys_to_clean:
        for k in keys_to_clean:
            frames_dir = cache_dir / f"frames_{k}"
            if frames_dir.is_dir():
                shutil.rmtree(frames_dir, ignore_errors=True)
            for fname in (f"hook_{k}.mp4", f"meta_{k}.json", f"sheet_{k}.jpg"):
                try:
                    (cache_dir / fname).unlink(missing_ok=True)
                except Exception:
                    pass
    return {"removed_files": removed_files, "cleaned_keys": sorted(keys_to_clean)}


def _clean_cache_key(cache_dir: Path, key: str) -> List[str]:
    removed = []
    if not key or not cache_dir.is_dir():
        return removed
    frames_dir = cache_dir / f"frames_{key}"
    if frames_dir.is_dir():
        shutil.rmtree(frames_dir, ignore_errors=True)
        removed.append(frames_dir.name)
    for fname in (f"hook_{key}.mp4", f"meta_{key}.json", f"sheet_{key}.jpg"):
        fp = cache_dir / fname
        if fp.exists():
            try:
                fp.unlink(missing_ok=True)
                removed.append(fname)
            except Exception:
                pass
    return removed


def _is_under(path: Path, base: Path) -> bool:
    try:
        path.resolve().relative_to(base.resolve())
        return True
    except ValueError:
        return False


def delete_benchmark_media(
    project_dir: Path,
    cache_dir: Path,
    topic_id: str = "",
    bm_id: str = "",
    delete_project_file: bool = False,
) -> dict:
    """Delete standalone benchmark media/cache, and optionally an episode's 对标原片 file when explicitly confirmed."""
    tid = str(topic_id or "").strip()
    bid = str(bm_id or "").strip()
    base_res = cleanup_topic_benchmark_cache(cache_dir, topic_id=tid, bm_id=bid)
    removed_files = list(base_res.get("removed_files") or [])
    cleaned_keys = set(base_res.get("cleaned_keys") or [])
    in_project = False
    episode_name = ""
    deleted_project_file = False

    if bid:
        items = scan_local_benchmarks(project_dir, cache_dir)
        target = next((x for x in items if x["id"] == bid), None)
        if target:
            mp4_raw = target.get("mp4_path") or ""
            mp4_path = Path(mp4_raw) if mp4_raw else None
            if target.get("scope") == "episode":
                in_project = True
                episode_name = str(target.get("episode") or "")
                stage_name = str(target.get("stage") or "")
                if delete_project_file and mp4_path and stage_name in ("生产中", "已发布") and episode_name:
                    allowed_dir = project_dir / stage_name / episode_name / "对标原片"
                    if _is_under(mp4_path, allowed_dir):
                        stem = mp4_path.stem
                        for ext in (*SUPPORTED_VIDEO_EXTS, *SUPPORTED_IMAGE_EXTS, ".json"):
                            cand = allowed_dir / f"{stem}{ext}"
                            if cand.is_file() and _is_under(cand, allowed_dir):
                                try:
                                    cand.unlink(missing_ok=True)
                                    removed_files.append(cand.name)
                                    if cand == mp4_path:
                                        deleted_project_file = True
                                except Exception:
                                    pass
                        removed_files.extend(_clean_cache_key(cache_dir, bid))
                        cleaned_keys.add(bid)
            elif target.get("scope") == "topic" and mp4_path:
                allowed_dir = pool_dir(cache_dir)
                if _is_under(mp4_path, allowed_dir):
                    stem = mp4_path.stem
                    for ext in (*SUPPORTED_VIDEO_EXTS, *SUPPORTED_IMAGE_EXTS, ".json"):
                        cand = allowed_dir / f"{stem}{ext}"
                        if cand.is_file() and _is_under(cand, allowed_dir):
                            try:
                                cand.unlink(missing_ok=True)
                                removed_files.append(cand.name)
                            except Exception:
                                pass
                removed_files.extend(_clean_cache_key(cache_dir, bid))
                cleaned_keys.add(bid)
        elif bid not in cleaned_keys:
            # No live file found; safe to clean orphan cache entries only if not referenced by episode folder
            removed_files.extend(_clean_cache_key(cache_dir, bid))
            cleaned_keys.add(bid)

    return {
        "removed_files": removed_files,
        "cleaned_keys": sorted(cleaned_keys),
        "in_project": in_project,
        "episode": episode_name,
        "deleted_project_file": deleted_project_file,
    }


def _first_frame_key(material_id: str) -> str:
    return hashlib.sha1(str(material_id or "").encode("utf-8")).hexdigest()[:12]


def get_cached_first_frame_url(cache_dir: Path, material_id: str) -> str:
    """Return cached 1s frame URL if already extracted on disk."""
    mid = str(material_id or "").strip()
    if not mid:
        return ""
    key = _first_frame_key(mid)
    fpath = cache_dir / "first_frames" / f"{key}.jpg"
    return f"/api/cache/first_frames/{key}.jpg" if fpath.is_file() and fpath.stat().st_size > 1024 else ""


def extract_remote_first_frame(
    cache_dir: Path,
    material: Optional[Dict[str, Any]],
    *,
    sec: float = 1.0,
    force: bool = False,
    timeout: int = 15,
) -> str:
    """Extract a single frame at `sec` seconds directly from remote video URL via HTTP range requests."""
    if not material:
        return ""
    mid = str(material.get("id") or "").strip()
    if not mid:
        return ""
    if not force:
        cached = get_cached_first_frame_url(cache_dir, mid)
        if cached:
            return cached
    if not Path(FFMPEG).is_file():
        return ""
    urls = _candidate_video_urls(str(material.get("video_play_url") or ""))
    if not urls:
        return ""
    fdir = cache_dir / "first_frames"
    fdir.mkdir(parents=True, exist_ok=True)
    key = _first_frame_key(mid)
    final_path = fdir / f"{key}.jpg"
    tmp_path = fdir / f".{key}.tmp.jpg"
    for url in urls:
        try:
            cmd = [
                FFMPEG, "-y", "-v", "error",
                "-user_agent", _UA,
                "-rw_timeout", "10000000",
                "-ss", str(sec),
                "-i", url,
                "-frames:v", "1",
                "-q:v", "2",
                str(tmp_path),
            ]
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
            if res.returncode == 0 and tmp_path.is_file() and tmp_path.stat().st_size > 1024:
                tmp_path.replace(final_path)
                return f"/api/cache/first_frames/{key}.jpg"
        except Exception:
            pass
        finally:
            tmp_path.unlink(missing_ok=True)
    return ""
