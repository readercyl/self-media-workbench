#!/usr/bin/env python3
"""Local faster-whisper transcription + AI typo proofreading & oral segmentation."""
from __future__ import annotations

import json
import re
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

import engines
import glossary
import paths

_MODEL_LOCK = threading.Lock()
_CACHED_MODEL: Dict[str, Any] = {"path": "", "model": None}


def _ffmpeg_bin() -> str:
    return paths.find_bin("ffmpeg", "FFMPEG_BIN") or "/opt/homebrew/bin/ffmpeg"


def available(data_root: Optional[Path] = None, configured: str = "") -> Dict[str, Any]:
    """Check whether local faster-whisper transcription can run on this machine."""
    model_dir = paths.whisper_model_path(data_root, configured=configured)
    if not model_dir:
        return {"available": False, "model_path": "", "model_name": "", "reason": "未找到本地 Whisper 模型目录"}
    ffmpeg = _ffmpeg_bin()
    if not ffmpeg or not Path(ffmpeg).is_file():
        return {"available": False, "model_path": str(model_dir), "model_name": model_dir.name, "reason": "未找到 ffmpeg"}
    try:
        import faster_whisper  # noqa: F401
    except Exception:
        return {"available": False, "model_path": str(model_dir), "model_name": model_dir.name, "reason": "未安装 faster-whisper"}
    return {"available": True, "model_path": str(model_dir), "model_name": model_dir.name, "reason": ""}


def _get_model(model_dir: Path):
    key = str(model_dir.resolve())
    if _CACHED_MODEL["path"] == key and _CACHED_MODEL["model"] is not None:
        return _CACHED_MODEL["model"]
    from faster_whisper import WhisperModel
    model = WhisperModel(key, device="cpu", compute_type="int8", local_files_only=True)
    _CACHED_MODEL["path"] = key
    _CACHED_MODEL["model"] = model
    return model


def _hotwords(glossary_file: Optional[Path], limit: int = 60) -> Optional[str]:
    if not glossary_file:
        return None
    pairs = glossary.load_pairs(glossary_file)
    if not pairs:
        return None
    words = list(dict.fromkeys(r for _, r in pairs if r))
    return ", ".join(words[:limit]) if words else None


def transcribe_video(
    mp4_path: Path,
    *,
    data_root: Optional[Path] = None,
    configured: str = "",
    language: str = "zh",
    glossary_file: Optional[Path] = None,
) -> Dict[str, Any]:
    """Extract 16k mono audio and run local faster-whisper with glossary hotwords + inline fixes."""
    mp4 = Path(mp4_path)
    if not mp4.is_file():
        raise ValueError(f"本地原片不存在：{mp4}")
    info_avail = available(data_root, configured=configured)
    if not info_avail["available"]:
        raise ValueError(f"本地 Whisper 不可用：{info_avail['reason']}")

    gpath = glossary_file if glossary_file is not None else paths.glossary_path(data_root)
    ffmpeg = _ffmpeg_bin()
    hotwords = _hotwords(gpath)
    model_dir = Path(info_avail["model_path"])

    with tempfile.TemporaryDirectory(prefix="wb-whisper-") as td:
        wav_path = Path(td) / "audio.wav"
        proc = subprocess.run(
            [ffmpeg, "-y", "-v", "error", "-i", str(mp4), "-vn", "-ac", "1", "-ar", "16000", str(wav_path)],
            capture_output=True, text=True, timeout=120, check=False,
        )
        if proc.returncode != 0 or not wav_path.is_file() or wav_path.stat().st_size < 1024:
            err = (proc.stderr or "").strip()[:200]
            raise ValueError(f"音轨提取失败：{err or '视频可能没有音轨'}")

        with _MODEL_LOCK:
            model = _get_model(model_dir)
            kw: Dict[str, Any] = {"language": language or None, "vad_filter": True}
            if hotwords:
                kw["hotwords"] = hotwords
            raw_segs, audio_info = model.transcribe(str(wav_path), **kw)
            segments: List[Dict[str, Any]] = []
            glossary_fixes = 0
            for seg in raw_segs:
                raw_t = (seg.text or "").strip()
                if not raw_t:
                    continue
                cleaned_t, n_fix = glossary.clean_text(raw_t, gpath) if gpath else (raw_t, 0)
                glossary_fixes += n_fix
                segments.append({
                    "start": round(float(seg.start), 2),
                    "end": round(float(seg.end), 2),
                    "raw_text": raw_t,
                    "text": cleaned_t,
                })

    if not segments:
        raise ValueError("未识别出有效人声，请检查原片是否有口播音轨")

    raw_text = "\n".join(s["raw_text"] for s in segments)
    cleaned_text = "\n".join(s["text"] for s in segments)
    return {
        "engine": model_dir.name,
        "language": str(getattr(audio_info, "language", language) or language),
        "duration_sec": round(float(getattr(audio_info, "duration", 0.0) or 0.0), 2),
        "glossary_fixes": glossary_fixes,
        "segments": segments,
        "raw_text": raw_text,
        "text": cleaned_text,
    }


def split_oral_sentences(text: str) -> List[Dict[str, Any]]:
    """Fallback deterministic sentence splitter so Get笔记 wall-of-text is never left unsplit."""
    raw = str(text or "").strip()
    if not raw:
        return []
    parts = re.split(r"(?<=[。！？；\n])\s*", raw)
    out: List[Dict[str, Any]] = []
    for part in parts:
        line = " ".join(part.split()).strip()
        if not line:
            continue
        # Further split very long comma-chained runs (~65 chars) on natural Chinese pauses.
        if len(line) > 72 and ("，" in line or "," in line):
            buf = ""
            for chunk in re.split(r"(?<=[，,])", line):
                if buf and len(buf) + len(chunk) > 58:
                    out.append({"start": None, "end": None, "raw_text": buf.strip(), "text": buf.strip()})
                    buf = chunk
                else:
                    buf += chunk
            if buf.strip():
                out.append({"start": None, "end": None, "raw_text": buf.strip(), "text": buf.strip()})
        else:
            out.append({"start": None, "end": None, "raw_text": line, "text": line})
    return out


def format_timestamped_text(segments: List[Dict[str, Any]]) -> str:
    lines: List[str] = []
    for seg in segments or []:
        t = str(seg.get("text") or "").strip()
        if not t:
            continue
        st = seg.get("start")
        en = seg.get("end")
        if isinstance(st, (int, float)) and isinstance(en, (int, float)):
            lines.append(f"[{st:.1f}s–{en:.1f}s] {t}")
        else:
            lines.append(t)
    return "\n".join(lines)


def _match_uncertain(seg_text: str, seg_start: Optional[float], uncertainties: List[Dict[str, Any]]) -> bool:
    for u in uncertainties:
        u_txt = str(u.get("text") or "").strip()
        u_sec = u.get("sec")
        if u_txt and u_txt in seg_text:
            return True
        if isinstance(u_sec, (int, float)) and isinstance(seg_start, (int, float)) and abs(u_sec - seg_start) <= 1.5:
            return True
    return False


def proofread_and_segment(
    segments: List[Dict[str, Any]],
    *,
    builder: str,
    title: str = "",
    content: str = "",
    hashtags: Optional[List[str]] = None,
    glossary_file: Optional[Path] = None,
    data_root: Optional[Path] = None,
    source_engine: str = "faster-whisper",
) -> Dict[str, Any]:
    """Proofread ASR typos against post metadata + glossary and output crisp oral short lines."""
    base_segs = [s for s in (segments or []) if str(s.get("text") or s.get("raw_text") or "").strip()]
    if not base_segs:
        raise ValueError("没有可校对的逐字稿内容")

    gpath = glossary_file if glossary_file is not None else paths.glossary_path(data_root)
    known_terms: List[str] = []
    if gpath:
        known_terms = list(dict.fromkeys(r for _, r in glossary.load_pairs(gpath) if r))[:80]

    avail = engines.availability(builder)
    can_llm = bool(builder and builder != "none" and avail.get("installed"))

    if not can_llm:
        plain = "\n".join(str(s.get("text") or "").strip() for s in base_segs if str(s.get("text") or "").strip())
        return {
            "text": plain,
            "segments": [
                {
                    "start": s.get("start"),
                    "end": s.get("end"),
                    "text": str(s.get("text") or "").strip(),
                    "raw_text": str(s.get("raw_text") or s.get("text") or "").strip(),
                    "uncertain": False,
                }
                for s in base_segs
            ],
            "corrections": [],
            "uncertainties": [],
            "status": "术语表已纠错（未启用 AI 校对）",
            "provider": "",
            "ai_proofread": False,
        }

    input_payload = {
        "原帖标题": str(title or "")[:240],
        "原帖正文（参考正确专有名词拼写）": str(content or "")[:1200],
        "话题标签": list(hashtags or [])[:12],
        "术语表标准写法": known_terms,
        "转写来源": source_engine,
        "原始句段": [
            {
                "start": s.get("start"),
                "end": s.get("end"),
                "text": str(s.get("text") or s.get("raw_text") or "").strip(),
            }
            for s in base_segs
        ],
    }
    prompt = (
        "你是短视频口播逐字稿校对编辑。请把语音识别初稿校对成「忠实原话、零明显错字、口语短句分明」的干净口播稿。\n"
        "【硬约束】\n"
        "1. 严格纠错字与专有名词：优先对齐「原帖标题/正文/话题标签」和「术语表标准写法」中的真实拼写（如把 Cloud 校为 Claude、kdexs 校为 Codex、work body/Work个巴 校为 WorkBuddy、A症 校为 Agent 等）；\n"
        "2. 严禁润色、删减、总结或改写说话人的原本口吻和句意，只修正明显识别错字、同音错词和漏标点；\n"
        "3. 口语化拆段：每条 segment 控制在 1 句自然口播短句（一般 8–32 字），禁止把多句揉成一大坨长段；有 start/end 的输入必须尽量保留对应真实秒数（合并相邻碎片时取首 start 和尾 end，拆分时可按比例估算或沿用原 start/end）；无时间戳的输入 start/end 填 null；\n"
        "4. 如实记录改动：corrections 列出你实际修改的每一处（wrong 原词、right 改后词、reason 简短原因），没改则留空数组；\n"
        "5. 拿不准必须标疑：uncertainties 列出听感可疑、疑似漏词/错词或专有名词无法完全确认的位置（sec 可 null、text 摘短片段、reason 简短原因），宁可标出提醒人工复听，也不要瞎编；\n"
        "6. 不调用工具、不联网。\n\n"
        "<input_data>\n" + json.dumps(input_payload, ensure_ascii=False) + "\n</input_data>"
    )

    label = avail.get("label") or builder
    with tempfile.TemporaryDirectory(prefix="wb-proofread-") as td:
        res = engines.run(builder, prompt, engines.TRANSCRIPT_PROOFREAD_SCHEMA, Path(td), timeout=150)

    raw_out_segs = res.get("segments") if isinstance(res.get("segments"), list) else []
    corrections = [
        {
            "wrong": str(c.get("wrong") or "").strip()[:80],
            "right": str(c.get("right") or "").strip()[:80],
            "reason": str(c.get("reason") or "").strip()[:80],
        }
        for c in (res.get("corrections") or [])
        if isinstance(c, dict) and str(c.get("wrong") or "").strip() and str(c.get("right") or "").strip()
    ][:60]
    uncertainties = [
        {
            "sec": round(float(u["sec"]), 2) if isinstance(u.get("sec"), (int, float)) else None,
            "text": str(u.get("text") or "").strip()[:100],
            "reason": str(u.get("reason") or "").strip()[:100],
        }
        for u in (res.get("uncertainties") or [])
        if isinstance(u, dict) and str(u.get("text") or "").strip()
    ][:30]

    clean_segs: List[Dict[str, Any]] = []
    for item in raw_out_segs:
        if not isinstance(item, dict):
            continue
        t = " ".join(str(item.get("text") or "").split()).strip()
        if not t:
            continue
        st = round(float(item["start"]), 2) if isinstance(item.get("start"), (int, float)) else None
        en = round(float(item["end"]), 2) if isinstance(item.get("end"), (int, float)) else None
        clean_segs.append({
            "start": st,
            "end": en,
            "text": t,
            "uncertain": _match_uncertain(t, st, uncertainties),
        })

    # Safety net: if AI returned empty or truncated wildly (<40% of source chars), keep deterministic segments.
    src_chars = sum(len(str(s.get("text") or s.get("raw_text") or "").strip()) for s in base_segs)
    out_chars = sum(len(s["text"]) for s in clean_segs)
    if not clean_segs or (src_chars >= 40 and out_chars < src_chars * 0.4):
        fallback_txt = "\n".join(str(s.get("text") or "").strip() for s in base_segs if str(s.get("text") or "").strip())
        return {
            "text": fallback_txt,
            "segments": [
                {
                    "start": s.get("start"),
                    "end": s.get("end"),
                    "text": str(s.get("text") or "").strip(),
                    "raw_text": str(s.get("raw_text") or s.get("text") or "").strip(),
                    "uncertain": False,
                }
                for s in base_segs
            ],
            "corrections": [],
            "uncertainties": [{"sec": None, "text": "AI 校对输出异常或过短", "reason": "已回退保留原始转写句段，建议重试或人工核对"}],
            "status": "待人工复听（校对回退）",
            "provider": label,
            "ai_proofread": False,
        }

    plain_text = "\n".join(s["text"] for s in clean_segs)
    status = f"AI已校对 · {len(uncertainties)}处存疑" if uncertainties else "AI已校对"
    return {
        "text": plain_text,
        "segments": clean_segs,
        "corrections": corrections,
        "uncertainties": uncertainties,
        "status": status,
        "provider": label,
        "ai_proofread": True,
    }
