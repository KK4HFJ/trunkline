"""`trunkline --check [FILE]`: does this installation work? Uses a temporary folder, and
leaves saved sites, passwords, and settings alone."""
import json
import os
import platform
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def run(app):
    """Returns (all good, report)."""
    import paramiko
    from PySide6.QtCore import qVersion

    from . import __version__, aiconfig, app as gui, archive, core, editing, sites
    from .localshell import shells
    rows = []

    def until(f, limit=60):
        end = time.time() + limit
        while time.time() < end:
            app.processEvents()
            if r := f():
                return r
            time.sleep(0.02)
        raise TimeoutError("no answer in time")

    def look(name, job):
        try:
            rows.append((True, name, str(job() or "")))
        except BaseException as e:
            rows.append((False, name, f"{type(e).__name__}: {e}"))

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        was = core.APP_DIR, core.KNOWN_HOSTS, aiconfig.PORT
        core.APP_DIR = Path(d) / "app"
        core.KNOWN_HOSTS = core.APP_DIR / "known_hosts"
        w = None

        def window():
            nonlocal w
            w = gui.Window()
            w.show()
            until(lambda: w.terms() and w.terms()[0].bridge.is_ready)

        def terminal():
            t, out = w.terms()[0], []
            time.sleep(1)
            t.bridge.send("echo works-$((40+2))\r" if os.name != "nt" else "echo ('works-' + (40+2))\r")

            def read():
                t.page().runJavaScript("(()=>{const b=term.buffer.active;let s='';for(let i=0;i<b.length;i++)"
                                       "s+=b.getLine(i).translateToString(true)+'\\n';return s})()", 0, out.append)
                until(lambda: out, 10)
                return "works-42" in (out.pop() or "")
            until(read)
            return shells()[0][0]

        def key():
            sites.make_key(Path(d) / "key")
            return paramiko.Ed25519Key.from_private_key_file(str(Path(d) / "key")).get_name()

        def encrypted_zip():
            (Path(d) / "a.txt").write_text("hello")
            fs, z = core.LocalFS(), str(Path(d) / "a.zip")
            archive.compress(fs, [str(Path(d) / "a.txt")], z, "pw")
            folder, bad = archive.extract(fs, z, "pw")
            assert not bad and (Path(folder) / "a.txt").read_text() == "hello"

        def helper():
            import socket
            with socket.socket() as s:
                s.bind(("127.0.0.1", 0))
                aiconfig.PORT = s.getsockname()[1]
            w.a_ai.trigger()
            ask = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                        "protocolVersion": "2025-06-18", "capabilities": {},
                        "clientInfo": {"name": "check", "version": "1"}}},
                   {"jsonrpc": "2.0", "method": "notifications/initialized"},
                   {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "status", "arguments": {}}}]
            home = Path(d) / "home"                  # the helper finds its settings by the home folder
            home.mkdir()
            (home / ".trunkline").mkdir()
            (home / ".trunkline/ai.json").write_text((core.APP_DIR / "ai.json").read_text("utf-8"), "utf-8")
            p = subprocess.Popen(aiconfig.helper(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL, env={**os.environ, "HOME": str(home), "USERPROFILE": str(home)},
                                 creationflags=0x08000000 if os.name == "nt" else 0)
            import threading
            got = []
            threading.Thread(target=lambda: got.extend(iter(p.stdout.readline, b"")), daemon=True).start()
            try:
                for m in ask:
                    p.stdin.write(json.dumps(m).encode() + b"\n")
                    p.stdin.flush()
                answer = until(lambda: next((x for x in got if b'"id":2' in x.replace(b" ", b"")), None))
            finally:
                p.kill()
                w.a_ai.trigger()
            assert b"This computer" in answer, answer
            assert Path(aiconfig.helper()[0]).is_absolute(), f"{aiconfig.helper()[0]} is not a full path"
            return Path(aiconfig.helper()[0]).name

        for name, job in (("window", window), ("local terminal", terminal), ("AI access through the helper", helper),
                          ("SSH key", key), ("encrypted ZIP", encrypted_zip),
                          ("text editors", lambda: ", ".join(n for n, _ in editing.editors()) or "none found")):
            look(name, job)
        rows.append((True, "password store", "yes" if sites.store_ok() else "none, so passwords can't be saved"))
        if w:
            w.ai.stop()
            for t in w.terms():
                t.stop()
            w.hide()
        core.APP_DIR, core.KNOWN_HOSTS, aiconfig.PORT = was
    good = all(ok for ok, *_ in rows)
    head = (f"Trunkline {__version__}, Qt {qVersion()}, Python {platform.python_version()}, {platform.platform()}, "
            f"{platform.machine()}, {'packaged' if getattr(sys, 'frozen', False) else 'from source'}")
    return good, "\n".join([head, *(f"{'ok    ' if ok else 'FAILED'}  {n}{': ' + s if s else ''}" for ok, n, s in rows),
                            "Everything works." if good else "Something doesn't work."])
