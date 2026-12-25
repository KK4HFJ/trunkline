"""Saved sites, stored passwords, and SSH key setup. No GUI code here."""
import json
import os
import socket
from dataclasses import asdict, dataclass
from pathlib import Path

import keyring
import paramiko
from cryptography.hazmat.primitives import serialization as ser
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from . import core

SERVICE = "Trunkline"


@dataclass
class Site:
    host: str
    port: int = 22
    user: str = ""
    key_file: str = ""
    offer_key: bool = True
    name: str = ""                               # only for show, never used to connect

    @property
    def shown(self):
        return f"{self.name}  ({self.id})" if self.name else self.id

    @property
    def id(self):
        return f"{self.user}@{self.host}:{self.port}"


def _file():
    return core.APP_DIR / "sites.json"


def load_sites():
    try:
        return [Site(**d) for d in json.loads(_file().read_text("utf-8"))]
    except FileNotFoundError:
        return []


def save_sites(sites):
    core.APP_DIR.mkdir(mode=0o700, exist_ok=True)
    tmp = _file().with_suffix(".tmp")
    tmp.write_text(json.dumps([asdict(s) for s in sites], indent=2), "utf-8")
    os.replace(tmp, _file())


def put_site(site):
    save_sites([s for s in load_sites() if s.id != site.id] + [site])


def drop_site(site):
    save_sites([s for s in load_sites() if s.id != site.id])
    for kind in ("password", "passphrase"):
        forget_secret(site, kind)


# Secrets go to Windows Credential Manager, macOS Keychain, or the Linux
# keyring. With none of those, nothing is saved. There is no file fallback.

def store_ok():
    try:
        b = keyring.get_keyring()
        mod = type(b).__module__
        return b.priority > 0 and not mod.startswith("keyrings.alt")
    except Exception:
        return False


def get_secret(site, kind="password"):
    try:
        return keyring.get_password(SERVICE, f"{kind}:{site.id}") if store_ok() else None
    except Exception:
        return None


def set_secret(site, value, kind="password"):
    if not store_ok():
        return False
    try:
        keyring.set_password(SERVICE, f"{kind}:{site.id}", value)
        return True
    except Exception:
        return False


def forget_secret(site, kind="password"):
    try:
        if store_ok():
            keyring.delete_password(SERVICE, f"{kind}:{site.id}")
    except Exception:
        pass


# ---------------------------------------------------------------- keys

def key_path():
    return Path.home() / ".ssh" / "trunkline_ed25519"


def make_key(path, passphrase=""):
    """Make a key pair. An existing key is never overwritten."""
    path = Path(path)
    path.parent.mkdir(mode=0o700, exist_ok=True)
    key = Ed25519PrivateKey.generate()
    enc = (ser.BestAvailableEncryption(passphrase.encode())
           if passphrase else ser.NoEncryption())
    private = key.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.OpenSSH, enc)
    public = key.public_key().public_bytes(ser.Encoding.OpenSSH, ser.PublicFormat.OpenSSH)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(private)
    comment = f"trunkline@{socket.gethostname()}".replace(" ", "-")
    Path(f"{path}.pub").write_text(f"{public.decode()} {comment}\n", "utf-8")


class AdminKeyNeeded(Exception):
    """A Windows administrator account, which reads its keys from one shared file."""


ADMIN_KEYS = "C:\\ProgramData\\ssh\\administrators_authorized_keys"
# Only Administrators and SYSTEM may have access, or sshd ignores the file.
# The SIDs work on a Windows in any language.
ADMIN_ACL = f'icacls.exe "{ADMIN_KEYS}" /inheritance:r /grant "*S-1-5-32-544:F" /grant "*S-1-5-18:F"'


def install_key(session, pub_line, admin=False):
    """Add one public key to the server's authorized_keys. True if added."""
    if session.browse is None:
        raise OSError("This server has no SFTP, so the key can't be installed from here.")
    fs = core.RemoteFS(session.client.open_sftp(), session)
    try:
        if admin:
            folder, path = "/C:/ProgramData/ssh", "/C:/ProgramData/ssh/administrators_authorized_keys"
        else:
            folder = fs.home().rstrip("/") + "/.ssh"
            path = folder + "/authorized_keys"
        added = _append(fs.sftp, folder, path, pub_line)
    finally:
        fs.sftp.close()
    if admin:
        _, out, err = session.client.exec_command(ADMIN_ACL, timeout=30)
        if out.channel.recv_exit_status():
            raise OSError("The key was added, but its file permissions couldn't be set: "
                          + (err.read() or out.read()).decode("utf-8", "replace").strip())
    return added


def _append(sftp, folder, path, pub_line):
    try:
        sftp.stat(folder)
    except FileNotFoundError:
        sftp.mkdir(folder, 0o700)
        sftp.chmod(folder, 0o700)
    try:
        with sftp.open(path, "rb") as f:
            old, new_file = f.read(), False
    except FileNotFoundError:
        old, new_file = b"", True
    blob = pub_line.split()[1].encode()
    if any(blob in ln.split() and not ln.lstrip().startswith(b"#")
           for ln in old.splitlines()):
        return False
    lead = b"\n" if old and not old.endswith(b"\n") else b""
    with sftp.open(path, "ab") as f:
        if new_file:
            f.chmod(0o600)
        f.write(lead + pub_line.strip().encode() + b"\n")
    return True


def set_up_key(session, site, passphrase="", ask_host_key=lambda *a: False,
               admin=False):
    """Make (or reuse) this computer's key, install it, and prove it by
    logging in with the key alone. Returns the key file's path."""
    path = key_path()
    if not path.exists():
        make_key(path, passphrase)
    install_key(session, Path(f"{path}.pub").read_text("utf-8"), admin)
    try:
        core.Session(site.host, site.port, site.user, key_file=str(path),
                     passphrase=passphrase, ask_host_key=ask_host_key).close()
    except paramiko.AuthenticationException:
        if session.windows and not admin:
            raise AdminKeyNeeded() from None
        raise
    return str(path)
