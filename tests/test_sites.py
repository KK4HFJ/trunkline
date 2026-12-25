import os, stat, subprocess
import keyring, paramiko, pytest
from keyring.backend import KeyringBackend
from trunkline import core, sites
from test_core import server, sess   # noqa: F401


class Mem(KeyringBackend):
    priority = 5
    def __init__(self): super().__init__(); self.d = {}
    def get_password(self, s, u): return self.d.get((s, u))
    def set_password(self, s, u, p): self.d[s, u] = p
    def delete_password(self, s, u): del self.d[s, u]


def test_sites_hold_no_secret(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "APP_DIR", tmp_path); old = keyring.get_keyring(); keyring.set_keyring(Mem())
    try:
        s = sites.Site("pi", 22, "steve"); sites.put_site(s); sites.put_site(s)
        assert sites.set_secret(s, "hunter2") and sites.get_secret(s) == "hunter2"
        assert len(sites.load_sites()) == 1
        assert "hunter2" not in "".join(p.read_text() for p in tmp_path.rglob("*") if p.is_file())
        sites.drop_site(s); assert sites.get_secret(s) is None and sites.load_sites() == []
    finally: keyring.set_keyring(old)


def test_name_and_tagline_agree():
    import tomllib, trunkline
    p = tomllib.load(open("pyproject.toml", "rb"))["project"]
    assert (p["version"], p["description"]) == (trunkline.__version__, trunkline.TAGLINE) and trunkline.TAGLINE in open("README.md").read()


def test_no_store_means_no_save(monkeypatch):
    from keyring.backends.fail import Keyring as Fail
    old = keyring.get_keyring(); keyring.set_keyring(Fail())
    try: assert not sites.store_ok() and not sites.set_secret(sites.Site("h"), "x")
    finally: keyring.set_keyring(old)


def test_install_key(sess, server, tmp_path, monkeypatch):
    home = tmp_path / "home"; home.mkdir(); monkeypatch.setattr(core.RemoteFS, "home", lambda self: str(home))
    k = tmp_path / "k/id"; sites.make_key(k, "pass phrase"); pub = open(f"{k}.pub").read()
    assert stat.S_IMODE(k.stat().st_mode) == 0o600
    r = subprocess.run(["ssh-keygen", "-y", "-P", "pass phrase", "-f", k], capture_output=True, text=True)
    assert r.stdout.split()[1] == pub.split()[1]
    with pytest.raises(FileExistsError): sites.make_key(k)
    assert sites.install_key(sess, pub) and not sites.install_key(sess, pub)
    ak = home / ".ssh/authorized_keys"
    assert stat.S_IMODE(ak.stat().st_mode) == 0o600 and stat.S_IMODE((home / ".ssh").stat().st_mode) == 0o700
    ak.write_text("ssh-rsa AAAA someone"); sites.install_key(sess, pub)
    assert ak.read_text() == "ssh-rsa AAAA someone\n" + pub


def test_set_up_key_proves_login(sess, server, tmp_path, monkeypatch):
    monkeypatch.setattr(sites, "key_path", lambda: tmp_path / "k/new")
    site = sites.Site("127.0.0.1", server[0], "root")
    # The server ignores ~/.ssh here, so the proof has to fail.
    monkeypatch.setattr(core.RemoteFS, "home", lambda self: str(tmp_path))
    with pytest.raises(paramiko.AuthenticationException): sites.set_up_key(sess, site)
    with open(server[2] / "auth", "a") as f: f.write(open(tmp_path / "k/new.pub").read())
    assert sites.set_up_key(sess, site) == str(tmp_path / "k/new")
