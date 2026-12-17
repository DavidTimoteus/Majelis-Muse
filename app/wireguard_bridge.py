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
    return out


def build_singbox_config(tunnels: list[dict[str, Any]]) -> dict[str, Any]:
    """Generate a fail-closed sing-box JSON config mapping 1 loopback SOCKS5 port -> 1 WireGuard peer."""
    inbounds: list[dict[str, Any]] = []
    outbounds: list[dict[str, Any]] = []
    rules: list[dict[str, Any]] = []

    for t in tunnels:
        tid = str(t["id"])
        in_tag = f"socks-{tid}"
        out_tag = f"wg-{tid}"
        inbounds.append({
            "type": "socks",
            "tag": in_tag,
            "listen": "127.0.0.1",
            "listen_port": int(t["local_port"]),
        })
        wg_out: dict[str, Any] = {
            "type": "wireguard",
            "tag": out_tag,
            "server": t["server"],
            "server_port": int(t["server_port"]),
            "local_address": list(t["local_address"]),
            "private_key": t["private_key"],
            "peer_public_key": t["peer_public_key"],
            "mtu": int(t.get("mtu") or 1280),
        }
        if t.get("pre_shared_key"):
            wg_out["pre_shared_key"] = t["pre_shared_key"]
        if t.get("reserved"):
            wg_out["reserved"] = t["reserved"]
        outbounds.append(wg_out)
        rules.append({"inbound": [in_tag], "outbound": out_tag})

    outbounds.append({"type": "block", "tag": "block"})
    return {
        "log": {"level": "warn", "timestamp": True},
        "inbounds": inbounds,
        "outbounds": outbounds,
        "route": {"rules": rules, "final": "block"},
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
        return {
            **self.status(len(tunnels)),
            "ok": self.is_running(),
            "detail": f"sing-box aktif (PID {self._proc.pid}) untuk {len(tunnels)} tunnel WireGuard.",
        }
