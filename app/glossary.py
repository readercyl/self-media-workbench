"""Optional glossary cleaner for SelfMediaWorkbench (reads workspace glossary if present)."""
import re
from pathlib import Path
from typing import Optional

import paths

SKIP_SECTION = "特定上下文"
ASCII_WORD_RE = re.compile(r"^[A-Za-z0-9 ._+-]+$")


def default_terms_path(data_root: Optional[Path] = None) -> Optional[Path]:
    return paths.glossary_path(data_root)


def load_pairs(terms_path: Path = None):
    path = Path(terms_path) if terms_path else default_terms_path()
    if not path or not path.is_file():
        return []
    text = path.read_text(encoding="utf-8")
    if "## 替换表" not in text:
        return []
    body = text.split("## 替换表", 1)[1].split("\n## ", 1)[0]
    pairs = []
    skip = False
    for line in body.splitlines():
        if line.startswith("### "):
            skip = SKIP_SECTION in line
            continue
        if skip or not line.strip().startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 2:
            continue
        wrong, right = cells[0], cells[1]
        if set(wrong) <= set("-: ") or wrong in ("识别成", "错误") or not right:
            continue
        for w in re.split(r"[、,，]", wrong):
            w = w.strip()
            if w and w != right and not re.search(r"的变体|等$|之类", w):
                pairs.append((w, right))
    pairs.sort(key=lambda p: len(p[0]), reverse=True)
    return pairs


def clean_text(text: str, terms_path: Path = None):
    """Apply high-confidence AI glossary fixes in place. Returns (cleaned_text, total_fixes)."""
    if not text or not isinstance(text, str):
        return text, 0
    pairs = load_pairs(terms_path)
    if not pairs:
        return text, 0
    rights = list(dict.fromkeys(r for _, r in pairs))
    guards = {}

    def guard_all(s: str) -> str:
        for i, r in enumerate(rights):
            if r in s:
                mark = f"\ue000{i}\ue001"
                guards[mark] = r
                s = s.replace(r, mark)
        return s

    out = guard_all(text)
    total = 0
    for wrong, right in pairs:
        esc = re.escape(wrong)
        if ASCII_WORD_RE.match(wrong):
            pat = re.compile(r"(?<![A-Za-z0-9])" + esc + r"(?![A-Za-z0-9])", re.IGNORECASE)
        else:
            pat = re.compile(esc)
        out, n = pat.subn(lambda _: right, out)
        if n:
            total += n
            out = guard_all(out)
    for mark, right in guards.items():
        out = out.replace(mark, right)
    return out, total
