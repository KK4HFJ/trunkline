"""A shell on this computer, with the same methods as an SSH channel."""
import os
import shutil
import sys
import threading

WINDOWS = os.name == "nt"


def shells():
    """[(name, command)] for this computer, default first."""
    if not WINDOWS:
        sh = os.environ.get("SHELL") or shutil.which("bash") or "/bin/sh"
        # Mac apps start with a bare PATH, so ask for a login shell there.
        return [(os.path.basename(sh), [sh, "-l"] if sys.platform == "darwin" else [sh])]
    found = []
    for name, exe in (("PowerShell 7", "pwsh.exe"), ("PowerShell", "powershell.exe"),
                      ("Command Prompt", "cmd.exe"), ("WSL", "wsl.exe")):
        if path := shutil.which(exe):
            found.append((name, [path]))
    return found


class LocalShell:
    def __init__(self, command, folder=None, cols=80, rows=24):
        env = {**os.environ, "TERM": "xterm-256color", "COLORTERM": "truecolor"}
        folder = folder if folder and os.path.isdir(folder) else os.path.expanduser("~")
        if WINDOWS:
            from winpty import PtyProcess
        else:
            from ptyprocess import PtyProcess
        self.proc = PtyProcess.spawn(command, cwd=folder, env=env, dimensions=(rows, cols))

    def recv(self, n):
        try:
            data = self.proc.read(n)
        except (EOFError, OSError):
            return b""
        return data.encode("utf-8", "replace") if isinstance(data, str) else data

    def sendall(self, data):
        self.proc.write(data.decode("utf-8", "replace") if WINDOWS else data)

    def resize_pty(self, cols, rows):
        self.proc.setwinsize(rows, cols)

    def close(self):
        def stop():
            try:
                self.proc.terminate(force=True)
            except Exception:
                pass
        threading.Thread(target=stop, daemon=True).start()
