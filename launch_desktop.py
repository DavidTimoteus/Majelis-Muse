"""Silent launcher for the Majelis Muse Studio hybrid Electron desktop shell."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

CREATE_NO_WINDOW = 0x08000000


def install_desktop_shortcut(root: Path) -> Path:
    """Create a silent Windows Desktop shortcut for Majelis Muse Studio (zero CMD window)."""
    if os.name != "nt":
        raise RuntimeError("Shortcut otomatis hanya didukung di Windows.")
    launcher = root / "launch_desktop.py"
    py_exe = shutil.which("pythonw") or shutil.which("pyw") or sys.executable
    desktop_dir = Path(os.path.join(os.path.expanduser("~"), "Desktop"))
    lnk_path = desktop_dir / "Majelis Muse Studio.lnk"
    ps = (
        "$ws = New-Object -ComObject WScript.Shell; "
        f"$s = $ws.CreateShortcut('{str(lnk_path).replace(chr(39), chr(39)*2)}'); "
        f"$s.TargetPath = '{str(py_exe).replace(chr(39), chr(39)*2)}'; "
        f"$s.Arguments = '\"{launcher}\"'; "
        f"$s.WorkingDirectory = '{str(root).replace(chr(39), chr(39)*2)}'; "
        "$s.WindowStyle = 7; "
        "$s.Description = 'Majelis Muse Studio (Native muse.ai 0ms + Diskusi Tim)'; "
        "$s.Save()"
    )
    subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
        check=True,
        creationflags=CREATE_NO_WINDOW,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    return lnk_path


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    root = Path(__file__).resolve().parent
    if "--install-shortcut" in args:
        lnk = install_desktop_shortcut(root)
        print(f"Shortcut Desktop dibuat: {lnk}")
        return 0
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
