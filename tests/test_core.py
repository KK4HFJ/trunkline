"""Runs against a throwaway sshd on localhost (Linux, as root)."""
import os, shutil, socket, stat, subprocess, threading, time
import paramiko, pytest
from trunkline import core


def run_sshd(tmp_path_factory, extra=""):
    d = tmp_path_factory.mktemp("sshd"); d.chmod(0o700)
    for n in ("host", "user"):
        subprocess.run(["ssh-keygen", "-qt", "ed25519", "-N", "", "-f", d / n], check=True)
    shutil.copy(d / "user.pub", d / "auth"); os.makedirs("/run/sshd", exist_ok=True)
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    (d / "cfg").write_text(f"Port {port}\nListenAddress 127.0.0.1\nHostKey {d}/host\n"
        f"AuthorizedKeysFile {d}/auth\nPermitRootLogin yes\nStrictModes no\nUsePAM no\n"
        "Subsystem sftp internal-sftp\n" + extra)
    p = subprocess.Popen(["/usr/sbin/sshd", "-D", "-e", "-f", d / "cfg"], stderr=open(d / "log", "w"))
    time.sleep(1); yield port, str(d / "user"), d; p.terminate()


@pytest.fixture(scope="session")
def server(tmp_path_factory): yield from run_sshd(tmp_path_factory)


@pytest.fixture
def sess(server, tmp_path, monkeypatch):
    monkeypatch.setattr(core, "APP_DIR", tmp_path / "app")
    monkeypatch.setattr(core, "KNOWN_HOSTS", tmp_path / "app/known_hosts")
    s = core.Session("127.0.0.1", server[0], "root", key_file=server[1], ask_host_key=lambda *a: True)
    yield s; s.close()


L = core.LocalFS()


def copy(a, paths, b, dst, overwrite=True, **k):
    return core.run_plan(core.make_plan(a, [str(p) for p in paths], b, str(dst)), a, b, overwrite, **k)


def tree(p):
    p.mkdir(); (p / "sub").mkdir(); (p / "empty").mkdir()
    (p / "a.bin").write_bytes(os.urandom(3_000_000)); (p / "zero").touch()
    (p / "sub/run me's.sh").write_text("#!/bin/sh\n"); (p / "sub/run me's.sh").chmod(0o750)


def test_one_login_many_channels(sess, server, tmp_path):
    ch = sess.shell(); ch.send("echo $((6*7))marker\n")
    buf = b""; end = time.time() + 5
    while b"42marker" not in buf and time.time() < end: buf += ch.recv(9999)
    assert b"42marker" in buf
    assert sess.browse.home() and sess.transfer.home()
    time.sleep(.2)
    assert (server[2] / "log").read_text().count("Accepted publickey") >= 1


def test_login_count(server, tmp_path, monkeypatch):
    monkeypatch.setattr(core, "APP_DIR", tmp_path / "a"); monkeypatch.setattr(core, "KNOWN_HOSTS", tmp_path / "a/k")
    log = server[2] / "log"; before = log.read_text().count("Accepted")
    s = core.Session("127.0.0.1", server[0], "root", key_file=server[1], ask_host_key=lambda *a: True)
    s.shell(); s.browse.listdir("/"); s.transfer.listdir("/"); time.sleep(.3); s.close()
    assert log.read_text().count("Accepted") - before == 1


def test_host_key_rules(server, tmp_path, monkeypatch):
    monkeypatch.setattr(core, "APP_DIR", tmp_path / "a"); kh = tmp_path / "a/k"
    monkeypatch.setattr(core, "KNOWN_HOSTS", kh)
    args = ("127.0.0.1", server[0], "root"); asked = []
    with pytest.raises(paramiko.SSHException):
        core.Session(*args, key_file=server[1], ask_host_key=lambda *a: False)
    assert not kh.exists()
    core.Session(*args, key_file=server[1], ask_host_key=lambda *a: asked.append(a) or True).close()
    core.Session(*args, key_file=server[1], ask_host_key=lambda *a: asked.append(a) or True).close()
    assert len(asked) == 1
    want = subprocess.run(["ssh-keygen", "-lf", server[2] / "host.pub"], capture_output=True, text=True).stdout.split()[1]
    assert asked[0][2] == want
    other = (server[2] / "user.pub").read_text().split()[1]
    kh.write_text(f"[127.0.0.1]:{server[0]} ssh-ed25519 {other}\n")
    with pytest.raises(paramiko.BadHostKeyException):
        core.Session(*args, key_file=server[1], ask_host_key=lambda *a: True)


@pytest.mark.parametrize("way", ["up", "down", "remote", "local"])
def test_round_trip(sess, tmp_path, way):
    a, b = {"up": (L, sess.transfer), "down": (sess.transfer, L),
            "remote": (sess.transfer, sess.transfer), "local": (L, L)}[way]
    src = tmp_path / "src"; tree(src); out = tmp_path / "out"; out.mkdir()
    n, bad = copy(a, [src], b, out)
    assert (n, bad) == (3, [])
    assert subprocess.run(["diff", "-r", src, out / "src"]).returncode == 0
    f = out / "src/sub/run me's.sh"
    assert stat.S_IMODE(f.stat().st_mode) == 0o750
    assert int(f.stat().st_mtime) == int((src / "sub/run me's.sh").stat().st_mtime)
    assert not list(out.rglob("*.part"))


def test_overwrite_keeps_owner_mode_link(sess, tmp_path):
    src = tmp_path / "f"; src.write_text("new"); out = tmp_path / "o"; out.mkdir()
    real = tmp_path / "real"; real.write_text("old"); real.chmod(0o640); os.chown(real, 1234, 1235)
    (out / "f").symlink_to(real)
    copy(L, [src], sess.transfer, out, overwrite=False); assert real.read_text() == "old"
    copy(L, [src], sess.transfer, out)
    s = real.stat(); assert real.read_text() == "new" and (out / "f").is_symlink()
    assert (s.st_uid, s.st_gid, stat.S_IMODE(s.st_mode)) == (1234, 1235, 0o640)


def test_cancel_leaves_old_file_and_live_channel(sess, tmp_path):
    out = tmp_path / "o"; out.mkdir()
    for a, b in ((L, sess.transfer), (sess.transfer, L)):
        src = tmp_path / "big"; src.write_bytes(os.urandom(20_000_000)); (out / "big").write_text("old")
        ev = threading.Event()
        with pytest.raises(core.Cancelled):
            copy(a, [src], b, out, cancel=ev, progress=lambda d, t, n: d > 2_000_000 and ev.set())
        assert (out / "big").read_text() == "old" and os.listdir(out) == ["big"]
        assert copy(a, [src], b, out) == (1, [])
        assert (out / "big").read_bytes() == src.read_bytes()


def test_refusals(sess, tmp_path):
    d = tmp_path / "d"; d.mkdir(); (d / "in").mkdir(); (d / "x").write_text("keep"); os.mkfifo(d / "pipe")
    (d / "loop").symlink_to(d)
    for fs in (L, sess.transfer):
        assert copy(fs, [d], fs, d / "in")[0] == 0 and os.listdir(d / "in") == []
        assert copy(fs, [d / "x"], fs, d)[0] == 0 and (d / "x").read_text() == "keep"
        assert copy(fs, [d / "pipe"], fs, d / "in")[0] == 0
    o = tmp_path / "o"; o.mkdir(); n, bad = copy(L, [d], sess.transfer, o)
    assert n == 1 and len(bad) == 2
    for name in ("..", "../x", "a/b", ""):
        for fs in (L, sess.browse):
            with pytest.raises(ValueError): fs.join("/tmp", name)
    with pytest.raises(ValueError): core._safe_name("..\\evil", windows=True)


def test_delete_spares_link_target(sess, tmp_path):
    keep = tmp_path / "keep"; keep.mkdir(); (keep / "f").touch()
    d = tmp_path / "d"; d.mkdir(); (d / "s").mkdir(); (d / "l").symlink_to(keep)
    sess.browse.remove_tree(str(d)); assert not d.exists() and (keep / "f").exists()


def test_rename_never_clobbers(sess, tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"; a.write_text("a"); b.write_text("b")
    for fs in (L, sess.browse):
        with pytest.raises(FileExistsError): fs.rename(str(a), str(b))
    assert b.read_text() == "b"


def test_login_messages(tmp_path_factory, tmp_path, monkeypatch):
    monkeypatch.setattr(core, "APP_DIR", tmp_path / "a"); monkeypatch.setattr(core, "KNOWN_HOSTS", tmp_path / "a/k"); monkeypatch.setenv("HOME", str(tmp_path)); monkeypatch.delenv("SSH_AUTH_SOCK", raising=False)
    subprocess.run(["ssh-keygen", "-qt", "ed25519", "-N", "", "-f", tmp_path / "k1"], check=True)
    def why(srv, pw=None, key=None):
        with pytest.raises(Exception) as e: core.Session("127.0.0.1", srv[0], "root", pw, key, ask_host_key=lambda *a: True)
        return core.explain(e.value, pw, key)
    for extra, keys_only in (("PasswordAuthentication no\nKbdInteractiveAuthentication no\n", True), ("PasswordAuthentication yes\n", False)):
        g = run_sshd(tmp_path_factory, extra); srv = next(g)
        assert ("doesn't accept passwords" if keys_only else "password is wrong") in why(srv, "bad")
        assert "accept that key" in why(srv, None, str(tmp_path / "k1")) and "No SSH keys were found" in why(srv)
        (tmp_path / ".ssh").mkdir(exist_ok=True); shutil.copy(tmp_path / "k1", tmp_path / ".ssh/id_ed25519")
        assert ("passwords either" if keys_only else "so enter one") in why(srv); shutil.rmtree(tmp_path / ".ssh")
        next(g, None)
    assert "Couldn't connect" in core.explain(OSError("no route"), "x", "")


def test_names_are_only_for_show(sess, monkeypatch):
    import io
    from trunkline import sites
    assert sites.Site(**{"host": "h", "port": 22, "user": "u", "key_file": "", "offer_key": True}).shown == "u@h:22"      # saved by an older version
    said = lambda b: monkeypatch.setattr(sess.client, "exec_command", lambda *a, **k: (None, io.BytesIO(b), None))
    for raw, want in ((b"myserver\n", "myserver"), (b"a b", ""), (b"\x1b[2Jx", ""), (b"x (root@bank)", ""), (b"n" * 99, ""), (b"", "")): said(raw); assert sess.host_name() == want
    a = sess.address; sess.name_it("n8n Pi"); assert (sess.title, sess.label) == ("n8n Pi", f"n8n Pi ({a})"); sess.name_it(""); assert sess.title == sess.label == a
