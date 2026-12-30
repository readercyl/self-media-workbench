#!/usr/bin/env python3
"""Single source of truth for path resolution in SelfMediaWorkbench.

Supports two layouts cleanly without hardcoding user home directories:
1. Decoupled layout (recommended): code lives in this repo, user data & business
   workspace live elsewhere via --data-root / --workspace (or env vars).
2. Local single-folder layout: ./workspace/{生产中,已发布,数据}.
"""
import os
import shutil
from pathlib import Path
from typing import Optional

APP_DIR = Path(__file__).resolve().parent
REPO_ROOT = APP_DIR.parent
DEFAULT_COLLECTORS_DIR = REPO_ROOT / "collectors"

_EXPLICIT_WORKSPACE: Optional[Path] = None


def set_workspace(path: Optional[Path]) -> None:
    global _EXPLICIT_WORKSPACE
    if path is None or str(path).strip() == "":
        _EXPLICIT_WORKSPACE = None
    else:
        _EXPLICIT_WORKSPACE = Path(path).expanduser().resolve()


def get_workspace(data_root: Optional[Path] = None) -> Path:
    if _EXPLICIT_WORKSPACE is not None:
        return _EXPLICIT_WORKSPACE
    env_ws = os.environ.get("WORKBENCH_WORKSPACE", "").strip()
    if env_ws:
        return Path(env_ws).expanduser().resolve()
    if data_root is not None:
        p = Path(data_root).expanduser().resolve()
        if p.name in ("data", "数据"):
            p = p.parent
        # Check p itself first so a sibling 数据/ in p.parent never hijacks workspace detection
        if any((p / sub).is_dir() for sub in ("数据", "数据与复盘", "生产中", "已发布")):
            return p
        # Support legacy <workspace>/自媒体工作台/data layout explicitly
        if p.name == "自媒体工作台" and any((p.parent / sub).is_dir() for sub in ("数据", "数据与复盘", "生产中", "已发布")):
            return p.parent
        return p
    return REPO_ROOT / "workspace"


def metrics_dir(data_root: Path) -> Path:
    env_md = os.environ.get("METRICS_DATA_DIR", "").strip()
    if env_md:
        return Path(env_md).expanduser().resolve()
    ws = get_workspace(data_root)
    unified = ws / "数据"
    if unified.is_dir():
        return unified
    legacy = ws / "数据与复盘"
    if legacy.is_dir():
        return legacy
    p = Path(data_root).expanduser().resolve()
    if p.name == "数据":
        return p
    return unified


def unified_db_path(data_root: Path) -> Path:
    return metrics_dir(data_root) / "workbench.db"


def collectors_dir(data_root: Optional[Path] = None) -> Path:
    env_cd = os.environ.get("WORKBENCH_COLLECTORS_DIR", "").strip()
    if env_cd:
        return Path(env_cd).expanduser().resolve()
    if DEFAULT_COLLECTORS_DIR.is_dir():
        return DEFAULT_COLLECTORS_DIR
    if data_root is not None:
        legacy = metrics_dir(data_root) / "scripts"
        if legacy.is_dir():
            return legacy
    return DEFAULT_COLLECTORS_DIR


def glossary_path(data_root: Optional[Path] = None) -> Optional[Path]:
    env_gp = os.environ.get("WORKBENCH_GLOSSARY_PATH", "").strip()
    if env_gp:
        p = Path(env_gp).expanduser().resolve()
        return p if p.is_file() else None
    ws = get_workspace(data_root)
    for rel in ("glossary.md", "参考文档/AI术语表.md"):
        cand = ws / rel
        if cand.is_file():
            return cand
    return None


def voice_guide_path(data_root: Optional[Path] = None) -> Optional[Path]:
    env_vp = os.environ.get("WORKBENCH_VOICE_GUIDE", "").strip()
    if env_vp:
        p = Path(env_vp).expanduser().resolve()
        return p if p.is_file() else None
    ws = get_workspace(data_root)
    for cand in (
        ws / "voice_guide.md",
        ws / "参考文档/表达与语言习惯.md",
    ):
        if cand.is_file():
            return cand
    return None


def dissect_prompts_path(data_root: Optional[Path] = None) -> Optional[Path]:
    """Locate the single-source dissect prompt template file (optional Skill reference)."""
    env_dp = os.environ.get("WORKBENCH_DISSECT_PROMPTS", "").strip()
    if env_dp:
        p = Path(env_dp).expanduser().resolve()
        return p if p.is_file() else None
    ws = get_workspace(data_root)
    for cand in (
        ws / "dissect_prompts.md",
        ws / "skills/拆爆款/references/校对与分析模板.md",
    ):
        if cand.is_file():
            return cand
    return None


def load_dissect_prompt(block_name: str, data_root: Optional[Path] = None) -> str:
    """Extract content between <!-- {block_name}_START --> and <!-- {block_name}_END -->."""
    tpl_path = dissect_prompts_path(data_root)
    if not tpl_path:
        return ""
    try:
        raw = tpl_path.read_text(encoding="utf-8")
    except OSError:
        return ""
    start_mark = f"<!-- {block_name}_START -->"
    end_mark = f"<!-- {block_name}_END -->"
    if start_mark not in raw or end_mark not in raw:
        return ""
    body = raw.split(start_mark, 1)[1].split(end_mark, 1)[0].strip()
    return body


def whisper_model_path(data_root: Optional[Path] = None, configured: str = "") -> Optional[Path]:
    """Locate a local faster-whisper CTranslate2 model directory (must contain model.bin)."""
    def _valid(cand: Path) -> Optional[Path]:
        try:
            r = cand.expanduser().resolve()
            if r.is_dir() and (r / "model.bin").is_file():
                return r
        except OSError:
            pass
        return None

    env_mp = os.environ.get("WORKBENCH_WHISPER_MODEL", "").strip()
    if env_mp:
        hit = _valid(Path(env_mp))
        if hit:
            return hit
    if str(configured or "").strip():
        hit = _valid(Path(str(configured).strip()))
        if hit:
            return hit
    ws = get_workspace(data_root)
    rank = {"small": 0, "medium": 1, "base": 2, "large-v3-turbo": 3, "large-v3": 4, "tiny": 5}
    found = []
    for base in (ws / ".local-state" / "models", ws / "models"):
        if base.is_dir():
            for child in base.iterdir():
                if child.is_dir() and "whisper" in child.name.lower() and _valid(child):
                    score = next((v for k, v in rank.items() if k in child.name.lower()), 9)
                    found.append((score, child.name, child.resolve()))
    hf_hub = Path.home() / ".cache" / "huggingface" / "hub"
    if hf_hub.is_dir():
        for repo in hf_hub.glob("models--*--*whisper*"):
            snaps = repo / "snapshots"
            if snaps.is_dir():
                for snap in snaps.iterdir():
                    if _valid(snap):
                        score = next((v for k, v in rank.items() if k in repo.name.lower()), 9)
                        found.append((score, repo.name, snap.resolve()))
    if found:
        found.sort(key=lambda x: (x[0], x[1]))
        return found[0][2]
    return None


def find_bin(name: str, env_var: Optional[str] = None) -> str:
    if env_var:
        override = os.environ.get(env_var, "").strip()
        if override:
            op = Path(override).expanduser()
            if op.is_file() and os.access(op, os.X_OK):
                return str(op)
    found = shutil.which(name)
    if found:
        return found
    for base in (Path.home() / ".local/bin", Path("/opt/homebrew/bin"), Path("/usr/local/bin")):
        cand = base / name
        if cand.is_file() and os.access(cand, os.X_OK):
            return str(cand)
    return ""


def ensure_workspace_dirs(workspace: Path) -> None:
    ws = Path(workspace).expanduser().resolve()
    for sub in ("生产中", "已发布", "数据/snapshots", "数据/.ai"):
        (ws / sub).mkdir(parents=True, exist_ok=True)
