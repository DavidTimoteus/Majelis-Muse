"""Silent launcher for the Majelis Muse Studio hybrid Electron desktop shell."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

CREATE_NO_WINDOW = 0x08000000


def main() -> int:
    root = Path(__file__).resolve().parent
    desktop = root / "desktop"
    bin_name = "electron.cmd" if os.name == "nt" else "electron"
    electron_bin = desktop / "node_modules" / ".bin" / bin_name
    if not electron_bin.is_file():
        sys.stderr.write(
            "Electron belum terpasang. Jalankan:\n"
            f"  cd \"{desktop}\" && npm install --no-audit --no-fund\n"
        )
        return 1
    flags = CREATE_NO_WINDOW if os.name == "nt" else 0
    proc = subprocess.Popen(
        [str(electron_bin), str(desktop)],
        cwd=str(root),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
        creationflags=flags,
    )
    print(f"Majelis Muse Desktop diluncurkan (PID {proc.pid}).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
