"""Multi-format Skill Center importer & SKILL.md renderer (v9.4.0)."""

from __future__ import annotations

import io
import json
import re
import zipfile
from pathlib import Path
from typing import Any

MAX_SKILL_UPLOAD_BYTES = 2 * 1024 * 1024
MAX_SKILL_ENTRY_BYTES = 256 * 1024
MAX_SKILLS_PER_IMPORT = 25
_FM_RE = re.compile(r"\A---\s*\r?\n(.*?)\r?\n---\s*\r?\n?(.*)\Z", re.S)
_SLUG_RE = re.compile(r"[^a-z0-9]+")


def slugify_skill(name: str) -> str:
    """Return a strict lowercase slug safe for skills/<slug>/SKILL.md paths."""
    raw = _SLUG_RE.sub("-", (name or "").strip().lower()).strip("-")
    return (raw or "custom-skill")[:48].strip("-") or "custom-skill"


def _parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    m = _FM_RE.match(text or "")
    if not m:
        return {}, (text or "").strip()
    meta: dict[str, str] = {}
    for line in m.group(1).splitlines():
        if ":" not in line or line.lstrip().startswith("#"):
            continue
        k, _, v = line.partition(":")
        key = k.strip().lower()
        val = v.strip().strip('"').strip("'")
        if key and val:
            meta[key] = val
    return meta, m.group(2).strip()


def _fallback_name(filename: str) -> str:
    p = Path(filename)
    stem = p.parent.name if p.name.upper() == "SKILL.MD" and p.parent.name else p.stem
    clean = re.sub(r"[_-]+", " ", stem).strip()
    return (clean or "Skill Impor")[:64]


def _normalize_skill_dict(raw: dict[str, Any], fallback_name: str = "Skill Impor") -> dict[str, str] | None:
    name = str(raw.get("name") or fallback_name).strip()[:64]
    prompt = str(raw.get("role_prompt") or raw.get("prompt") or raw.get("body") or raw.get("description") or "").strip()[:3000]
    if not name or not prompt:
        return None
    cat = str(raw.get("category") or "impor").strip()[:32] or "impor"
    role = str(raw.get("desk_role") or raw.get("role") or name).strip()[:48] or name
    return {"name": name, "category": cat, "desk_role": role, "role_prompt": prompt}


def parse_skill_markdown(filename: str, text: str) -> dict[str, str] | None:
    meta, body = _parse_frontmatter(text)
    fallback = _fallback_name(filename)
    name = meta.get("name") or fallback
    prompt = body or meta.get("description") or ""
    if meta.get("description") and body and meta["description"] not in body[:180]:
        prompt = f"{meta['description']}\n\n{body}"
    return _normalize_skill_dict({
        "name": name,
        "category": meta.get("category") or "impor",
        "desk_role": meta.get("desk_role") or meta.get("role") or name,
        "role_prompt": prompt,
    }, fallback)


def _parse_json_skills(filename: str, text: str) -> list[dict[str, str]]:
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Format JSON tidak valid pada {filename}.") from exc
    items = parsed if isinstance(parsed, list) else [parsed]
    out: list[dict[str, str]] = []
    for item in items:
        if isinstance(item, dict):
            norm = _normalize_skill_dict(item, _fallback_name(filename))
            if norm:
                out.append(norm)
        if len(out) >= MAX_SKILLS_PER_IMPORT:
            break
    return out


def _parse_single_entry(filename: str, raw: bytes) -> list[dict[str, str]]:
    ext = Path(filename).suffix.lower()
    text = raw.decode("utf-8", "replace").strip()
    if not text:
        return []
    if ext == ".json":
        return _parse_json_skills(filename, text)
    if ext in (".md", ".txt", ""):
        one = parse_skill_markdown(filename, text)
        return [one] if one else []
    return []


def _parse_zip_skills(data: bytes) -> list[dict[str, str]]:
    results: list[dict[str, str]] = []
    try:
        zf = zipfile.ZipFile(io.BytesIO(data), "r")
    except zipfile.BadZipFile as exc:
        raise ValueError("File ZIP skill tidak valid.") from exc
    with zf:
        for info in zf.infolist():
            if info.is_dir() or len(results) >= MAX_SKILLS_PER_IMPORT:
                continue
            rel = info.filename.replace("\\", "/").lstrip("/")
            if ".." in rel.split("/") or info.file_size > MAX_SKILL_ENTRY_BYTES:
                continue
            if Path(rel).suffix.lower() not in (".md", ".txt", ".json"):
                continue
            for item in _parse_single_entry(rel, zf.read(info)):
                results.append(item)
                if len(results) >= MAX_SKILLS_PER_IMPORT:
                    break
    return results


def parse_skill_upload(filename: str, data: bytes) -> list[dict[str, str]]:
    """Parse uploaded .md, .txt, .json, or .zip skill pack into normalized template dicts."""
    if not data or len(data) > MAX_SKILL_UPLOAD_BYTES:
        raise ValueError("Ukuran file skill harus antara 1 byte sampai 2 MB.")
    ext = Path(filename or "skill.md").suffix.lower()
    if ext == ".zip":
        items = _parse_zip_skills(data)
    elif ext in (".md", ".txt", ".json"):
        items = _parse_single_entry(filename or "skill.md", data)
    else:
        raise ValueError("Format didukung: .md, SKILL.md, .txt, .json, atau .zip.")
    if not items:
        raise ValueError("Tidak ada definisi skill valid yang ditemukan di file.")
    return items


def render_vm_skill_markdown(tpl: dict[str, Any]) -> str:
    """Render a skill template dict as a clean VM-ready SKILL.md document."""
    name = str(tpl.get("name") or "Custom Skill").strip()
    category = str(tpl.get("category") or "umum").strip()
    desk_role = str(tpl.get("desk_role") or name).strip()
    body = str(tpl.get("role_prompt") or "").strip()
    desc = body.splitlines()[0][:140].replace('"', "'") if body else f"Skill {name}"
    return (
        f"---\n"
        f'name: "{name}"\n'
        f'description: "{desc}"\n'
        f'category: "{category}"\n'
        f'desk_role: "{desk_role}"\n'
        f"---\n\n"
        f"# {name}\n\n"
        f"{body}\n"
    )
