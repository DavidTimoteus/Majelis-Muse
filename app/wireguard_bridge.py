"""Native Multi-WireGuard -> local SOCKS5 bridge via sing-box (Windows/Linux/macOS, no Docker).

Each imported WireGuard .conf is mapped 1:1 to a dedicated loopback SOCKS5 port
(127.0.0.1:10810+) with fail-closed routing (`final: "block"`) so traffic never
falls back to the host ISP IP if a VPN tunnel drops.
"""

from __future__ import annotations

import base64
import configparser
import json
import logging
import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

log = logging.getLogger("majelis.wg_bridge")

WG_PORT_START = 10810
WG_PORT_MAX = 10899
CREATE_NO_WINDOW = 0x08000000
SINGBOX_DOWNLOAD_URL = "https://github.com/SagerNet/sing-box/releases"


def _parse_endpoint(raw: str) -> tuple[str, int]:
    ep = (raw or "").strip()
    if not ep:
        raise ValueError("WireGuard [Peer] Endpoint wajib diisi (host:port).")
    if ep.startswith("["):
        host, sep, port_s = ep[1:].partition("]:")
    else:
        host, sep, port_s = ep.rpartition(":")
    if not sep or not host or not port_s.isdigit():
        raise ValueError(f"Format Endpoint WireGuard tidak valid: {ep!r}")
    port = int(port_s)
    if not (1 <= port <= 65535):
        raise ValueError("Port Endpoint WireGuard di luar rentang 1-65535.")
    return host.strip(), port


def _parse_reserved(raw: str) -> list[int] | None:
    s = (raw or "").strip()
    if not s:
        return None
    if "," in s:
        nums = [int(p.strip()) for p in s.split(",") if p.strip()]
        if len(nums) == 3 and all(0 <= n <= 255 for n in nums):
            return nums
        raise ValueError("Reserved WireGuard harus 3 angka 0-255 (contoh: 12,34,56).")
    raw_bytes = base64.b64decode(s)
    if len(raw_bytes) != 3:
        raise ValueError("Reserved base64 harus tepat 3 byte.")
    return list(raw_bytes)


def _read_wg_sections(conf_text: str) -> tuple[configparser.SectionProxy, configparser.SectionProxy]:
    text = (conf_text or "").strip()
    if not text or "[Interface]" not in text or "[Peer]" not in text:
        raise ValueError("Konfigurasi WireGuard harus memiliki bagian [Interface] dan [Peer].")
    cp = configparser.ConfigParser(interpolation=None)
    try:
        cp.read_string(text)
    except configparser.Error as exc:
        raise ValueError(f"Format .conf WireGuard tidak valid: {exc}") from exc
    if not cp.has_section("Interface") or not cp.has_section("Peer"):
        raise ValueError("Bagian [Interface] atau [Peer] tidak ditemukan.")
    return cp["Interface"], cp["Peer"]


def parse_wireguard_conf(conf_text: str) -> dict[str, Any]:
    """Parse and validate a WireGuard INI .conf (ProtonVPN, Windscribe, Mullvad, WARP/wgcf)."""
    iface, peer = _read_wg_sections(conf_text)
    priv = iface.get("PrivateKey", "").strip()
    addr_raw = iface.get("Address", "").strip()
    pub = peer.get("PublicKey", "").strip()
    ep_raw = peer.get("Endpoint", "").strip()
    if not all((priv, pub, addr_raw, ep_raw)):
        raise ValueError("PrivateKey, Address, PublicKey, dan Endpoint wajib ada di .conf WireGuard.")

    host, port = _parse_endpoint(ep_raw)
    mtu_s = iface.get("MTU", "").strip()
    mtu = int(mtu_s) if mtu_s.isdigit() else 1280
    out: dict[str, Any] = {
        "private_key": priv,
        "local_address": [a.strip() for a in addr_raw.split(",") if a.strip()],
        "peer_public_key": pub,
        "server": host,
        "server_port": port,
        "mtu": max(1200, min(1500, mtu)),
    }
    psk = peer.get("PresharedKey", "").strip()
    if psk:
        out["pre_shared_key"] = psk
    reserved = _parse_reserved(peer.get("Reserved", "") or iface.get("Reserved", ""))
    if reserved:
        out["reserved"] = reserved
    allowed_raw = peer.get("AllowedIPs", "").strip()
    if allowed_raw:
        allowed_list = [a.strip() for a in allowed_raw.split(",") if a.strip()]
        if allowed_list:
            out["allowed_ips"] = allowed_list
    ka_s = peer.get("PersistentKeepalive", "").strip()
    if ka_s.isdigit():
        ka = max(0, min(300, int(ka_s)))
        if ka > 0:
            out["persistent_keepalive_interval"] = ka
    return out


def _build_tls_block(server: str, sec: str, sni: str, fp: str, pbk: str, sid: str) -> dict[str, Any] | None:
    low = (sec or "").lower()
    if low not in ("tls", "reality"):
        return None
    tls: dict[str, Any] = {"enabled": True, "server_name": sni or server}
    if fp:
        tls["utls"] = {"enabled": True, "fingerprint": fp}
    if low == "reality":
        tls["reality"] = {"enabled": True, "public_key": pbk, "short_id": sid}
    return tls


def _build_transport_block(net_type: str, path: str, host: str, service_name: str = "") -> dict[str, Any] | None:
    low = (net_type or "tcp").lower()
    if low == "ws":
        t: dict[str, Any] = {"type": "ws", "path": path or "/"}
        if host:
            t["headers"] = {"Host": host}
        return t
    if low == "grpc":
        return {"type": "grpc", "service_name": service_name or path.lstrip("/")}
    return None


def _valid_port(val: Any) -> int:
    s = str(val or "").strip()
    if not s.isdigit() or not (1 <= int(s) <= 65535):
        raise ValueError("Port di luar rentang 1-65535.")
    return int(s)


def _attach_opt_tls_transport(out: dict[str, Any], tls: dict[str, Any] | None, tr: dict[str, Any] | None) -> dict[str, Any]:
    if tls:
        out["tls"] = tls
    if tr:
        out["transport"] = tr
    return out


def parse_vless_uri(uri: str) -> dict[str, Any]:
    """Parse a vless:// URI (TCP/WS/gRPC + TLS/REALITY) into a sing-box outbound dict."""
    import urllib.parse

    raw = (uri or "").strip()
    if not raw.lower().startswith("vless://"):
        raise ValueError("Link harus diawali vless://")
    p = urllib.parse.urlparse(raw)
    uuid_val, host = urllib.parse.unquote(p.username or "").strip(), (p.hostname or "").strip()
    if not uuid_val or not host:
        raise ValueError("Format VLESS tidak lengkap (butuh uuid@host:port).")
    q = urllib.parse.parse_qs(p.query)
    g = lambda k, d="": (q.get(k, [d])[0] or d).strip()
    out: dict[str, Any] = {
        "kind": "vless", "label": urllib.parse.unquote(p.fragment or "").strip()[:80],
        "server": host, "server_port": _valid_port(p.port), "uuid": uuid_val,
    }
    if g("flow"):
        out["flow"] = g("flow")
    tls = _build_tls_block(host, g("security", "none"), g("sni") or g("peer"), g("fp"), g("pbk"), g("sid"))
    tr = _build_transport_block(g("type", "tcp"), g("path", "/"), g("host"), g("serviceName"))
    return _attach_opt_tls_transport(out, tls, tr)


def _s(d: dict[str, Any], k: str, default: str = "") -> str:
    val = d.get(k)
    return (str(val) if val is not None else default).strip()


def parse_vmess_uri(uri: str) -> dict[str, Any]:
    """Parse a base64 JSON vmess:// URI into a sing-box outbound dict."""
    raw = (uri or "").strip()
    if not raw.lower().startswith("vmess://"):
        raise ValueError("Link harus diawali vmess://")
    b64 = raw[8:].strip().split("#", 1)[0]
    try:
        data = json.loads(base64.b64decode(b64 + "=" * (-len(b64) % 4)).decode("utf-8"))
    except Exception as exc:
        raise ValueError(f"Payload VMess base64/JSON tidak valid: {exc}") from exc
    host, uid = _s(data, "add"), _s(data, "id")
    if not host or not uid:
        raise ValueError("Field add, port, dan id wajib ada di link VMess.")
    out: dict[str, Any] = {
        "kind": "vmess", "label": _s(data, "ps")[:80],
        "server": host, "server_port": _valid_port(data.get("port")), "uuid": uid,
        "alter_id": int(data.get("aid") or 0), "security": _s(data, "scy", "auto") or "auto",
    }
    tls_on = _s(data, "tls").lower() in ("tls", "1", "true")
    sni = _s(data, "sni") or _s(data, "host") or host
    tls = {"enabled": True, "server_name": sni} if tls_on else None
    tr = _build_transport_block(_s(data, "net", "tcp"), _s(data, "path", "/"), _s(data, "host"))
    return _attach_opt_tls_transport(out, tls, tr)


def parse_proxy_uri(uri: str) -> dict[str, Any]:
    low = (uri or "").strip().lower()
    if low.startswith("vless://"):
        return parse_vless_uri(uri)
    if low.startswith("vmess://"):
        return parse_vmess_uri(uri)
    raise ValueError("Format link tidak didukung (gunakan vless:// atau vmess://).")


def _endpoint_from_wg_tunnel(t: dict[str, Any], out_tag: str) -> dict[str, Any]:
    """Build official sing-box 1.11-1.14 WireGuard endpoint object."""
    peer: dict[str, Any] = {
        "address": t["server"],
        "port": int(t["server_port"]),
        "public_key": t["peer_public_key"],
        "allowed_ips": list(t.get("allowed_ips") or ["0.0.0.0/0", "::/0"]),
    }
    if t.get("pre_shared_key"):
        peer["pre_shared_key"] = t["pre_shared_key"]
    if t.get("reserved"):
        peer["reserved"] = list(t["reserved"])
    keepalive = int(t.get("persistent_keepalive_interval") or 0)
    if keepalive > 0:
        peer["persistent_keepalive_interval"] = keepalive
    return {
        "type": "wireguard",
        "tag": out_tag,
        "system": False,
        "address": list(t["local_address"]),
        "private_key": t["private_key"],
        "mtu": int(t.get("mtu") or 1280),
        "peers": [peer],
    }


def _outbound_from_tunnel(t: dict[str, Any], out_tag: str) -> dict[str, Any]:
    kind = str(t.get("kind") or "wireguard").lower()
    out: dict[str, Any] = {
        "type": kind, "tag": out_tag, "server": t["server"],
        "server_port": int(t["server_port"]), "uuid": t["uuid"],
    }
    if kind == "vmess":
        out.update({"alter_id": int(t.get("alter_id") or 0), "security": t.get("security") or "auto"})
    elif t.get("flow"):
        out["flow"] = t["flow"]
    return _attach_opt_tls_transport(out, t.get("tls"), t.get("transport"))


def build_singbox_config(tunnels: list[dict[str, Any]]) -> dict[str, Any]:
    """Generate a fail-closed sing-box 1.14 config mapping 1 loopback SOCKS5 port -> 1 WireGuard/VLESS/VMess peer."""
    inbounds: list[dict[str, Any]] = []
    endpoints: list[dict[str, Any]] = []
    outbounds: list[dict[str, Any]] = []
    rules: list[dict[str, Any]] = []
    first_wg_tag = ""

    for t in tunnels:
        tid = str(t["id"])
        in_tag = f"socks-{tid}"
        out_tag = f"out-{tid}"
        inbounds.append({
            "type": "socks",
            "tag": in_tag,
            "listen": "127.0.0.1",
            "listen_port": int(t["local_port"]),
        })
        kind = str(t.get("kind") or "wireguard").lower()
        if kind in ("vless", "vmess"):
            outbounds.append(_outbound_from_tunnel(t, out_tag))
        else:
            endpoints.append(_endpoint_from_wg_tunnel(t, out_tag))
            if not first_wg_tag:
                first_wg_tag = out_tag
        rules.append({"inbound": [in_tag], "outbound": out_tag})

    rules.append({"action": "reject"})
    dns_server: dict[str, Any] = {"type": "udp", "tag": "wg-dns", "server": "1.1.1.1"}
    if first_wg_tag and not outbounds:
        dns_server["detour"] = first_wg_tag
    return {
        "log": {"level": "warn", "timestamp": True},
        "dns": {"servers": [dns_server]},
        "inbounds": inbounds,
        "endpoints": endpoints,
        "outbounds": outbounds,
        "route": {"rules": rules, "default_domain_resolver": "wg-dns"},
    }


def _expected_singbox_asset() -> tuple[str, str]:
    import platform

    sysname = platform.system().lower()
    mach = platform.machine().lower()
    arch = "arm64" if mach in ("arm64", "aarch64") else "amd64"
    if sysname.startswith("win"):
        return f"windows-{arch}.zip", "sing-box.exe"
    if sysname == "darwin":
        return f"darwin-{arch}.tar.gz", "sing-box"
    return f"linux-{arch}.tar.gz", "sing-box"


def _parse_checksum_for_asset(text: str, asset_name: str) -> str:
    for line in (text or "").splitlines():
        parts = line.strip().split()
        if len(parts) >= 2 and parts[-1].lstrip("*") == asset_name and len(parts[0]) == 64:
            return parts[0].lower()
    return ""


def _extract_singbox_archive(archive_path: Path, exe_name: str, dest: Path) -> None:
    import tarfile
    import zipfile

    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_out = dest.with_suffix(dest.suffix + ".tmp")
    if archive_path.suffix == ".zip":
        with zipfile.ZipFile(archive_path, "r") as zf:
            match = next((n for n in zf.namelist() if Path(n).name == exe_name), None)
            if not match:
                raise RuntimeError(f"{exe_name} tidak ditemukan di dalam arsip.")
            tmp_out.write_bytes(zf.read(match))
    else:
        with tarfile.open(archive_path, "r:gz") as tf:
            member = next((m for m in tf.getmembers() if m.isfile() and Path(m.name).name == exe_name), None)
            if not member:
                raise RuntimeError(f"{exe_name} tidak ditemukan di dalam arsip.")
            extracted = tf.extractfile(member)
            if extracted is None:
                raise RuntimeError(f"Gagal membaca {exe_name} dari arsip.")
            tmp_out.write_bytes(extracted.read())
    os.replace(tmp_out, dest)
    try:
        os.chmod(dest, 0o755)
    except OSError:
        pass


def _download_and_verify(url: str, expected_sha256: str, out_path: Path) -> None:
    import hashlib
    import urllib.request

    req = urllib.request.Request(url, headers={"User-Agent": "Majelis-Muse-Studio"})
    h = hashlib.sha256()
    with urllib.request.urlopen(req, timeout=90.0) as resp, open(out_path, "wb") as handle:
        while chunk := resp.read(65_536):
            h.update(chunk)
            handle.write(chunk)
    actual = h.hexdigest().lower()
    if actual != expected_sha256.lower():
        out_path.unlink(missing_ok=True)
        raise RuntimeError(f"SHA-256 tidak cocok (expected {expected_sha256[:12]}…, got {actual[:12]}…).")


def _resolve_asset_sha256(pkg: dict[str, Any], assets: list[dict[str, Any]]) -> str:
    """Resolve official SHA-256 hex digest from GitHub asset.digest or a release checksum file."""
    import urllib.request

    digest = str(pkg.get("digest") or "").strip()
    if digest.lower().startswith("sha256:"):
        hex_part = digest[7:].lower()
        if len(hex_part) == 64 and all(c in "0123456789abcdef" for c in hex_part):
            return hex_part
    chk = next(
        (a for a in assets if "checksum" in str(a.get("name", "")).lower() or str(a.get("name", "")).lower().endswith("sha256sums")),
        None,
    )
    if not chk:
        return ""
    req = urllib.request.Request(str(chk["browser_download_url"]), headers={"User-Agent": "Majelis-Muse-Studio"})
    with urllib.request.urlopen(req, timeout=20.0) as resp:
        return _parse_checksum_for_asset(resp.read().decode("utf-8", "replace"), str(pkg["name"]))


def install_singbox_binary(root_dir: Path) -> dict[str, Any]:
    """Download latest SagerNet/sing-box release, verify SHA-256 checksum, and install into bin/."""
    import tempfile
    import urllib.request

    suffix, exe_name = _expected_singbox_asset()
    api_url = "https://api.github.com/repos/SagerNet/sing-box/releases/latest"
    req = urllib.request.Request(api_url, headers={"User-Agent": "Majelis-Muse-Studio", "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=15.0) as resp:
        rel = json.loads(resp.read().decode("utf-8"))
    assets = rel.get("assets") or []
    pkg = next(
        (
            a for a in assets
            if str(a.get("name", "")).endswith(suffix)
            and "android" not in str(a.get("name", "")).lower()
            and "legacy" not in str(a.get("name", "")).lower()
        ),
        None,
    )
    if not pkg:
        raise RuntimeError(f"Aset rilis sing-box ({suffix}) tidak tersedia. Unduh manual dari {SINGBOX_DOWNLOAD_URL}.")
    expected_sha = _resolve_asset_sha256(pkg, assets)
    if not expected_sha:
        raise RuntimeError(f"Checksum SHA-256 untuk {pkg['name']} tidak tersedia. Unduh manual dari {SINGBOX_DOWNLOAD_URL}.")
    dest = root_dir / "bin" / exe_name
    with tempfile.TemporaryDirectory() as td:
        archive = Path(td) / str(pkg["name"])
        _download_and_verify(str(pkg["browser_download_url"]), expected_sha, archive)
        _extract_singbox_archive(archive, exe_name, dest)
    return {
        "ok": True,
        "version": str(rel.get("tag_name") or ""),
        "asset": str(pkg["name"]),
        "sha256": expected_sha,
        "binary_path": str(dest),
    }


def find_singbox_binary(root_dir: Path) -> Path | None:
    """Locate sing-box executable from env, project bin/, or PATH."""
    env_bin = os.environ.get("MAJELIS_SINGBOX_BIN", "").strip()
    if env_bin and Path(env_bin).is_file():
        return Path(env_bin)
    exe_name = "sing-box.exe" if os.name == "nt" else "sing-box"
    local_bin = root_dir / "bin" / exe_name
    if local_bin.is_file():
        return local_bin
    found = shutil.which(exe_name) or shutil.which("sing-box")
    return Path(found) if found else None


class WireGuardBridgeManager:
    """Lifecycle controller for the silent background sing-box process (zero zombies)."""

    def __init__(self, root_dir: Path, data_dir: Path) -> None:
        self.root_dir = root_dir
        self.data_dir = data_dir
        self.config_path = data_dir / "singbox.json"
        self.log_path = data_dir / "singbox.log"
        self._proc: subprocess.Popen | None = None

    def is_running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def status(self, tunnel_count: int = 0) -> dict[str, Any]:
        binary = find_singbox_binary(self.root_dir)
        running = self.is_running()
        return {
            "binary_found": binary is not None,
            "binary_path": str(binary) if binary else "",
            "expected_path": str(self.root_dir / "bin" / ("sing-box.exe" if os.name == "nt" else "sing-box")),
            "running": running,
            "pid": self._proc.pid if running and self._proc else None,
            "tunnel_count": tunnel_count,
            "download_url": SINGBOX_DOWNLOAD_URL,
        }

    def write_config(self, tunnels: list[dict[str, Any]]) -> Path:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        cfg = build_singbox_config(tunnels)
        raw = json.dumps(cfg, indent=2).encode("utf-8")
        tmp = self.config_path.with_suffix(".json.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
        os.replace(tmp, self.config_path)
        return self.config_path

    def stop(self) -> None:
        if self._proc is None:
            return
        proc = self._proc
        self._proc = None
        if proc.poll() is not None:
            return
        try:
            proc.terminate()
            proc.wait(timeout=4)
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=2)
            except Exception:
                pass

    def _tail_log_line(self) -> str:
        try:
            lines = [ln.strip() for ln in self.log_path.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
            return lines[-1][:240] if lines else ""
        except OSError:
            return ""

    def reload(self, tunnels: list[dict[str, Any]]) -> dict[str, Any]:
        """Regenerate singbox.json and restart the silent background bridge if binary & tunnels exist."""
        self.stop()
        if not tunnels:
            return {**self.status(0), "ok": True, "detail": "Tidak ada tunnel WireGuard aktif."}
        self.write_config(tunnels)
        binary = find_singbox_binary(self.root_dir)
        if not binary:
            return {
                **self.status(len(tunnels)),
                "ok": False,
                "detail": (
                    f"Config singbox.json siap untuk {len(tunnels)} tunnel, tetapi binary sing-box belum ditemukan. "
                    f"Unduh sing-box dari {SINGBOX_DOWNLOAD_URL} dan letakkan di bin/sing-box.exe."
                ),
            }
        flags = CREATE_NO_WINDOW if os.name == "nt" else 0
        with open(self.log_path, "ab") as logf:
            self._proc = subprocess.Popen(
                [str(binary), "run", "-c", str(self.config_path)],
                cwd=str(self.data_dir),
                stdout=logf,
                stderr=logf,
                stdin=subprocess.DEVNULL,
                creationflags=flags,
            )
        time.sleep(0.25)
        if not self.is_running():
            last_err = self._tail_log_line()
            return {
                **self.status(len(tunnels)),
                "ok": False,
                "detail": f"sing-box berhenti saat startup: {last_err or 'cek data/singbox.log'}",
            }
        return {
            **self.status(len(tunnels)),
            "ok": True,
            "detail": f"sing-box aktif (PID {self._proc.pid}) untuk {len(tunnels)} tunnel WireGuard.",
        }
