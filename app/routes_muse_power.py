"""Muse VM Power Console routes (v8.1): VM Markdown files, Memory export/import, Sentinel permissions/approvals, Authd credentials, Connectors, and Browser takeover."""

from __future__ import annotations

import io
import zipfile
from typing import Callable, Literal

from fastapi import APIRouter, File, Form, HTTPException, Response, UploadFile
from pydantic import BaseModel, Field

from app import db
from app.avatar_utils import save_avatar_bytes
from app.events import bus

router = APIRouter()
_hub_getter: Callable | None = None

VM_CORE_FILES: tuple[str, ...] = (
    "SOUL.md",
    "IDENTITY.md",
    "AGENTS.md",
    "USER.md",
    "MEMORY.md",
    "TOOLS.md",
    "HEARTBEAT.md",
    "PROACTIVE_PREFERENCES.md",
)
_VM_CORE_SET = frozenset(VM_CORE_FILES)
_MAX_IMPORT_BYTES = 2 * 1024 * 1024
_MAX_IMPORT_FILES = 40


def bind_power_hub(getter: Callable) -> APIRouter:
    global _hub_getter
    _hub_getter = getter
    return router


import re as _re

_VM_SKILL_PATH_RE = _re.compile(r"^skills/[a-z0-9][a-z0-9_-]{0,47}/SKILL\.md$")


def _safe_vm_md_path(raw: str) -> str:
    p = (raw or "").strip().lstrip("/").replace("\\", "/")
    if p in _VM_CORE_SET:
        return p
    if p.startswith("memory/") and p.endswith(".md") and p.count("/") == 1 and ".." not in p:
        return p
    if _VM_SKILL_PATH_RE.match(p):
        return p
    raise HTTPException(status_code=422, detail=f"Path file VM tidak diizinkan: {raw!r}")


def _parse_zip_memory(data: bytes) -> dict[str, str]:
    files: dict[str, str] = {}
    with zipfile.ZipFile(io.BytesIO(data), "r") as zf:
        for info in zf.infolist():
            if info.is_dir() or len(files) >= _MAX_IMPORT_FILES:
                continue
            name = info.filename.lstrip("/").replace("\\", "/")
            if name not in _VM_CORE_SET and not (name.startswith("memory/") and name.endswith(".md") and name.count("/") == 1 and ".." not in name):
                continue
            if info.file_size > 512_000:
                continue
            files[name] = zf.read(info).decode("utf-8", "replace")
    return files


class VmFileIn(BaseModel):
    path: str = Field(min_length=1, max_length=120)
    content: str = Field(default="", max_length=500_000)
    append: bool = False


class HitlModeIn(BaseModel):
    mode: Literal["full", "auto", "off", "balanced", "strict"]


class ApprovalDecideIn(BaseModel):
    decision: Literal["allow_once", "allow_always", "deny"] = "allow_once"


class MemoryTextImportIn(BaseModel):
    target: Literal["MEMORY.md", "USER.md", "SOUL.md", "IDENTITY.md", "AGENTS.md"] = "MEMORY.md"
    content: str = Field(min_length=1, max_length=500_000)
    append: bool = True


@router.get("/api/accounts/{account_id}/vm-file")
async def get_vm_file(account_id: str, path: str) -> dict:
    assert _hub_getter is not None
    safe_path = _safe_vm_md_path(path)
    try:
        text = await _hub_getter().read_vm_file(account_id, safe_path)
        return {"ok": True, "path": safe_path, "content": text, "files": list(VM_CORE_FILES)}
    except KeyError:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan") from None
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Gagal membaca {safe_path}: {exc}") from None


@router.put("/api/accounts/{account_id}/vm-file")
async def put_vm_file(account_id: str, payload: VmFileIn) -> dict:
    assert _hub_getter is not None
    safe_path = _safe_vm_md_path(payload.path)
    try:
        res = await _hub_getter().write_vm_file(account_id, safe_path, payload.content, append=payload.append)
        return {"ok": True, "path": safe_path, "result": res}
    except KeyError:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan") from None
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Gagal menyimpan {safe_path}: {exc}") from None


@router.get("/api/accounts/{account_id}/memory/export")
async def export_memory(account_id: str) -> Response:
    assert _hub_getter is not None
    with db.get_db() as conn:
        acct = db.get_account(conn, account_id)
    if not acct:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan")
    try:
        blob = await _hub_getter().export_memory_zip(account_id, VM_CORE_FILES)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Gagal ekspor memory: {exc}") from None
    fname = "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in acct["name"]) or "muse"
    return Response(
        content=blob,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{fname}-memory.zip"', "Cache-Control": "no-store"},
    )


@router.post("/api/accounts/{account_id}/memory/import")
async def import_memory_text(account_id: str, payload: MemoryTextImportIn) -> dict:
    assert _hub_getter is not None
    try:
        res = await _hub_getter().import_memory_files(account_id, {payload.target: payload.content}, append=payload.append)
        return {"ok": True, **res}
    except KeyError:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan") from None
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Gagal impor memory: {exc}") from None


@router.post("/api/accounts/{account_id}/memory/import-file")
async def import_memory_upload(
    account_id: str,
    file: UploadFile = File(...),
    target: str = Form("MEMORY.md"),
    append: bool = Form(True),
) -> dict:
    assert _hub_getter is not None
    data = await file.read(_MAX_IMPORT_BYTES + 1)
    if not data or len(data) > _MAX_IMPORT_BYTES:
        raise HTTPException(status_code=422, detail="File harus 1 byte – 2 MB.")
    fname = (file.filename or "").lower()
    if fname.endswith(".zip"):
        try:
            files = _parse_zip_memory(data)
        except zipfile.BadZipFile as exc:
            raise HTTPException(status_code=422, detail="File ZIP tidak valid.") from exc
        if not files:
            raise HTTPException(status_code=422, detail="Tidak ada file .md valid di dalam ZIP.")
    else:
        safe_t = _safe_vm_md_path(target)
        files = {safe_t: data.decode("utf-8", "replace")}
    try:
        res = await _hub_getter().import_memory_files(account_id, files, append=append)
        return {"ok": True, **res}
    except KeyError:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan") from None
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Gagal impor file memory: {exc}") from None


def _normalize_pending_item(acct: dict, raw: object) -> dict | None:
    if not isinstance(raw, dict):
        return None
    aid = str(raw.get("approval_id") or raw.get("id") or "")
    if not aid:
        return None
    return {
        "account_id": acct["id"],
        "account_name": acct["name"],
        "approval_id": aid,
        "host": str(raw.get("host") or ""),
        "path": str(raw.get("path") or ""),
        "summary": str(raw.get("summary") or raw.get("action") or raw.get("tool") or "Permintaan izin"),
        "risk": str(raw.get("risk") or "normal"),
    }


async def _poll_account_pending(hub, acct: dict) -> list[dict]:
    import asyncio as _asyncio

    try:
        panel = await _asyncio.wait_for(hub.get_permissions_panel(acct["id"]), timeout=6.0)
    except Exception:
        return []
    if not isinstance(panel, dict):
        return []
    approvals = panel.get("approvals") if isinstance(panel.get("approvals"), dict) else {}
    pending = (
        approvals.get("pending_approvals")
        or approvals.get("pending")
        or panel.get("pending_approvals")
        or panel.get("pending")
        or []
    )
    if not isinstance(pending, list):
        return []
    items = [_normalize_pending_item(acct, p) for p in pending]
    return [x for x in items if x is not None]


@router.get("/api/approvals/pending")
async def get_all_pending_approvals() -> dict:
    """Poll pending Sentinel approvals across every awake account in parallel (Item A)."""
    import asyncio as _asyncio

    assert _hub_getter is not None
    hub = _hub_getter()
    with db.get_db() as conn:
        kill_on = db.kv_get(conn, "auto_allow_kill", "0") == "1"
        accounts = [a for a in db.list_accounts(conn) if a.get("enabled", 1)]
    results = await _asyncio.gather(*(_poll_account_pending(hub, a) for a in accounts)) if accounts else []
    items = [item for sub in results for item in sub]
    return {"ok": True, "kill_switch": kill_on, "total": len(items), "items": items}


@router.get("/api/accounts/{account_id}/permissions")
async def get_permissions(account_id: str) -> dict:
    assert _hub_getter is not None
    try:
        hub = _hub_getter()
        data = await hub.get_permissions_panel(account_id)
        return {"ok": True, **data}
    except KeyError:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan") from None
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Gagal membaca permissions Sentinel: {exc}") from None


@router.post("/api/accounts/{account_id}/permissions/mode")
async def set_permissions_mode(account_id: str, payload: HitlModeIn) -> dict:
    assert _hub_getter is not None
    try:
        res = await _hub_getter().set_hitl_mode(account_id, payload.mode)
        return {"ok": True, "result": res}
    except KeyError:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan") from None
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Gagal mengubah mode permission: {exc}") from None


@router.post("/api/accounts/{account_id}/approvals/{approval_id}/decide")
async def decide_one_approval(account_id: str, approval_id: str, payload: ApprovalDecideIn) -> dict:
    assert _hub_getter is not None
    try:
        res = await _hub_getter().decide_approval(account_id, approval_id, payload.decision)
        return {"ok": True, "result": res}
    except KeyError:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan") from None
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Gagal memutuskan approval: {exc}") from None


@router.post("/api/accounts/{account_id}/approvals/auto-run")
async def run_auto_approve_now(account_id: str) -> dict:
    assert _hub_getter is not None
    with db.get_db() as conn:
        if db.kv_get(conn, "auto_allow_kill", "0") == "1":
            raise HTTPException(status_code=409, detail="Kill Switch Auto-Allow sedang aktif.")
    try:
        approved = await _hub_getter().auto_approve_now(account_id)
        return {"ok": True, "approved": approved, "count": len(approved)}
    except KeyError:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan") from None
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Gagal menjalankan auto-approve: {exc}") from None


class CredentialUpsertIn(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    domains: list[str] = Field(min_length=1, max_length=30)
    value: str = Field(min_length=1, max_length=4000)
    placement: Literal["bearer_header", "custom_header", "query_param"] = "bearer_header"
    header_or_param: str = Field(default="", max_length=80)
    key_name: str = Field(default="Authorization", max_length=80)


@router.get("/api/accounts/{account_id}/credentials")
async def get_credentials_list(account_id: str) -> dict:
    assert _hub_getter is not None
    try:
        return {"ok": True, **(await _hub_getter().list_credentials(account_id))}
    except KeyError:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan") from None
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Gagal membaca Authd vault: {exc}") from None


@router.post("/api/accounts/{account_id}/credentials")
async def upsert_credential_route(account_id: str, payload: CredentialUpsertIn) -> dict:
    assert _hub_getter is not None
    try:
        res = await _hub_getter().register_credential(
            account_id,
            payload.name,
            payload.domains,
            payload.value,
            placement=payload.placement,
            header_or_param=payload.header_or_param,
            key_name=payload.key_name,
        )
        return {"ok": True, "result": res}
    except KeyError:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan") from None
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Gagal menyimpan kredensial ke Authd: {exc}") from None


@router.post("/api/accounts/{account_id}/avatar/from-media/{att_id}")
async def set_avatar_from_media(account_id: str, att_id: str) -> dict:
    """Use an attachment image already saved in Majelis chat as an agent's avatar."""
    assert _hub_getter is not None
    with db.get_db() as conn:
        acct = db.get_account(conn, account_id)
        att = db.get_attachment(conn, att_id)
    if not acct:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan")
    if not att or not str(att.get("mime_type") or "").startswith("image/"):
        raise HTTPException(status_code=404, detail="Gambar lampiran tidak ditemukan")
    try:
        store = _hub_getter().attachment_store
        if store is None:
            raise HTTPException(status_code=500, detail="Attachment store tidak tersedia")
        src_path = store.resolve_path(att["storage_rel"])
        raw = src_path.read_bytes()
        rel = save_avatar_bytes(db.DB_FILE.parent / "avatars", account_id, raw)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"Gagal memakai gambar sebagai avatar: {exc}") from exc
    with db.get_db() as conn:
        db.set_avatar_image(conn, account_id, rel)
    bus.publish("accounts.changed", {"account_id": account_id})
    return {"ok": True, "account_id": account_id, "avatar_image": rel}


@router.post("/api/accounts/{account_id}/avatar/sync-muse")
async def sync_avatar_from_muse_route(account_id: str) -> dict:
    """Pull active native avatar image + interactive MP4 state videos from the agent's muse.ai VM."""
    assert _hub_getter is not None
    try:
        bundle = await _hub_getter().sync_avatar_from_muse(account_id)
        if isinstance(bundle, str):
            bundle = {"avatar_image": bundle, "avatar_videos": {}}
        return {"ok": True, "account_id": account_id, **bundle}
    except KeyError:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan") from None
    except Exception as exc:
        from app.proxy_utils import sanitize_error_text
        raw = sanitize_error_text(str(exc))
        low = raw.lower()
        if any(k in low for k in ("curl: (35)", "curl: (56)", "curl: (60)", "connection was reset", "certificate")):
            detail = (
                "Proxy akun gagal TLS/reset koneksi ke muse.ai. "
                "Ganti ke proxy yang lolos TLS muse.ai atau kosongkan proxy di profil agen, lalu coba lagi. "
                f"({raw[:140]})"
            )
        else:
            detail = f"Gagal sinkron avatar muse.ai: {raw[:220]}"
        raise HTTPException(status_code=502, detail=detail) from None


@router.get("/api/accounts/{account_id}/avatar-video/{variant}")
def serve_avatar_video(account_id: str, variant: str) -> Response:
    """Serve cached interactive MP4 avatar clip for one account state."""
    from fastapi.responses import FileResponse

    from app.avatar_utils import find_avatar_video_file

    path = find_avatar_video_file(db.DB_FILE.parent / "avatars", account_id, variant)
    if not path:
        raise HTTPException(status_code=404, detail="Video avatar tidak ditemukan")
    return FileResponse(
        path,
        media_type="video/mp4",
        content_disposition_type="inline",
        headers={"Cache-Control": "public, max-age=604800", "X-Content-Type-Options": "nosniff"},
    )


@router.delete("/api/accounts/{account_id}/credentials/{cred_name}")
async def remove_credential(account_id: str, cred_name: str) -> dict:
    assert _hub_getter is not None
    try:
        res = await _hub_getter().delete_credential(account_id, cred_name)
        return {"ok": True, "result": res}
    except KeyError:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan") from None
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Gagal menghapus kredensial: {exc}") from None


@router.get("/api/accounts/{account_id}/connectors")
async def get_connectors(account_id: str) -> dict:
    assert _hub_getter is not None
    try:
        data = await _hub_getter().list_connectors(account_id)
        rows = data.get("connectors", []) if isinstance(data, dict) else []
        return {"ok": True, "connectors": rows}
    except KeyError:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan") from None
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Gagal membaca connectors: {exc}") from None


@router.post("/api/accounts/{account_id}/connectors/{connector_id}/{action}")
async def act_connector(account_id: str, connector_id: str, action: Literal["connect", "disconnect"]) -> dict:
    assert _hub_getter is not None
    try:
        res = await _hub_getter().connector_action(account_id, connector_id, action)
        return {"ok": True, "result": res}
    except KeyError:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan") from None
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Gagal {action} connector: {exc}") from None


@router.get("/api/accounts/{account_id}/browser")
async def get_browser_state(account_id: str) -> dict:
    assert _hub_getter is not None
    try:
        return {"ok": True, **(await _hub_getter().browser_context(account_id))}
    except KeyError:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan") from None
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Gagal membaca status browser VM: {exc}") from None


@router.post("/api/accounts/{account_id}/browser/{task_id}/{action}")
async def act_browser_task(account_id: str, task_id: str, action: Literal["takeover", "release", "stop"]) -> dict:
    assert _hub_getter is not None
    try:
        res = await _hub_getter().browser_action(account_id, task_id, action)
        return {"ok": True, "result": res}
    except KeyError:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan") from None
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Gagal {action} browser task: {exc}") from None
