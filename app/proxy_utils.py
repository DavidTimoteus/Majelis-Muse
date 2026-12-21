"""Proxy & VPN hardening utilities for Majelis Muse Studio (v6.6).

Covers:
- Strict URL validation + automatic socks5:// -> socks5h:// remote-DNS upgrade (anti-DNS leak)
- Full scheme proxy dict (http/https/ws/wss/all) so curl_cffi WebSocket never bypasses proxy
- Credential masking & error scrubbing so passwords never leak to UI, DB plaintext, or logs
- GeoIP / region -> Playwright timezone & locale matching
- Real Exit-IP, Country, ISP, and latency diagnostics + Same-IP Warm Cap collision detector
- Pure-Python local asyncio SOCKS5 auth bridge so Chromium supports authenticated SOCKS5
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import time
import urllib.parse
from typing import Any

VALID_PROXY_SCHEMES = ("http", "https", "socks5", "socks5h")
SAME_IP_WARN_CAP = 2
ROLLOUT_COUNTRIES = frozenset({"US", "CA"})

_DATACENTER_MARKERS = (
    "amazon", "aws", "digitalocean", "google cloud", "gcp", "linode", "akamai",
    "vultr", "hetzner", "ovh", "oracle", "m247", "datacamp", "choopa", "contabo",
    "leaseweb", "cloudflare", "nordvpn", "expressvpn", "surfshark", "proton",
    "hosting", "datacenter", "server", "vps",
)

_REGION_LOCK_MARKERS = (
    "not available in your country",
    "not available in your region",
    "country is not supported",
    "region is not supported",
    "tidak tersedia di negara",
    "tidak tersedia di wilayah",
    "region_blocked",
    "geo_blocked",
    "ineligible_region",
)

_QUOTA_OR_VIDEO_LIMIT_MARKERS = (
    "usage limit reached",
    "subscription quota",
    "quota exhausted",
    "quota exceeded",
    "video limit",
    "generation limit",
    "daily limit",
    "weekly limit",
    "tier_limit",
    "rate limit",
    "too many requests",
    "429",
    "kuota habis",
    "batas video",
    "limit video",
)

_VIDEO_INTENT_MARKERS = (
    "video", ".mp4", ".webm", "animasi", "animate", "clip", "klip",
    "movie", "film", "text-to-video", "image-to-video", "generate video",
    "buatkan video", "bikin video", "sedang membuat video", "rendering",
)

_CRED_URL_RE = re.compile(r"((?:https?|socks5h?)://)([^:@/\s]+):([^@/\s]*)@")
_USER_ONLY_URL_RE = re.compile(r"((?:https?|socks5h?)://)([^:@/\s]+)@")

REGION_PROFILES: dict[str, tuple[str, str]] = {
    "US": ("America/New_York", "en-US"),
    "US-E": ("America/New_York", "en-US"),
    "US-W": ("America/Los_Angeles", "en-US"),
    "CA": ("America/Toronto", "en-CA"),
    "UK": ("Europe/London", "en-GB"),
    "GB": ("Europe/London", "en-GB"),
    "DE": ("Europe/Berlin", "de-DE"),
    "NL": ("Europe/Amsterdam", "nl-NL"),
    "FR": ("Europe/Paris", "fr-FR"),
    "CH": ("Europe/Zurich", "de-CH"),
    "SG": ("Asia/Singapore", "en-SG"),
    "JP": ("Asia/Tokyo", "ja-JP"),
    "AU": ("Australia/Sydney", "en-AU"),
    "ID": ("Asia/Jakarta", "id-ID"),
}


def normalize_proxy_url(raw: str | None) -> str:
    """Validate proxy URL and upgrade socks5:// -> socks5h:// for remote DNS resolution."""
    p = (raw or "").strip()
    if not p:
        return ""
    if any(c.isspace() or ord(c) < 32 for c in p):
        raise ValueError("Proxy URL tidak boleh mengandung spasi atau karakter kontrol.")
    parsed = urllib.parse.urlparse(p)
    if parsed.scheme not in VALID_PROXY_SCHEMES or not parsed.hostname:
        raise ValueError("Proxy URL tidak valid (gunakan http/https/socks5/socks5h://host:port).")
    try:
        _ = parsed.port
    except ValueError as exc:
        raise ValueError("Port proxy tidak valid.") from exc
    if parsed.scheme == "socks5":
        return "socks5h://" + p[len("socks5://") :]
    return p


def mask_proxy_url(raw: str | None) -> str:
    """Return display-safe proxy URL with username/password replaced by ***."""
    p = (raw or "").strip()
    if not p:
        return ""
    parsed = urllib.parse.urlparse(p)
    if not parsed.hostname:
        return "***"
    host = parsed.hostname
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    port = ""
    try:
        if parsed.port is not None:
            port = f":{parsed.port}"
    except ValueError:
        port = ""
    auth = "***@" if (parsed.username is not None or parsed.password is not None) else ""
    return f"{parsed.scheme}://{auth}{host}{port}"


def is_masked_proxy(raw: str | None) -> bool:
    """Detect whether a submitted proxy URL is the UI's masked placeholder."""
    p = (raw or "").strip()
    return "://***@" in p or "://***:***@" in p


def sanitize_error_text(text: str) -> str:
    """Scrub embedded proxy credentials from exception strings before logging or returning."""
    if not text:
        return ""
    out = _CRED_URL_RE.sub(r"\1***@", text)
    return _USER_ONLY_URL_RE.sub(r"\1***@", out)


def build_curl_proxies(proxy_url: str | None) -> dict[str, str] | None:
    """Build curl_cffi proxies dict covering HTTP, HTTPS, WS, WSS, and ALL schemes."""
    raw = (proxy_url or "").strip()
    if not raw:
        return None
    p = normalize_proxy_url(raw)
    return {"http": p, "https": p, "ws": p, "wss": p, "all": p}


_PROXY_CONNECT_ERROR_MARKERS = (
    "curl: (28)", "curl: (7)", "curl: (35)", "curl: (56)", "curl: (97)",
    "over proxy", "could not connect", "connection timed out",
    "connection was reset", "cannot complete socks5", "proxy connect aborted",
    "recv failure", "failed to connect",
)


def is_proxy_connect_error(text: str | None) -> bool:
    """Return True when an error string indicates a proxy/network connect failure."""
    low = (text or "").lower()
    return bool(low) and any(m in low for m in _PROXY_CONNECT_ERROR_MARKERS)


def _curl_opt_map(curl_opt_cls: Any, is_http_proxy: bool, has_proxy: bool = False) -> dict[Any, Any]:
    pairs = [("TCP_KEEPALIVE", 1), ("TCP_KEEPIDLE", 30), ("TCP_KEEPINTVL", 15)]
    if has_proxy:
        pairs.append(("CONNECTTIMEOUT", 8))
    if is_http_proxy:
        pairs.append(("HTTPPROXYTUNNEL", 1))
    return {getattr(curl_opt_cls, k): v for k, v in pairs if getattr(curl_opt_cls, k, None) is not None}


def build_ws_curl_options(proxy_url: str | None) -> dict[Any, Any] | None:
    """Enable TCP keepalive on every wss:// socket, 8s connect cap on proxies, and HTTP CONNECT tunneling."""
    raw = (proxy_url or "").strip()
    has_proxy = bool(raw)
    is_http = has_proxy and normalize_proxy_url(raw).startswith(("http://", "https://"))
    try:
        from curl_cffi import CurlOpt

        return _curl_opt_map(CurlOpt, is_http, has_proxy=has_proxy) or None
    except Exception:
        return None


def region_to_browser_profile(region: str | None) -> tuple[str, str]:
    """Return matching (timezone_id, locale) for a region code."""
    code = (region or "US").strip().upper()
    return REGION_PROFILES.get(code, REGION_PROFILES["US"])


def accept_language_for_region(region: str | None) -> str:
    """Return an Accept-Language header matching the account's target region."""
    _, locale = region_to_browser_profile(region)
    lang = locale.split("-", 1)[0]
    if lang == "en":
        return f"{locale},en;q=0.9"
    return f"{locale},{lang};q=0.9,en-US;q=0.8,en;q=0.7"


def classify_ip_risk(isp: str | None, country: str | None) -> dict[str, Any]:
    """Evaluate Exit IP suitability for Meta Muse (datacenter vs residential + rollout region)."""
    isp_low = (isp or "").lower()
    cc = (country or "").strip().upper()
    is_dc = any(m in isp_low for m in _DATACENTER_MARKERS) if isp_low else False
    rollout_ok = (not cc) or (cc in ROLLOUT_COUNTRIES)
    advice = ""
    if cc and not rollout_ok:
        advice = f"Region keluar {cc} di luar wilayah rollout utama Muse (US/CA); disarankan pakai proxy US/CA."
    elif is_dc:
        advice = f"ISP '{isp}' terdeteksi datacenter/VPN publik — rawan verifikasi ekstra atau region block; residential/ISP US lebih stabil."
    return {
        "ip_class": "datacenter" if is_dc else "residential_or_isp",
        "is_datacenter": is_dc,
        "rollout_supported": rollout_ok,
        "region_advice": advice,
    }


def detect_region_lock_text(text: str | None) -> str | None:
    """Detect Meta Muse geo-restriction strings and explain network vs account lock clearly."""
    low = (text or "").lower()
    if any(m in low for m in _REGION_LOCK_MARKERS):
        return (
            "Lock Region Meta Muse terdeteksi! Jika proxy US/CA sudah aktif, kemungkinan profil akun Meta ini "
            "terkunci di region non-rollout (account-level lock) — gunakan/buat akun baru dengan proxy residential US bersih."
        )
    return None


def detect_quota_or_video_limit(text: str | None) -> bool:
    """Detect whether an error or assistant reply signals quota/video generation exhaustion."""
    low = (text or "").lower()
    return any(m in low for m in _QUOTA_OR_VIDEO_LIMIT_MARKERS)


def is_video_intent(prompt: str | None, reply: str | None = "") -> bool:
    """Detect prompts/replies involving video rendering that need extended async media polling."""
    combined = f"{prompt or ''} {reply or ''}".lower()
    return any(m in combined for m in _VIDEO_INTENT_MARKERS)


def dns_mode_label(proxy_url: str | None) -> str:
    p = (proxy_url or "").strip().lower()
    if not p:
        return "direct"
    if p.startswith(("socks5://", "socks5h://")):
        return "remote (socks5h)"
    return "proxy-connect"


def _probe_ipwho(rq: Any, proxies: dict[str, str] | None, proxy_url: str | None, timeout: float) -> tuple[dict[str, Any] | None, str]:
    t0 = time.monotonic()
    try:
        r = rq.get("https://ipwho.is/", impersonate="chrome", proxies=proxies, timeout=timeout)
        latency = int((time.monotonic() - t0) * 1000)
        data = r.json() if r.status_code == 200 else {}
        if data.get("ip"):
            tz = data.get("timezone") if isinstance(data.get("timezone"), dict) else {}
            conn = data.get("connection") if isinstance(data.get("connection"), dict) else {}
            isp_name = str(conn.get("isp") or conn.get("org") or "")
            cc = str(data.get("country_code") or "")
            return {
                "ok": True, "exit_ip": str(data["ip"]), "country": cc,
                "country_name": str(data.get("country") or ""), "isp": isp_name,
                "timezone": str(tz.get("id") or ""), "latency_ms": latency,
                "dns_mode": dns_mode_label(proxy_url), **classify_ip_risk(isp_name, cc),
            }, ""
        return None, ""
    except Exception as exc:
        return None, sanitize_error_text(str(exc))


def _probe_cf_trace(rq: Any, proxies: dict[str, str] | None, proxy_url: str | None, timeout: float) -> tuple[dict[str, Any] | None, str]:
    t0 = time.monotonic()
    try:
        r = rq.get("https://cloudflare.com/cdn-cgi/trace", impersonate="chrome", proxies=proxies, timeout=timeout)
        latency = int((time.monotonic() - t0) * 1000)
        if r.status_code != 200 or not getattr(r, "text", ""):
            return None, f"cdn-cgi/trace HTTP {r.status_code}"
        kv = dict(line.split("=", 1) for line in r.text.splitlines() if "=" in line)
        ip = str(kv.get("ip") or "").strip()
        if not ip:
            return None, "cdn-cgi/trace tanpa IP"
        cc = str(kv.get("loc") or "").strip().upper()
        warp_on = str(kv.get("warp") or "").lower() in ("on", "plus")
        isp_name = "Cloudflare WARP" if warp_on else ""
        return {
            "ok": True, "exit_ip": ip, "country": cc, "country_name": cc,
            "isp": isp_name, "timezone": "", "latency_ms": latency,
            "dns_mode": dns_mode_label(proxy_url), "source": "cloudflare-trace",
            **classify_ip_risk(isp_name, cc),
        }, ""
    except Exception as exc:
        return None, sanitize_error_text(str(exc))


def probe_proxy_exit_ip(proxy_url: str | None, *, timeout: float = 12.0) -> dict[str, Any]:
    """Check actual Exit IP, country, ISP, timezone, and latency through a proxy (or direct)."""
    from curl_cffi import requests as rq

    proxies = build_curl_proxies(proxy_url) if (proxy_url or "").strip() else None
    t0 = time.monotonic()
    res, last_err = _probe_ipwho(rq, proxies, proxy_url, timeout)
    if res is not None:
        return res
    cf_res, cf_err = _probe_cf_trace(rq, proxies, proxy_url, timeout)
    if cf_res is not None:
        return cf_res
    if cf_err:
        last_err = cf_err
    try:
        t1 = time.monotonic()
        r = rq.get("https://api.ipify.org?format=json", impersonate="chrome", proxies=proxies, timeout=timeout)
        if r.status_code == 200 and r.json().get("ip"):
            return {
                "ok": True, "exit_ip": str(r.json()["ip"]), "country": "", "country_name": "",
                "isp": "", "timezone": "", "latency_ms": int((time.monotonic() - t1) * 1000),
                "dns_mode": dns_mode_label(proxy_url),
            }
    except Exception as exc:
        last_err = sanitize_error_text(str(exc))
    return {
        "ok": False, "exit_ip": "", "country": "", "country_name": "", "isp": "", "timezone": "",
        "latency_ms": int((time.monotonic() - t0) * 1000), "dns_mode": dns_mode_label(proxy_url),
        "error": last_err or "Tidak dapat mendeteksi Exit IP.",
    }


def probe_muse_tls(proxy_url: str | None, *, timeout: float = 8.0) -> dict[str, Any]:
    """Verify strict TLS (verify=True) and HTTP reachability directly to https://muse.ai."""
    from curl_cffi import requests as rq

    proxies = build_curl_proxies(proxy_url) if (proxy_url or "").strip() else None
    t0 = time.monotonic()
    try:
        r = rq.get(
            "https://muse.ai/robots.txt",
            impersonate="chrome",
            proxies=proxies,
            verify=True,
            timeout=timeout,
        )
        ms = int((time.monotonic() - t0) * 1000)
        ok = r.status_code < 500
        return {"ok": ok, "status": int(r.status_code), "latency_ms": ms, "error": "" if ok else f"HTTP {r.status_code}"}
    except Exception as exc:
        return {
            "ok": False,
            "status": 0,
            "latency_ms": int((time.monotonic() - t0) * 1000),
            "error": sanitize_error_text(str(exc))[:160],
        }


def _leak_verdict(
    direct_ip: str, proxy_ip: str, proxy_country: str, tls: dict[str, Any], dns_remote: bool
) -> tuple[bool, bool, str]:
    if not proxy_ip:
        return True, False, "Proxy gagal dihubungi — fail-closed aktif (jangan lanjut memakai IP asli)."
    if direct_ip and proxy_ip == direct_ip:
        return True, False, "BOCOR: IP proxy sama dengan IP asli perangkat!"
    if not tls.get("ok"):
        return False, False, f"IP tersembunyi ({proxy_ip}), tetapi TLS muse.ai gagal ({tls.get('error') or 'ERR'})."
    dns_note = "DNS remote aman" if dns_remote else "DNS lewat HTTP proxy"
    return False, True, f"AMAN: {direct_ip or '?'} → {proxy_ip} ({proxy_country or '?'}) · {dns_note}."


def run_leak_test(proxy_url: str | None, *, timeout: float = 10.0) -> dict[str, Any]:
    """Compare host direct IP vs proxied Exit IP + Muse TLS + remote DNS mode (fail-closed audit)."""
    raw = (proxy_url or "").strip()
    direct = probe_proxy_exit_ip("", timeout=timeout)
    direct_ip, direct_country = str(direct.get("exit_ip") or ""), str(direct.get("country") or "")
    if not raw:
        tls = probe_muse_tls("", timeout=timeout)
        return {
            "ok": bool(direct_ip and tls.get("ok")), "has_proxy": False, "fail_closed": False, "leaking": True,
            "direct_ip": direct_ip, "direct_country": direct_country, "proxy_ip": "", "proxy_country": "",
            "dns_mode": "DNS sistem lokal", "muse_tls_ok": bool(tls.get("ok")),
            "latency_ms": int(tls.get("latency_ms") or direct.get("latency_ms") or 0),
            "verdict": "Tidak ada proxy/VPN — koneksi keluar memakai IP asli perangkat.",
        }
    norm = normalize_proxy_url(raw)
    proxied = probe_proxy_exit_ip(norm, timeout=timeout)
    tls = probe_muse_tls(norm, timeout=timeout)
    proxy_ip, proxy_country = str(proxied.get("exit_ip") or ""), str(proxied.get("country") or "")
    leaking, ok, verdict = _leak_verdict(direct_ip, proxy_ip, proxy_country, tls, norm.lower().startswith("socks5h://"))
    return {
        "ok": ok, "has_proxy": True, "fail_closed": True, "leaking": leaking,
        "direct_ip": direct_ip, "direct_country": direct_country, "proxy_ip": proxy_ip, "proxy_country": proxy_country,
        "dns_mode": dns_mode_label(norm), "muse_tls_ok": bool(tls.get("ok")),
        "latency_ms": int(tls.get("latency_ms") or proxied.get("latency_ms") or 0), "verdict": verdict,
    }


def find_ip_collisions(ip_by_owner: dict[str, str], *, cap: int = SAME_IP_WARN_CAP) -> dict[str, Any]:
    """Detect accounts/proxies sharing the same Exit IP (Same-IP Warm Cap)."""
    groups: dict[str, list[str]] = {}
    for owner, ip in ip_by_owner.items():
        clean = (ip or "").strip()
        if clean:
            groups.setdefault(clean, []).append(owner)
    shared = {ip: owners for ip, owners in groups.items() if len(owners) >= 2}
    over_cap = {ip: owners for ip, owners in groups.items() if len(owners) > cap}
    return {
        "cap": cap,
        "shared": shared,
        "over_cap": over_cap,
        "has_collision": bool(shared),
        "exceeds_cap": bool(over_cap),
    }


def parse_playwright_proxy(proxy_url: str | None) -> tuple[dict[str, str] | None, bool]:
    """Return (playwright_proxy_dict, needs_socks5_auth_bridge).

    Chromium natively supports HTTP/HTTPS proxy auth and unauthenticated SOCKS5,
    but rejects username/password credentials on SOCKS5 proxies.
    """
    raw = (proxy_url or "").strip()
    if not raw:
        return None, False
    norm = normalize_proxy_url(raw)
    parsed = urllib.parse.urlparse(norm)
    host = parsed.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    port = f":{parsed.port}" if parsed.port else ""
    is_socks = parsed.scheme in ("socks5", "socks5h")
    scheme = "socks5" if is_socks else parsed.scheme
    has_auth = bool(parsed.username or parsed.password)
    if is_socks and has_auth:
        return None, True
    cfg: dict[str, str] = {"server": f"{scheme}://{host}{port}"}
    if parsed.username:
        cfg["username"] = urllib.parse.unquote(parsed.username)
    if parsed.password:
        cfg["password"] = urllib.parse.unquote(parsed.password)
    return cfg, False


class Socks5AuthBridge:
    """Ephemeral 127.0.0.1 unauthenticated SOCKS5 -> upstream authenticated SOCKS5 bridge.

    Allows Playwright Chromium (which lacks native SOCKS5 auth) to authenticate
    transparently to an upstream SOCKS5 proxy while keeping remote DNS resolution intact.
    """

    def __init__(self, upstream_url: str) -> None:
        parsed = urllib.parse.urlparse(normalize_proxy_url(upstream_url))
        if not parsed.hostname or not parsed.port:
            raise ValueError("Upstream SOCKS5 membutuhkan host dan port.")
        self.up_host = parsed.hostname
        self.up_port = int(parsed.port)
        self.up_user = urllib.parse.unquote(parsed.username or "").encode("utf-8")
        self.up_pass = urllib.parse.unquote(parsed.password or "").encode("utf-8")
        self._server: asyncio.AbstractServer | None = None
        self.local_port: int = 0

    @property
    def local_url(self) -> str:
        return f"socks5://127.0.0.1:{self.local_port}"

    async def start(self) -> str:
        self._server = await asyncio.start_server(self._handle_client, "127.0.0.1", 0)
        sock = self._server.sockets[0]
        self.local_port = int(sock.getsockname()[1])
        return self.local_url

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
            with contextlib.suppress(Exception):
                await self._server.wait_closed()
            self._server = None

    async def _pipe(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                data = await reader.read(32_768)
                if not data:
                    break
                writer.write(data)
                await writer.drain()
        except Exception:
            pass
        finally:
            with contextlib.suppress(Exception):
                writer.close()

    async def _upstream_connect(self) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        ur, uw = await asyncio.wait_for(asyncio.open_connection(self.up_host, self.up_port), timeout=15.0)
        # RFC 1928 method negotiation: offer user/pass (0x02) and no-auth (0x00)
        uw.write(b"\x05\x02\x00\x02")
        await uw.drain()
        ver_method = await asyncio.wait_for(ur.readexactly(2), timeout=10.0)
        if ver_method[0] != 5 or ver_method[1] == 0xFF:
            uw.close()
            raise ConnectionError("Upstream SOCKS5 menolak metode autentikasi.")
        if ver_method[1] == 0x02:
            # RFC 1929 username/password subnegotiation
            auth_pkt = bytes([1, len(self.up_user)]) + self.up_user + bytes([len(self.up_pass)]) + self.up_pass
            uw.write(auth_pkt)
            await uw.drain()
            auth_resp = await asyncio.wait_for(ur.readexactly(2), timeout=10.0)
            if auth_resp[1] != 0:
                uw.close()
                raise PermissionError("Autentikasi username/password SOCKS5 ditolak.")
        return ur, uw

    async def _handle_client(self, cr: asyncio.StreamReader, cw: asyncio.StreamWriter) -> None:
        uw: asyncio.StreamWriter | None = None
        try:
            head = await asyncio.wait_for(cr.readexactly(2), timeout=10.0)
            if head[0] != 5:
                return
            await asyncio.wait_for(cr.readexactly(head[1]), timeout=10.0)
            cw.write(b"\x05\x00")
            await cw.drain()

            ur, uw = await self._upstream_connect()
            t1 = asyncio.create_task(self._pipe(cr, uw))
            t2 = asyncio.create_task(self._pipe(ur, cw))
            await asyncio.gather(t1, t2, return_exceptions=True)
        except Exception:
            pass
        finally:
            with contextlib.suppress(Exception):
                cw.close()
            if uw is not None:
                with contextlib.suppress(Exception):
                    uw.close()
