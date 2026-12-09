from __future__ import annotations

from pathlib import Path

STYLE_CB_V1 = "cb_v1"
STYLE_CB_V3 = "cb_v3"
DEFAULT_STYLE = STYLE_CB_V3


def _read_prompt(prompts_dir: Path, name: str) -> str | None:
    path = prompts_dir / name
    if not path.exists():
        return None
    return path.read_text(encoding="utf-8")


def build_system(
    style: str = DEFAULT_STYLE,
    *,
    content_dir: str | Path = "content",
) -> str:
    prompts_dir = Path(content_dir) / "devlab" / "prompts"
    base = _read_prompt(prompts_dir, "system.md")
    if base is None:
        raise FileNotFoundError(f"system.md not found in {prompts_dir}")
    parts = [base]
    style_text = _read_prompt(prompts_dir, f"style_{style}.md")
    if style_text is not None:
        parts.append(style_text)
    return "\n\n".join(parts)
