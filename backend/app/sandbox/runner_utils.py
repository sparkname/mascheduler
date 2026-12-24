"""Shared helpers for writing isolated sandbox work directories safely."""
from __future__ import annotations

from pathlib import Path


def safe_relative_path(rel_path: str) -> Path:
    """Validate a relative file path so generated code cannot escape /work."""
    p = Path(rel_path.replace("\\", "/"))
    if p.is_absolute() or ".." in p.parts or str(p) in ("", "."):
        raise ValueError(f"非法沙箱文件路径: {rel_path}")
    return p


def materialize_workdir(base_dir: Path, files: dict[str, str], test_case: str | None = None) -> Path:
    base_dir.mkdir(parents=True, exist_ok=True)
    for rel, content in files.items():
        rel_p = safe_relative_path(rel)
        target = base_dir / rel_p
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content or "", encoding="utf-8")
    if test_case is not None:
        target = base_dir / "test_case.py"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(test_case, encoding="utf-8")
    return base_dir
