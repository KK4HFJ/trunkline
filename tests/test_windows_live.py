"""Against Microsoft's own SSH server, on a real Windows Server. See tools/windows_ssh_server.ps1."""
import os, subprocess, threading, time
import keyring, paramiko, pytest
from trunkline import aihost, archive as ar, core, editing, sites

HOST = os.environ.get("TRUNKLINE_WINDOWS_SSH"); L = core.LocalFS()
pytestmark = pytest.mark.skipif(not HOST, reason="needs a Windows SSH server")


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "APP_DIR", tmp_path / "app"); monkeypatch.setattr(core, "KNOWN_HOSTS", tmp_path / "app/known_hosts")


def login(who="tluser", password=None): return core.Session(HOST, 22, who, password or os.environ[who.upper() + "_PASSWORD"], ask_host_key=lambda *a: True)


@pytest.fixture
def s():
    s = login(); yield s; s.close()


@pytest.fixture
def box(s):
    p = s.browse.join(s.browse.home(), f"box {time.time_ns()}"); s.browse.mkdir(p); yield p; s.browse.remove_tree(p)


def copy(a, paths, b, dst, overwrite=False, **k): return core.run_plan(core.make_plan(a, [str(p) for p in paths], b, str(dst)), a, b, overwrite, **k)
def names(fs, p): return sorted(e.name for e in fs.listdir(p))


def screen(ch, want, t=20):
    got, end = b"", time.time() + t; ch.settimeout(.3)
    while time.time() < end:
        try: got += ch.recv(65536)
        except TimeoutError: pass
        if want in got: return got.decode("utf-8", "replace")
    raise AssertionError(f"never saw {want}: {got!r}")


def test_who_we_are_talking_to(s):
    assert s.windows and not s.browse.has_modes and s.browse.home().startswith("/C:/Users/tluser"); print("banner:", s.client.get_transport().remote_version, "| name:", s.host_name()); assert s.host_name()
    drives = names(s.browse, "/"); print("drives:", drives); assert "C:" in drives and s.browse.join("/", "C:") == "/C:" and "Users" in names(s.browse, "/C:") and s.browse.parent("/C:") == "/" and s.browse.real("/C:")
    with pytest.raises(paramiko.AuthenticationException) as e: login(password="wrong")
    assert "user name or password is wrong" in core.explain(e.value, "wrong", "")


def test_files_there_and_back(s, box, tmp_path):
    R = s.transfer; t = tmp_path / "Weather station"; (t / "empty").mkdir(parents=True); (t / "h\u00e9 & (1).txt").write_text("hi"); (t / "big.bin").write_bytes(os.urandom(6_000_000)); (t / "none").touch()
    assert copy(L, [t], R, box) == (3, []); there = R.join(box, t.name); assert names(R, there) == sorted(["big.bin", "empty", "h\u00e9 & (1).txt", "none"])
    back = tmp_path / "back"; back.mkdir(); assert copy(R, [there], L, back) == (3, []); assert (back / t.name / "big.bin").read_bytes() == (t / "big.bin").read_bytes() and (back / t.name / "h\u00e9 & (1).txt").read_text() == "hi"
    assert abs(R.stat(R.join(there, "big.bin")).st_mtime - (t / "big.bin").stat().st_mtime) < 3
    # replace, skip, and nothing left lying about
    (t / "none").write_text("now some"); assert copy(L, [t], R, box) == (0, []) and R.stat(R.join(there, "none")).st_size == 0 and copy(L, [t], R, box, True) == (3, []) and R.stat(R.join(there, "none")).st_size == 8
    R.rename(R.join(there, "none"), R.join(there, "some")); assert "some" in names(R, there)
    with pytest.raises(FileExistsError): R.rename(R.join(there, "some"), R.join(there, "big.bin"))
    assert not [n for n in names(R, there) if n.endswith(".part")]
    # moves: up, within the server, and down; the original goes last
    m = tmp_path / "m"; m.mkdir(); (m / "a").write_text("move me"); assert copy(L, [m / "a"], R, box, move=True) == (1, []) and not (m / "a").exists()
    plan = core.make_plan(R, [R.join(box, "a")], R, there); assert core.rename_plan(plan, [R.join(box, "a")], R) == 1 and "a" in names(R, there) and "a" not in names(R, box)
    assert copy(R, [R.join(there, "a")], L, m, move=True) == (1, []) and (m / "a").read_text() == "move me" and "a" not in names(R, there)


def test_what_windows_would_refuse(s, box, tmp_path):
    for bad in ("a:b", "what?", "a|b", "x\\y"):
        with pytest.raises(ValueError): s.browse.join(box, bad)
    f = tmp_path / "no.txt"; f.write_text("x"); n, bad = copy(L, [f], s.transfer, "/C:/Windows/System32"); print("in System32:", bad); assert n == 0 and bad


def test_zip(s, box, tmp_path):
    R = s.transfer; t = tmp_path / "t"; t.mkdir(); (t / "a.txt").write_text("a" * 5000); (t / "b c.txt").write_text("b"); copy(L, [t], R, box); out = R.join(box, "t.zip")
    assert ar.compress(R, [R.join(box, "t")], out, "pw") == []
    with pytest.raises(ar.NeedPassword): ar.extract(R, out)
    where, bad = ar.extract(R, out, "pw"); assert bad == [] and names(R, R.join(where, "t")) == ["a.txt", "b c.txt"]
    with pytest.raises(ValueError, match="ZIP"): ar.compress(R, [R.join(box, "t")], R.join(box, "t.tar.gz"))


def test_edit_and_save(s, box, tmp_path):
    (tmp_path / "web.config").write_bytes(b"one\r\n"); copy(L, [tmp_path / "web.config"], s.transfer, box); there = s.browse.join(box, "web.config"); fs = s.open_fs(); e = editing.fetch(fs, there, "x")
    open(e.local, "wb").write(b"two\r\n"); editing.push(fs, e); assert fs.sftp.open(there, "rb").read() == b"two\r\n" and not e.unsent()
    time.sleep(1.1); fs.sftp.open(there, "wb").write(b"somebody else\r\n"); open(e.local, "wb").write(b"mine\r\n")
    with pytest.raises(editing.Conflict): editing.push(fs, e)
    editing.push(fs, e, True); assert fs.sftp.open(there, "rb").read() == b"mine\r\n"; e.forget(); fs.close()


def test_terminal(s, box):
    a, b = s.shell(), s.shell(); a.send(b"echo one-%OS%\r"); assert "one-Windows_NT" in screen(a, b"one-Windows_NT"); a.resize_pty(120, 40)
    from types import SimpleNamespace as NS
    from trunkline import app as A
    A.Window.cd_in(NS(statusBar=None), NS(bridge=NS(send=lambda t: b.send(t.encode())), session=s), box); b.send(b"cd\r"); want = box.lstrip("/").replace("/", "\\"); screen(b, want.encode()); b.send(b"cd \\\r"); time.sleep(1); a.close(); b.close(); time.sleep(1)


@pytest.fixture
def ai(s, box):
    h = aihost.Host(None, lambda t: None, lambda: {"sessions": [s], "roots": [(s, box)]}, lambda: None); h.asked = []; h.ask_user = lambda r, stop: h.asked.append(r) or "once"; h.stop_flag = threading.Event(); yield h; h.stop_flag.set()


def test_ai(s, box, ai):
    c = lambda tool, **a: ai.call(tool, {"where": "server", **a}, "T"); assert "(Windows)" in ai.call("status", {}, "T")[0]
    f = s.browse.join(box, "n.txt"); assert not c("write_file", path=f, content="a\nb\n")[1] and c("read_file", path=f) == ("a\nb\n", False) and len(ai.asked) == 1
    assert not c("write_file", path=f, content="a\nB\n", overwrite=True)[1] and "    2 - b\n    2 + B" in ai.asked[-1].detail and "n.txt" in c("list_files", path=box)[0]
    text, bad = c("run_command", command='Write-Output "two words"; cmd /c ver; exit 3'); print(repr(text)); assert not bad and text.startswith("Exit status 3\n\ntwo words\n") and "trunkline-" not in text and "Microsoft Windows" in text and "\x1b" not in text
    text, bad = c("run_command", command="ping -n 60 127.0.0.1", timeout=3); assert text.startswith("Stopped after 3 seconds"); time.sleep(3); left = c("run_command", command="tasklist")[0].lower(); print("ping left running:", "ping.exe" in left); assert "ping.exe" not in left
    text, bad = c("run_command", command="(Get-ChildItem).Name; $PWD.Path", folder=box); assert text.startswith("Exit status 0") and "n.txt" in text and box.rsplit("/", 1)[1] in text
    for cmd, code in (("cmd /c exit 7", 7), ("Get-Item C:\\nope", 1), ("this is not a command", 1), ("'last'", 0), ("if (", 1), ("Write-Output 'caf\u00e9 \u2713'", 0)): text, _ = c("run_command", command=cmd); assert text.startswith(f"Exit status {code}\n"), (cmd, text)
    text, _ = c("run_command", command="Write-Output 'caf\u00e9 \u2713'"); assert "caf\u00e9 \u2713" in text, text
    text, _ = c("run_command", command="1..3000 | % { \"line $_ \" + ('x' * 150) }"); n = text.count("line "); print("lines back:", n); assert n == 3000 or "middle left out" in text; assert "line 3000 " in text and "trunkline-" not in text
    n = len(ai.asked); assert "too long" in c("run_command", command="#" + "x" * 9000)[0] and len(ai.asked) == n


@pytest.mark.parametrize("who", ["tluser", "tladmin"])
def test_key_login(who, tmp_path, monkeypatch):
    monkeypatch.setattr(sites, "key_path", lambda: tmp_path / "keys" / f"{who}_key"); s = login(who); site = sites.Site(HOST, 22, who); yes = lambda *a: True
    try:
        try: path = sites.set_up_key(s, site, "", yes)
        except sites.AdminKeyNeeded: assert who == "tladmin"; path = sites.set_up_key(s, site, "", yes, admin=True)
        else: assert who == "tluser"
        k = core.Session(HOST, 22, who, key_file=path, ask_host_key=yes); assert k.by_key and k.windows; k.close()
    finally: s.close()


def test_powershell_as_the_shell():
    key = r"HKLM\SOFTWARE\OpenSSH"; subprocess.run(["reg", "add", key, "/v", "DefaultShell", "/t", "REG_SZ", "/d", r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe", "/f"], check=True)
    s = login()
    try:
        assert s.windows and s.host_name(); a = s.shell(); a.send(b"echo ('p'+'s-' + $PSVersionTable.PSVersion.Major)\r"); screen(a, b"ps-5", 60)
        from types import SimpleNamespace as NS
        from trunkline import app as A
        A.Window.cd_in(NS(statusBar=None), NS(bridge=NS(send=lambda t: a.send(t.encode())), session=s), "/C:/Windows/System32"); a.send(b"echo ('at:' + (pwd).Path)\r"); screen(a, rb"at:C:\Windows\System32")
        h = aihost.Host(lambda r, stop: "once", lambda t: None, lambda: {"sessions": [s], "roots": []}, lambda: None); h.stop_flag = threading.Event()
        text, bad = h.call("run_command", {"where": "server", "command": "Write-Output \"two words\"; Get-ChildItem C:\\Windows\\win.ini | Select-Object -Expand Name; exit 4"}, "T"); print(repr(text)); assert text.startswith("Exit status 4") and "two words\n" in text and "win.ini" in text; h.stop_flag.set()
    finally: s.close(); subprocess.run(["reg", "delete", key, "/v", "DefaultShell", "/f"], check=True)


def test_window(s, box, tmp_path, monkeypatch):
    import sys
    from PySide6.QtWidgets import QApplication
    from test_sites import Mem
    from trunkline import app as A, panes, work
    keyring.set_keyring(Mem()); said = []; fake = lambda par, title, text, *a, **k: said.append((title, text)) or A.B.Yes; monkeypatch.setattr(A, "message", fake); monkeypatch.setattr(panes, "message", fake); monkeypatch.setattr(A.Window, "offer_key", lambda *a: None)
    q = QApplication.instance() or QApplication(sys.argv); work.start(); w = A.Window(); w.show()
    def until(f, t=40):
        end = time.time() + t
        while time.time() < end:
            q.processEvents()
            if f(): return
            time.sleep(.01)
        raise AssertionError(f"timed out: {said}")
    w.connect_to(sites.Site(HOST, 22, "tluser"), os.environ["TLUSER_PASSWORD"]); until(lambda: w.session and w.right.is_remote() and w.right.ready()); assert w.right.view.isColumnHidden(3) and w.right.path.startswith("/C:/Users/tluser")
    d = tmp_path / "up"; d.mkdir(); (d / "f.txt").write_text("x"); w.left.go(str(d)); w.right.go(box); until(lambda: w.right.path == box and [e.name for e in w.left.model.rows] == ["f.txt"]); w.left.view.selectAll(); w.copy_from(w.left, move=True); until(lambda: w.jobs == 0 and names(s.browse, box) == ["f.txt"] and not (d / "f.txt").exists())
    until(lambda: [e.name for e in w.right.model.rows] == ["f.txt"]); w.right.view.selectAll(); w.right.delete(); until(lambda: names(s.browse, box) == []); w.right.go("/"); until(lambda: "C:" in [e.name for e in w.right.model.rows]); w.right.open([e for e in w.right.model.rows if e.name == "C:"][0]); until(lambda: w.right.path in ("/C:", "/C:/") and w.right.ready())
    print("titles:", w.windowTitle()); w.close(); assert {t for t, _ in said} <= {"New server", "Delete"}, said
