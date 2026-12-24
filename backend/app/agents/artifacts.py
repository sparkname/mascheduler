"""Artifact directory convention and persistence (§6.1, §6.2).

Layout per node:
    workspace/{task_id}/{node_id}/
        manifest.json            # summary, files index, verdict, model, created_at
        message_envelope.json    # standard JSON MessageEnvelope (§3.2)
        output.json              # structured output_json saved to task_nodes
        solution.py / app/main.py / design.md / schema.sql / README.md / test_extra.py ...
"""
from __future__ import annotations

import json
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.core.config import AppSettings, get_settings
from app.schemas.envelope import MessageEnvelope


class ArtifactStore:
    def __init__(self, settings: AppSettings | None = None, *, root: Path | None = None) -> None:
        self.settings = settings or get_settings()
        self.root = root or (self.settings.project_root / "workspace")

    def node_dir(self, task_id: str, node_id: str) -> Path:
        base = self.root.resolve()
        target = (base / task_id / node_id).resolve()
        if base not in target.parents:
            raise ValueError(f"非法产物目录 task_id={task_id}, node_id={node_id}")
        return target

    def save(
        self,
        *,
        task_id: str,
        node_id: str,
        summary: str,
        files: dict[str, str],
        verdict: dict[str, Any] | None,
        output_json: dict[str, Any],
        envelope: MessageEnvelope,
    ) -> str:
        target = self.node_dir(task_id, node_id)
        if target.exists():
            # Clean stale generated files from previous attempts so sandbox never sees leftovers
            for child in target.iterdir():
                if child.is_dir():
                    shutil.rmtree(child, ignore_errors=True)
                else:
                    child.unlink(missing_ok=True)
        target.mkdir(parents=True, exist_ok=True)

        written: list[str] = []
        for rel, content in files.items():
            p = Path(rel.replace("\\", "/"))
            if p.is_absolute() or ".." in p.parts:
                continue
            dest = target / p
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(content or "", encoding="utf-8")
            written.append(p.as_posix())

        manifest = {
            "task_id": task_id,
            "node_id": node_id,
            "summary": summary,
            "files": sorted(written),
            "verdict": verdict,
            "created_at": datetime.now(timezone.utc).astimezone().isoformat(),
        }
        (target / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (target / "output.json").write_text(
            json.dumps(output_json, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (target / "message_envelope.json").write_text(
            envelope.model_dump_json(indent=2), encoding="utf-8"
        )
        try:
            rel_dir = target.relative_to(self.settings.project_root.resolve()).as_posix() + "/"
        except ValueError:
            rel_dir = target.as_posix() + "/"
        return rel_dir

    def resolve(self, output_ref: str | None) -> Path | None:
        if not output_ref:
            return None
        p = Path(output_ref)
        return p if p.is_absolute() else (self.settings.project_root / p).resolve()


def extract_files(output: dict[str, Any] | None) -> dict[str, str]:
    if not isinstance(output, dict):
        return {}
    files = output.get("files")
    if isinstance(files, dict):
        return {str(k): str(v) for k, v in files.items()}
    if isinstance(files, list):
        out: dict[str, str] = {}
        for item in files:
            if isinstance(item, dict) and item.get("path"):
                out[str(item["path"])] = str(item.get("content", ""))
        return out
    return {}


def collect_upstream_code_files(
    upstream_outputs: dict[str, dict[str, Any]],
    *,
    include_tests: bool = True,
) -> dict[str, str]:
    """Merge .py source files produced by upstream nodes (sorted by node_id for determinism)."""
    merged: dict[str, str] = {}
    for nid in sorted(upstream_outputs):
        out = upstream_outputs[nid]
        for rel, content in extract_files(out).items():
            if not rel.endswith(".py"):
                continue
            base = Path(rel).name
            if not include_tests and (base.startswith("test_") or base.endswith("_test.py")):
                continue
            if rel in merged and merged[rel] != content:
                # Avoid silent overwrite collisions by namespacing under upstream node_id
                merged[f"{nid}/{rel}"] = content
            else:
                merged[rel] = content
    return merged


def format_upstream_context(upstream_outputs: dict[str, dict[str, Any]], max_chars: int = 16000) -> str:
    """Render upstream summaries and file excerpts for downstream prompts."""
    if not upstream_outputs:
        return "（无上游产物，直接根据根需求与本节点目标执行）"
    chunks: list[str] = []
    for nid in sorted(upstream_outputs):
        out = upstream_outputs[nid] or {}
        summary = str(out.get("summary") or out.get("text") or "")[:1500]
        files = extract_files(out)
        chunks.append(f"### 上游节点 {nid}\n摘要：{summary}")
        for rel, content in list(files.items())[:8]:
            chunks.append(f"文件 `{rel}`:\n```\n{content[:5000]}\n```")
        verdict = out.get("verdict")
        if verdict:
            chunks.append(f"验收结论：{json.dumps(verdict, ensure_ascii=False)[:800]}")
    joined = "\n\n".join(chunks)
    return joined[:max_chars]
