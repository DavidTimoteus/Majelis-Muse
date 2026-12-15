"""Read-only client for an owner-run MuseLink connector.

Verified against Aenvo/MuseLink source (core/api.rs, v0.3). Write and exec are
intentionally not implemented: they need a separate ADR and owner consent.
"""

from __future__ import annotations

import base64
from typing import Any, Final

import httpx

from app.providers import ProviderResult, assert_public_destination, redact, validate_provider_url

MAX_LIST_BYTES: Final = 2_000_000
MAX_READ_BYTES: Final = 2_000_000
ALLOWED_OPERATIONS: Final = frozenset({"list", "read"})


class MuseLinkClient:
    def __init__(self, endpoint: str, token: str, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        value = validate_provider_url(endpoint).rstrip("/")
        self.base = value.removesuffix("/agent/v1")
        self.endpoint = value
        self.token = token
        self._transport = transport

    async def _get(self, path: str, params: dict[str, str]) -> ProviderResult:
        url = f"{self.base}/agent/v1/{path}"
        try:
            await assert_public_destination(url)
        except ValueError as exc:
            return ProviderResult.failure(str(exc))
        async with httpx.AsyncClient(
            transport=self._transport, follow_redirects=False, timeout=30.0
        ) as client:
            try:
                response = await client.get(
                    url, params=params, headers={"Authorization": f"Bearer {self.token}"}
                )
            except httpx.HTTPError as exc:
                return ProviderResult.failure(redact(str(exc), (self.token,)))
        if response.status_code >= 400:
            return ProviderResult.failure(
                redact(f"HTTP {response.status_code}: {response.text}", (self.token,))
            )
        if len(response.content) > MAX_LIST_BYTES:
            return ProviderResult.failure("MuseLink response exceeded the size limit.")
        return ProviderResult.success(response.text)

    async def health(self) -> ProviderResult:
        result = await self._get("health", {})
        if not result.ok:
            return result
        try:
            import json

            payload = json.loads(result.text)
        except ValueError:
            return ProviderResult.failure("Unexpected health response.")
        if payload.get("ok") is not True:
            return ProviderResult.failure("MuseLink health check failed.")
        return ProviderResult.success("ok")

    async def roots(self) -> ProviderResult:
        return await self._get("roots", {})

    async def list_dir(self, root: str, rel_path: str = "") -> ProviderResult:
        return await self._get("list", {"root": root, "path": rel_path})

    async def read_file(self, root: str, rel_path: str) -> ProviderResult:
        return await self._get("read", {"root": root, "path": rel_path})


def build_muselink_client(endpoint: str, token: str, **kwargs: Any) -> MuseLinkClient:
    return MuseLinkClient(endpoint, token, **kwargs)


def decode_read_payload(text: str) -> tuple[str, str]:
    """Return (display_text, edit_version) from a verified read response."""
    import json

    payload: dict[str, Any] = json.loads(text)
    encoding = payload.get("encoding")
    content = payload.get("content", "")
    if encoding == "base64":
        content = base64.b64decode(content).decode("utf-8", "replace")
    return str(content)[:8_000], str(payload.get("edit_version", ""))
