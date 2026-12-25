"""`trunkline --shortcut`: a Start menu or app menu entry with the icon."""
import os
import subprocess
import sys
from pathlib import Path

ASSETS = Path(__file__).parent / "assets"


def _program():
    folder = Path(sys.executable).parent
    return folder / ("trunkline.exe" if os.name == "nt" else "trunkline")


def desktop_entry(program, icon):
    quoted = '"' + str(program).translate({ord(c): "\\" + c for c in '"`$\\'}).replace("%", "%%") + '"'
    return ("[Desktop Entry]\nType=Application\nName=Trunkline\nComment=SSH terminals and file transfer\n"
            f"Exec={quoted}\nIcon={icon}\nTerminal=false\nCategories=Network;FileTransfer;System;\n"
            "StartupWMClass=trunkline\n")


def windows_script(program, icon):
    q = lambda p: "'" + str(p).replace("'", "''") + "'"
    return ("$f = Join-Path ([Environment]::GetFolderPath('Programs')) 'Trunkline.lnk'; "
            "$s = (New-Object -ComObject WScript.Shell).CreateShortcut($f); "
            f"$s.TargetPath = {q(program)}; $s.IconLocation = {q(icon)}; "
            "$s.Description = 'SSH terminals and file transfer'; $s.Save()")


def make():
    """Returns a sentence saying what was done."""
    program = _program()
    if not program.exists():
        raise OSError(f"Trunkline isn't installed at {program}. Install it with pip first.")
    if os.name == "nt":
        r = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                            windows_script(program, ASSETS / "icon.ico")],
                           capture_output=True, text=True, creationflags=0x08000000)
        if r.returncode:
            raise OSError(r.stderr.strip() or "Windows wouldn't make the shortcut.")
        return "Trunkline is now in your Start menu."
    if sys.platform == "darwin":
        raise OSError("Shortcuts aren't supported on a Mac yet.")
    base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "applications"
    base.mkdir(parents=True, exist_ok=True)
    (base / "trunkline.desktop").write_text(desktop_entry(program, ASSETS / "icon.png"), "utf-8")
    return "Trunkline is now in your app menu, under Internet."
