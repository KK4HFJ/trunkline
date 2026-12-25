"""A stand-in for Windows' OpenSSH server: it checks our side of the rules only."""
import paramiko, pytest
from types import SimpleNamespace as NS
from trunkline import app as A, core, sites


def test_paths():
    fs = core.RemoteFS(None, None); fs.windows, fs.has_modes = True, False
    assert fs.join("/", "C:") == "/C:" and fs.parent("/C:") == "/" and fs.parent("/C:/Users") == "/C:"
    assert fs.join("/C:/Users", "steve") == "/C:/Users/steve"
    for bad in ("D:", "a\\b", "x:y"):
        with pytest.raises(ValueError): fs.join("/C:/Users", bad)
    fs.chmod("/C:/x", 0o600); fs.chown("/C:/x", 0, 0)      # no-ops, sftp is None


@pytest.mark.parametrize("path,sent", [("/C:/Users/Steve Spence", 'pushd "C:\\Users\\Steve Spence"\r'),
    ("/D:", 'pushd "D:\\"\r'), ("/C:/a$(calc)", None), ("/C:/a%PATH%", None), ("/", None)])
def test_cd(path, sent):
    out = []; stub = NS(send=out.append, focus=NS(emit=lambda: None))
    w = NS(statusBar=lambda: NS(showMessage=lambda *a: None))
    A.Window.cd_in(w, NS(bridge=stub, session=NS(windows=True)), path); assert out == ([sent] if sent else [])


def test_admin_key_needs_a_yes(tmp_path, monkeypatch):
    monkeypatch.setattr(sites, "key_path", lambda: tmp_path / "k"); calls = []
    monkeypatch.setattr(sites, "install_key", lambda s, p, admin=False: calls.append(admin))
    def no(*a, **k): raise paramiko.AuthenticationException()
    monkeypatch.setattr(core, "Session", no); site = sites.Site("pc", 22, "steve")
    with pytest.raises(sites.AdminKeyNeeded): sites.set_up_key(NS(windows=True), site)
    with pytest.raises(paramiko.AuthenticationException): sites.set_up_key(NS(windows=True), site, admin=True)
    with pytest.raises(paramiko.AuthenticationException): sites.set_up_key(NS(windows=False), site)
    assert calls == [False, True, False]


def test_secret_names():
    from trunkline.aihost import secret
    for p in (".claude.json", ".claude.json.backup", ".claude.json.bak-20261208", ".env", ".env.old", "id_rsa.bak", "server.key~", "server.pem.1", ".npmrc", "NTUSER.DAT", "ntuser.dat.LOG1",
              "wp-config.php.save", "server.key - Copy", "claude_desktop_config.json.bak"):
        assert secret("C:\\Users\\steve\\" + p) and secret("/home/x/" + p), p
    for p in ("notes.txt", "notes.txt.bak", "klog-sd.service", "smart-20261126.txt", "autostart.sh", "tl-test.txt", "report.1", ".gitconfig", "~", ".bak"):
        assert not secret("/home/x/" + p), p
    for p in ("github-recovery-codes.txt", "npm_recovery_codes.txt", "PyPI-Recovery-Codes-me-2026.txt", "stripe_backup_code.txt", "Backup Codes (1).txt", "seed-phrase.txt"): assert secret("/home/x/" + p), p
    for p in ("recovery-plan.md", "backup.zip", "tp_recovery.bin", "code.py"): assert not secret("/home/x/" + p), p
    assert secret("/home/x/.claude/history.jsonl") and secret("/home/x/.ssh/config")


def test_shortcut(tmp_path, monkeypatch):
    from trunkline import shortcut
    t = shortcut.desktop_entry('/home/a b/$x"y/100%/trunkline', "/i.png"); assert 'Exec="/home/a b/\\$x\\"y/100%%/trunkline"' in t
    assert "'C:\\it''s\\trunkline.exe'" in shortcut.windows_script("C:\\it's\\trunkline.exe", "i.ico")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path)); monkeypatch.setattr(shortcut, "_program", lambda: tmp_path)
    assert "app menu" in shortcut.make() and "Name=Trunkline" in (tmp_path / "applications/trunkline.desktop").read_text()
    for n, head in (("icon.png", b"\x89PNG"), ("icon.ico", b"\0\0\1\0")): assert (shortcut.ASSETS / n).read_bytes()[:4] == head


def test_exit_status_line():
    from trunkline.aihost import Ending, windows_command
    import base64
    for size in (1, 7, 5000):                    # however it is cut up on the way
        out = []; e = Ending("trunkline-ab12", out.append); text = "one\r\ntwo" + "y" * 900 + "\r\n\r\ntrunkline-ab12:-1073741510:\r\n"
        for i in range(0, len(text), size): e(text[i:i + size])
        assert e.finish(0) == -1073741510 and "".join(out).replace("\r", "") == "one\ntwo" + "y" * 900 + "\n"
    for cut in range(1, 25): out = []; e = Ending("trunkline-ab12", out.append); s = "trunkline-ab12#4711#\r\nhello\r\n\r\ntrunkline-ab12:3:\r\n"; e(s[:cut]); e(s[cut:]); assert e.finish(0) == 3 and e.pid == 4711 and out == ["hello\n"]
    out = []; e = Ending("trunkline-ab12", out.append); e("cut off"); assert e.finish(None) is None and out == ["cut off"]
    out = []; e = Ending("trunkline-ab12", out.append); e("\r\ntrunkline-ab12:0:\r\n"); assert e.finish(5) == 0 and out == []
    line = windows_command("echo 'a \"b\"'", "/C:/it's here", "cmd", "M"); body = base64.b64decode(line.split()[line.split().index("-EncodedCommand") + 1]).decode("utf-16-le"); assert "-LiteralPath 'C:\\it''s here'" in body and "echo 'a \"b\"'" in body
