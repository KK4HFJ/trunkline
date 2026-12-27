"""Checks this computer. Needs no SSH server, no admin rights, and leaves your
own Trunkline settings and passwords alone:

    python -m pytest tests/test_selfcheck.py -v
"""
import os
import socket
import sys
import threading
import time

import keyring
import paramiko
import pytest
from keyring.backend import KeyringBackend

from trunkline import aiconfig, aihost, archive, core, localshell, sites


class Mem(KeyringBackend):
    priority = 5
    def __init__(self): super().__init__(); self.d = {}
    def get_password(self, s, u): return self.d.get((s, u))
    def set_password(self, s, u, p): self.d[s, u] = p
    def delete_password(self, s, u): del self.d[s, u]


@pytest.fixture(autouse=True)
def apart(tmp_path, monkeypatch):
    """A home folder and password store of their own."""
    home = tmp_path / "home"; home.mkdir()
    for k in ("HOME", "USERPROFILE"): monkeypatch.setenv(k, str(home))
    monkeypatch.setattr(core, "APP_DIR", home / ".trunkline"); monkeypatch.setattr(core, "KNOWN_HOSTS", home / ".trunkline/known_hosts")
    s = socket.socket(); s.bind(("127.0.0.1", 0)); monkeypatch.setattr(aiconfig, "PORT", s.getsockname()[1]); s.close()
    old = keyring.get_keyring(); keyring.set_keyring(Mem()); yield; keyring.set_keyring(old)


# ---- a small SSH server inside the test

class Handle(paramiko.SFTPHandle):
    def stat(self): return paramiko.SFTPAttributes.from_stat(os.fstat(self.readfile.fileno()))
    def chattr(self, attr): return paramiko.SFTP_OK


class Files(paramiko.SFTPServerInterface):
    def __init__(self, server, *a, **k): super().__init__(server); self.root = server.root
    def _p(self, path): return os.path.join(self.root, self.canonicalize(path).lstrip("/"))
    def _do(self, fn):
        try: fn(); return paramiko.SFTP_OK
        except OSError as e: return paramiko.SFTPServer.convert_errno(e.errno)
    def _st(self, fn, path):
        try: return paramiko.SFTPAttributes.from_stat(fn(self._p(path)))
        except OSError as e: return paramiko.SFTPServer.convert_errno(e.errno)
    def stat(self, path): return self._st(os.stat, path)
    def lstat(self, path): return self._st(os.lstat, path)
    def list_folder(self, path):
        try: return [paramiko.SFTPAttributes.from_stat(os.stat(os.path.join(self._p(path), n)), n) for n in os.listdir(self._p(path))]
        except OSError as e: return paramiko.SFTPServer.convert_errno(e.errno)
    def open(self, path, flags, attr):
        try: fd = os.open(self._p(path), flags | getattr(os, "O_BINARY", 0), 0o644)
        except OSError as e: return paramiko.SFTPServer.convert_errno(e.errno)
        mode = "ab" if flags & os.O_APPEND else "wb" if flags & os.O_WRONLY else "r+b" if flags & os.O_RDWR else "rb"
        h = Handle(flags); h.readfile = h.writefile = os.fdopen(fd, mode); return h
    def remove(self, path): return self._do(lambda: os.remove(self._p(path)))
    def rename(self, a, b): return self._do(lambda: os.rename(self._p(a), self._p(b)))
    def posix_rename(self, a, b): return self._do(lambda: os.replace(self._p(a), self._p(b)))
    def mkdir(self, path, attr): return self._do(lambda: os.mkdir(self._p(path)))
    def rmdir(self, path): return self._do(lambda: os.rmdir(self._p(path)))
    def chattr(self, path, attr): return paramiko.SFTP_OK


class Server(paramiko.ServerInterface):
    def __init__(self, root): self.root = root
    def get_allowed_auths(self, user): return "password"
    def check_auth_password(self, user, pw): return paramiko.AUTH_SUCCESSFUL if (user, pw) == ("steve", "pw") else paramiko.AUTH_FAILED
    def check_channel_request(self, kind, n): return paramiko.OPEN_SUCCEEDED if kind == "session" else paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED
    def check_channel_pty_request(self, *a): return True
    def check_channel_window_change_request(self, *a): return True
    def check_channel_shell_request(self, ch): threading.Thread(target=self._shell, args=(ch,), daemon=True).start(); return True
    def _shell(self, ch):
        ch.sendall(b"pi$ ")
        while data := ch.recv(1000): ch.sendall(data.replace(b"\r", b"\r\nheard you\r\npi$ "))


@pytest.fixture
def server(tmp_path):
    root = tmp_path / "server"; root.mkdir(); key = paramiko.RSAKey.generate(2048); logins = []
    s = socket.socket(); s.bind(("127.0.0.1", 0)); s.listen(5)
    def serve():
        while True:
            try: c, _ = s.accept()
            except OSError: return
            t = paramiko.Transport(c); t.add_server_key(key); t.set_subsystem_handler("sftp", paramiko.SFTPServer, Files); logins.append(t)
            t.start_server(server=Server(str(root)), event=threading.Event())
    threading.Thread(target=serve, daemon=True).start(); yield s.getsockname()[1], root
    s.close()
    for t in logins: t.close()


def login(server, asked=None):
    return core.Session("127.0.0.1", server[0], "steve", "pw", ask_host_key=lambda *a: (asked.append(a) if asked is not None else None) or True)


# ---- the checks

def test_files_over_ssh(server, tmp_path):
    asked = []; login(server, asked).close(); s = login(server, asked); assert len(asked) == 1      # the server's key was remembered
    with pytest.raises(paramiko.AuthenticationException): core.Session("127.0.0.1", server[0], "steve", "wrong", ask_host_key=lambda *a: True)
    here, back = tmp_path / "here", tmp_path / "back"; (here / "sub").mkdir(parents=True); back.mkdir(); L, R = core.LocalFS(), s.transfer
    body = os.urandom(3_000_000); (here / "big.bin").write_bytes(body); (here / "sub/line ends.txt").write_bytes(b"a\r\nb\n")
    def copy(a, p, b, d, over=False): return core.run_plan(core.make_plan(a, [p], b, d), a, b, over)
    assert copy(L, str(here), R, "/") == (2, []) and (server[1] / "here/big.bin").read_bytes() == body
    assert copy(R, "/here", L, str(back)) == (2, []) and (back / "here/sub/line ends.txt").read_bytes() == b"a\r\nb\n" and (back / "here/big.bin").read_bytes() == body
    (here / "big.bin").write_bytes(b"new"); assert copy(L, str(here), R, "/", True) == (2, []) and (server[1] / "here/big.bin").read_bytes() == b"new"
    archive.compress(R, ["/here"], "/h.zip", "secret"); assert b"line ends" in (server[1] / "h.zip").read_bytes()
    with pytest.raises(archive.NeedPassword): archive.extract(R, "/h.zip", "nope")
    assert archive.extract(R, "/h.zip", "secret") == ("/h", []) and (server[1] / "h/here/big.bin").read_bytes() == b"new"
    s.browse.remove_tree("/h"); assert not (server[1] / "h").exists(); s.close()


def test_zip_on_this_computer(tmp_path):
    L = core.LocalFS(); (tmp_path / "d/e").mkdir(parents=True); (tmp_path / "d/e/f.txt").write_text("x")
    for name, pw in (("a.zip", ""), ("b.zip", "pw"), ("c.tar.gz", "")):
        out = str(tmp_path / name); assert archive.compress(L, [str(tmp_path / "d")], out, pw) == []
        folder, bad = archive.extract(L, out, pw); assert bad == [] and open(os.path.join(folder, "d", "e", "f.txt")).read() == "x"


def test_local_terminal():
    found = localshell.shells(); assert found; print("Shells:", [n for n, _ in found])
    sh = localshell.LocalShell(found[0][1]); buf = b""; end = time.time() + 30
    threading.Timer(1.5, lambda: (sh.resize_pty(100, 30), sh.sendall(b"echo one-two\r"))).start()
    def read():
        nonlocal buf
        while d := sh.recv(4096): buf += d
    t = threading.Thread(target=read, daemon=True); t.start()
    while buf.count(b"one-two") < 2 and time.time() < end: time.sleep(.1)
    assert buf.count(b"one-two") >= 2, buf[-500:]; sh.close(); t.join(10); assert not t.is_alive()


def test_the_helper_has_a_full_path_wherever_trunkline_was_started(tmp_path, monkeypatch):
    (tmp_path / "trunkline-mcp.exe").write_text(""); monkeypatch.setattr(sys, "executable", str(tmp_path / "trunkline.exe"))
    monkeypatch.chdir(tmp_path); assert aiconfig.helper() == [str(tmp_path / "trunkline-mcp.exe")]


def test_saved_sites_and_keys(tmp_path):
    s = sites.Site("pi", 22, "steve"); sites.put_site(s); assert sites.load_sites() == [s] and sites.set_secret(s, "p") and sites.get_secret(s) == "p"
    sites.make_key(tmp_path / "k"); assert b"\r" not in (tmp_path / "k").read_bytes(); paramiko.Ed25519Key.from_private_key_file(str(tmp_path / "k"))


def test_ai_access_through_the_helper(tmp_path):
    import anyio
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    asked = []; h = aihost.Host(lambda r, s: asked.append(r) or "once", lambda t: None, lambda: {"sessions": [], "roots": [(None, str(tmp_path))]}, lambda: None)
    cmd = aiconfig.helper()
    async def talk():
        async with stdio_client(StdioServerParameters(command=cmd[0], args=cmd[1:], env=dict(os.environ))) as s, ClientSession(*s[:2]) as c:
            await c.initialize(); r = await c.call_tool("status", {}); assert r.is_error        # off until you turn it on
            h.start(); r = await c.call_tool("run_command", {"where": "local", "command": "echo from-the-ai"})
            assert "from-the-ai" in r.content[0].text and "Exit status 0" in r.content[0].text and len(asked) == 1
            r = await c.call_tool("run_command", {"where": "local", "command": "sleep 30", "timeout": 2}); assert r.is_error and "Stopped after 2" in r.content[0].text
    try: anyio.run(talk)
    finally: h.stop()


@pytest.mark.skipif(os.name != "nt" or not os.environ.get("CI"), reason="a click elsewhere would spoil it, so only on GitHub's Windows")
def test_opens_on_top():
    import ctypes, subprocess
    from ctypes import wintypes
    from PySide6.QtWidgets import QApplication, QWidget
    from trunkline.app import to_front
    app = QApplication.instance() or QApplication(sys.argv); user = ctypes.WinDLL("user32"); kind = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user.GetForegroundWindow.restype = wintypes.HWND; user.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]; user.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]; user.IsWindowVisible.argtypes = [wintypes.HWND]
    user.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND] + [ctypes.c_int] * 4 + [wintypes.UINT]
    def order():                                 # visible windows, the top one first
        out = []; user.EnumWindows(kind(lambda h, _: out.append(h) or True), 0); return [h for h in out if user.IsWindowVisible(h)]
    def name(h): b = ctypes.create_unicode_buffer(80); user.GetWindowTextW(h, b, 80); return b.value
    w = QWidget(); w.resize(500, 400); w.show(); app.processEvents(); me = int(w.winId())
    p = subprocess.Popen([sys.executable, "-c", "from PySide6.QtWidgets import *; a = QApplication([]); w = QLabel('x'); w.setWindowTitle('Some other program'); w.resize(500, 400); w.show(); a.exec()"])
    try:
        end = time.time() + 60; other = None
        while other is None and time.time() < end: app.processEvents(); time.sleep(.2); other = next((h for h in order() if name(h) == "Some other program"), None)
        assert other, [name(h) for h in order()]; time.sleep(1); app.processEvents(); user.SetWindowPos(me, 1, 0, 0, 0, 0, 0x13)     # ours to the back
        before = order(); assert before.index(me) > before.index(other); to_front(w); app.processEvents(); time.sleep(.5); app.processEvents(); after = order()
        print("on top:", after.index(me) < after.index(other), "| has the keyboard:", user.GetForegroundWindow() == me); assert after.index(me) < after.index(other)
        assert not user.GetWindowLongW(me, -20) & 8, "it must not stay above everything"
    finally: p.kill(); w.close()


def test_window(server, tmp_path, monkeypatch):
    from PySide6.QtCore import qVersion
    from PySide6.QtWidgets import QApplication
    from trunkline import app as A, panes, work
    print("Qt", qVersion(), "on", sys.platform)
    class NoSettings:
        def __init__(self, *a): pass
        def value(self, k, d=None): return d
        def setValue(self, *a): pass
    monkeypatch.setattr(A, "QSettings", NoSettings); said = []
    fake = lambda par, title, text, *a, **k: said.append((title, text)) or A.B.Yes
    monkeypatch.setattr(A, "message", fake); monkeypatch.setattr(panes, "message", fake); monkeypatch.setattr(A.Window, "offer_key", lambda *a: None)
    app = QApplication.instance() or QApplication(sys.argv); work.start(); w = A.Window(); w.show()
    def until(f, t=40):
        end = time.time() + t
        while time.time() < end:
            app.processEvents()
            if f(): return
            time.sleep(.01)
        raise AssertionError(f"timed out; messages so far: {said}")
    def screen(t):
        out = []; t.page().runJavaScript("(()=>{const b=term.buffer.active;let s='';for(let i=0;i<b.length;i++)s+=b.getLine(i).translateToString(true)+'\\n';return s})()", 0, out.append)
        until(lambda: out); return out[0] or ""
    t = w.terms()[0]; until(lambda: t.bridge.is_ready); time.sleep(1.5); t.bridge.input("echo aa-bb\r"); until(lambda: screen(t).count("aa-bb") >= 2)
    w.connect_to(sites.Site("127.0.0.1", server[0], "steve"), "pw", keep=True); until(lambda: w.session and w.right.is_remote() and w.right.path)
    r = w.term; assert r.remote; until(lambda: r.bridge.is_ready); r.bridge.input("hello\r"); until(lambda: "heard you" in screen(r))
    d = tmp_path / "up"; d.mkdir(); (d / "f.txt").write_text("x"); w.left.go(str(d)); until(lambda: [e.name for e in w.left.model.rows] == ["f.txt"])
    w.left.view.selectAll(); w.copy_from(w.left); until(lambda: w.jobs == 0 and (server[1] / "f.txt").exists())
    w.disconnect_(); w.close(); assert [x[0] for x in said] == ["New server"], said
