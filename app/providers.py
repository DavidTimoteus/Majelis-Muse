"""Provider protocol parsing, validation, and HTTP adapters.

No implicit fallback and no demo response exists here. A provider either
returns real text from the configured endpoint or a bounded, redacted error.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import re
import socket
from dataclasses import dataclass, field
from typing import Any, Final
from urllib.parse import urlsplit

import httpx

MAX_RESPONSE_BYTES: Final = 2_000_000
DEFAULT_TIMEOUT: Final = 120.0


# ---------------------------------------------------------------------------
# Parsing (unit tested, protocol-shape tolerant)
# ---------------------------------------------------------------------------


def _content_text(content: object) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict) and isinstance(part.get("text"), str):
                parts.append(part["text"])
        return "".join(parts)
    return ""


def _extract_sse(payload: str) -> str:
    """Collect text from OpenAI SSE `data:` frames using explicit LF/CRLF splits (FM-10 safe)."""
    collected: list[str] = []
    for raw_line in payload.replace("\r\n", "\n").split("\n"):
        line = raw_line.strip()
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if not data or data == "[DONE]":
            continue
        try:
            event = json.loads(data)
        except json.JSONDecodeError:
            continue
        text = extract_openai_text(event)
        if text:
            collected.append(text)
    return "".join(collected).strip()


def _extract_openai_mapping(payload: dict) -> str:
    """Read text from a parsed OpenAI JSON object."""
    choices = payload.get("choices")
    if isinstance(choices, list) and choices:
        choice = choices[0]
        if isinstance(choice, dict):
            for container in (choice.get("message"), choice.get("delta")):
                if isinstance(container, dict):
                    content = _content_text(container.get("content"))
                    if content:
                        return content.strip()
            text = choice.get("text")
            if isinstance(text, str):
                return text.strip()
    output_text = payload.get("output_text")
    return output_text.strip() if isinstance(output_text, str) else ""


def extract_openai_text(payload: object) -> str:
    """Read common OpenAI JSON, SSE, delta, array-content, and plain-text forms."""
    if not isinstance(payload, str):
        return _extract_openai_mapping(payload) if isinstance(payload, dict) else ""
    stripped = payload.strip()
    if not stripped:
        return ""
    if stripped.startswith("data:"):
        return _extract_sse(stripped)
    try:
        decoded = json.loads(stripped)
    except json.JSONDecodeError:
        return stripped
    if decoded == payload:
        return stripped
    return extract_openai_text(decoded)


def extract_gemini_text(payload: object) -> str:
    """Extract text parts from the documented Gemini generateContent response."""
    if not isinstance(payload, dict):
        return ""
    candidates = payload.get("candidates")
    if not isinstance(candidates, list):
        return ""
    for candidate in candidates:
        if not isinstance(candidate, dict):
            continue
        content = candidate.get("content")
        if not isinstance(content, dict) or not isinstance(content.get("parts"), list):
            continue
        parts = [
            part["text"]
            for part in content["parts"]
            if isinstance(part, dict) and isinstance(part.get("text"), str)
        ]
        if parts:
            return "".join(parts).strip()
    return ""


# ---------------------------------------------------------------------------
# URL validation and SSRF hardening
# ---------------------------------------------------------------------------


def _endpoint_shape(value: str) -> tuple[object, bool, bool]:
    """Parse and classify the endpoint host; reject embedded secrets."""
    parsed = urlsplit(value)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("Endpoint must use http or https and include a host.")
    if parsed.username or parsed.password:
        raise ValueError("Do not put credentials in the endpoint URL.")
    if parsed.query or parsed.fragment:
        raise ValueError("Endpoint URL must not contain a query or fragment.")
    try:
        address = ipaddress.ip_address(parsed.hostname.strip("[]"))
        return parsed, address.is_loopback, address.is_global
    except ValueError:
        hostname = parsed.hostname.lower().rstrip(".")
        loopback = hostname == "localhost" or hostname.endswith(".localhost")
        return parsed, loopback, False


def _check_endpoint_policy(parsed: object, loopback: bool, public: bool) -> None:
    if parsed.scheme == "http":
        if not loopback:
            raise ValueError("HTTP is allowed only for a local loopback gateway; use HTTPS remotely.")
        return
    if loopback:
        return
    hostname = parsed.hostname.lower().rstrip(".")
    if hostname in {"localhost", "metadata.google.internal"} or hostname.endswith(".local"):
        raise ValueError("Private/local HTTPS endpoints are not allowed.")
    if not public and _is_ip_literal(parsed.hostname):
        raise ValueError("Non-public IP literals are not allowed.")


def validate_provider_url(raw_url: str) -> str:
    """Allow HTTPS public endpoints or HTTP loopback gateways; refuse URL secrets."""
    value = raw_url.strip().rstrip("/")
    parsed, loopback, public = _endpoint_shape(value)
    _check_endpoint_policy(parsed, loopback, public)
    return value


def _is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host.strip("[]"))
        return True
    except ValueError:
        return False


async def assert_public_destination(raw_url: str) -> None:
    """Resolve DNS before connecting; every address must be globally routable."""
    parsed = urlsplit(raw_url)
    if parsed.scheme == "http":
        return  # already constrained to loopback by validate_provider_url
    host = parsed.hostname
    if not host or _is_ip_literal(host):
        return
    try:
        infos = await asyncio.to_thread(socket.getaddrinfo, host, None)
    except (socket.gaierror, OSError) as exc:
        raise ValueError("Endpoint hostname could not be resolved.") from exc
    addresses = {info[4][0] for info in infos}
    if not addresses:
        raise ValueError("Endpoint hostname could not be resolved.")
    for address in addresses:
        try:
            ip = ipaddress.ip_address(address)
        except ValueError as exc:
            raise ValueError("Endpoint resolved to an invalid address.") from exc
        if not ip.is_global:
            raise ValueError("Endpoint resolved to a private or reserved address.")


def redact(text: str, secrets: tuple[str, ...]) -> str:
    """Remove credentials from an upstream error before it is stored or shown."""
    cleaned = text
    for secret in secrets:
        if secret:
            cleaned = cleaned.replace(secret, "[REDACTED]")
    cleaned = re.sub(r"Bearer\s+[A-Za-z0-9._\-]+", "Bearer [REDACTED]", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"(?i)(api[_-]?key[\"']?\s*[:=]\s*)[\"']?[^\s,\"}]+", r"\1[REDACTED]", cleaned)
    return cleaned[:400]


# ---------------------------------------------------------------------------
# Result type and adapters
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ProviderResult:
    ok: bool
    text: str = ""
    error: str = ""
    models: tuple[str, ...] = field(default_factory=tuple)

    @classmethod
    def success(cls, text: str) -> "ProviderResult":
        return cls(ok=True, text=text)

    @classmethod
    def failure(cls, error: str) -> "ProviderResult":
        return cls(ok=False, error=error[:400])


class _BaseClient:
    def __init__(
        self,
        endpoint: str,
        credential: str,
        model_id: str,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        self.endpoint = validate_provider_url(endpoint)
        self.credential = credential
        self.model_id = model_id.strip()
        self._transport = transport
        self._timeout = httpx.Timeout(timeout)

    async def _request(self, method: str, url: str, **kwargs: Any) -> ProviderResult:
        try:
            await assert_public_destination(url)
        except ValueError as exc:
            return ProviderResult.failure(str(exc))
        headers = dict(kwargs.pop("headers", {}))
        async with httpx.AsyncClient(
            transport=self._transport,
            follow_redirects=False,
            timeout=self._timeout,
        ) as client:
            try:
                response = await client.request(method, url, headers=headers, **kwargs)
            except httpx.HTTPError as exc:
                return ProviderResult.failure(redact(str(exc), (self.credential,)))
        if response.status_code >= 400:
            return ProviderResult.failure(
                redact(f"HTTP {response.status_code}: {response.text}", (self.credential,))
            )
        if len(response.content) > MAX_RESPONSE_BYTES:
            return ProviderResult.failure("Provider response exceeded the size limit.")
        return ProviderResult.success(response.text)

    @staticmethod
    def _parse(raw: str, extractor) -> ProviderResult:
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            payload = raw
        text = extractor(payload)
        return ProviderResult.success(text) if text else ProviderResult.failure("Provider returned no text.")


class MuseClient(_BaseClient):
    """OpenAI-compatible adapter for an owner-managed Muse gateway."""

    async def chat(
        self, messages: list[dict[str, str]], temperature: float = 0.2, max_tokens: int | None = None
    ) -> ProviderResult:
        url = f"{self.endpoint}/chat/completions"
        payload = {
            "model": self.model_id,
            "messages": messages,
            "temperature": temperature,
            "stream": False,
        }
        if max_tokens:
            payload["max_tokens"] = max_tokens
        result = await self._request(
            "POST",
            url,
            headers={
                "Authorization": f"Bearer {self.credential}",
                "Content-Type": "application/json",
            },
            json=payload,
        )
        return result if not result.ok else self._parse(result.text, extract_openai_text)

    async def list_models(self) -> ProviderResult:
        url = f"{self.endpoint}/models"
        result = await self._request(
            "GET", url, headers={"Authorization": f"Bearer {self.credential}"}
        )
        if not result.ok:
            return result
        try:
            payload = json.loads(result.text)
            ids = tuple(str(item.get("id")) for item in payload.get("data", []) if isinstance(item, dict) and item.get("id"))
        except (json.JSONDecodeError, AttributeError):
            return ProviderResult.failure("Unexpected /models response shape.")
        return ProviderResult(ok=True, models=ids)


class GeminiClient(_BaseClient):
    """Native Google Generative Language REST adapter."""

    DEFAULT_ENDPOINT: Final[str] = "https://generativelanguage.googleapis.com/v1beta/models"

    def __init__(self, endpoint: str, credential: str, model_id: str, **kwargs: Any) -> None:
        super().__init__(endpoint or self.DEFAULT_ENDPOINT, credential, model_id, **kwargs)

    @staticmethod
    def _to_contents(messages: list[dict[str, str]]) -> tuple[str, list[dict[str, Any]]]:
        system_parts: list[str] = []
        contents: list[dict[str, Any]] = []
        for message in messages:
            role = message.get("role", "user")
            text = message.get("content", "")
            if role == "system":
                system_parts.append(text)
                continue
            gemini_role = "model" if role == "assistant" else "user"
            contents.append({"role": gemini_role, "parts": [{"text": text}]})
        if not contents:
            contents.append({"role": "user", "parts": [{"text": ""}]})
        return "\n\n".join(system_parts), contents

    async def chat(
        self, messages: list[dict[str, str]], temperature: float = 0.2, max_tokens: int | None = None
    ) -> ProviderResult:
        system_instruction, contents = self._to_contents(messages)
        payload: dict[str, Any] = {
            "contents": contents,
            "generationConfig": {
                "temperature": temperature,
                "maxOutputTokens": max_tokens or 2048,
            },
        }
        if system_instruction:
            payload["systemInstruction"] = {"parts": [{"text": system_instruction}]}
        url = f"{self.endpoint}/{self.model_id}:generateContent"
        result = await self._request(
            "POST",
            url,
            headers={"x-goog-api-key": self.credential, "Content-Type": "application/json"},
            json=payload,
        )
        return result if not result.ok else self._parse(result.text, extract_gemini_text)

    async def list_models(self) -> ProviderResult:
        result = await self._request("GET", self.endpoint, headers={"x-goog-api-key": self.credential})
        if not result.ok:
            return result
        try:
            payload = json.loads(result.text)
            ids = tuple(
                str(item["name"]).removeprefix("models/")
                for item in payload.get("models", [])
                if isinstance(item, dict) and item.get("name")
            )
        except (json.JSONDecodeError, AttributeError):
            return ProviderResult.failure("Unexpected /models response shape.")
        return ProviderResult(ok=True, models=ids)


def build_client(setting: dict, credential: str, **kwargs: Any) -> _BaseClient:
    """Construct the matching adapter from a decrypted setting row."""
    provider_type = setting["provider_type"]
    shared = dict(endpoint=setting["endpoint"], credential=credential, model_id=setting["model_id"], **kwargs)
    if provider_type in {"muse", "openai_compat", "openrouter", "nim", "ollama"}:
        return MuseClient(**shared)
    if provider_type == "gemini":
        return GeminiClient(**shared)
    raise ValueError(f"Unsupported provider type: {provider_type}")
