#!/usr/bin/env python3
"""Lightweight shared helpers for 自媒体工作台 (pure Python stdlib, no SQLite)."""
import datetime as dt
import hashlib
import json
import os
import re
import tempfile
import unicodedata
from pathlib import Path
from urllib.parse import urlparse

VERSION = "0.1.0"
CST = dt.timezone(dt.timedelta(hours=8))
_HASHTAG_RE = re.compile(r"#([^\s#\[\]【】]+?)(?:\[话题\]#|(?=\s|#|$))")
_METRIC_RE = re.compile(r"(\d+(?:\.\d+)?)\s*([万千kKwW]?)")


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def cst_now():
    return dt.datetime.now(CST)


def parse_int_metric(val):
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        if val != val or val in (float("inf"), float("-inf")):
            return None
        return max(0, round(val))
    s = str(val).replace(",", "").replace("+", "").strip()
    if not s or s in ("—", "-", "无", "未知"):
        return None
    m = _METRIC_RE.fullmatch(s)
    if not m:
        return None
    mul = {"万": 10000, "w": 10000, "千": 1000, "k": 1000}.get(m.group(2).lower(), 1)
    return max(0, round(float(m.group(1)) * mul))


def extract_hashtags(text, limit=12):
    out, seen = [], set()
    for m in _HASHTAG_RE.finditer(str(text or "")):
        t = re.sub(r"\[话题\]#?$", "", m.group(1).strip().lstrip("#")).strip()
        t = re.sub(r"[！。，、；：？！,.!?;:）)】」』》\"']+$", "", t).strip()
        if t and t.lower() not in seen:
            seen.add(t.lower())
            out.append("#" + t[:28])
            if len(out) >= limit:
                break
    return out


def normalize_keyword_key(s):
    """Canonical key stripping whitespace, punctuation, underscores and fullwidth bar 丨."""
    text = str(s or "").strip().lower()
    return re.sub(r"[\s\W_丨]+", "", text, flags=re.UNICODE)


def read_json(path, default=None):
    p = Path(path)
    if not p.exists():
        if default is not None:
            return default
        raise FileNotFoundError(str(p))
    return json.loads(p.read_text(encoding="utf-8"))


def atomic_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        tmp.replace(path)
    except Exception:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def is_relative_to(path: Path, base: Path) -> bool:
    try:
        path.resolve().relative_to(base.resolve())
        return True
    except ValueError:
        return False


def share_url(text):
    match = re.search(r"https?://[^\s<>\[\]\"，。]+", text)
    if not match:
        raise ValueError("请提供完整的小红书或抖音分享链接")
    url = match.group().rstrip(")）")
    host = (urlparse(url).hostname or "").lower()
    allowed = ("xiaohongshu.com", "xhslink.com", "xhslink.cn", "douyin.com", "iesdouyin.com")
    if not any(host == h or host.endswith("." + h) for h in allowed):
        raise ValueError("只接受小红书或抖音分享链接")
    return url


def source_id(url):
    url = share_url(url)
    host = (urlparse(url).hostname or "").lower()
    if host.endswith("douyin.com"):
        m_modal = re.search(r"[?&]modal_id=(\d{10,25})", url)
        if m_modal:
            return "dy:" + m_modal.group(1)
        m_dy = re.search(r"/(?:video|note)/(\d{10,25})(?:[/?#]|$)", url)
        if m_dy:
            return "dy:" + m_dy.group(1)
    match = re.search(r"/(?:explore|discovery/item)/([0-9a-fA-F]{24})(?:[/?#]|$)", url)
    if match:
        return "xhs:" + match.group(1).lower()
    return "url:" + hashlib.sha256(url.split("?")[0].encode()).hexdigest()[:24]


def clean(value):
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", str(value)).lower())


def original_title(record):
    """Return source title unless explicitly marked unverified."""
    if not record or record.get("original_title_verified") is False:
        return ""
    return record.get("title", "")
