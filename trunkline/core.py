"""SSH session, file systems, and transfers. No GUI code in this file."""
import base64
import hashlib
import os
import posixpath
import re
import secrets
import shutil
import stat
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

import paramiko

APP_DIR = Path.home() / ".trunkline"
KNOWN_HOSTS = APP_DIR / "known_hosts"


class Cancelled(Exception):
    pass


@dataclass
class Entry:
    name: str
    is_dir: bool
    size: int
    mtime: float
    mode: int
    is_link: bool = False


def fingerprint(key):
    digest = hashlib.sha256(key.asbytes()).digest()
    return "SHA256:" + base64.b64encode(digest).decode().rstrip("=")


class _AskPolicy(paramiko.MissingHostKeyPolicy):
    """Ask about an unknown host key, and remember it only on a yes."""

    def __init__(self, ask):
        self.ask = ask

    def missing_host_key(self, client, hostname, key):
        if not self.ask(hostname, key.get_name(), fingerprint(key)):
            raise paramiko.SSHException("Host key was not accepted")
        APP_DIR.mkdir(mode=0o700, exist_ok=True)
        client.get_host_keys().add(hostname, key.get_name(), key)
        client.save_host_keys(str(KNOWN_HOSTS))


class Session:
    """One login. Shell, browsing, and transfers are channels on it."""

    def __init__(self, host, port, user, password=None, key_file=None,
                 passphrase=None, ask_host_key=lambda *a: False):
        self.id = f"{user}@{host}:{port}"        # the same as Site.id
        self.shells = []                         # process ids that belong to a tab
        self.address = f"{user}@{host}" + (f":{port}" if port != 22 else "")
        self.name_it("")
        self.client = paramiko.SSHClient()
        self.client.load_system_host_keys()
        if KNOWN_HOSTS.exists():
            self.client.load_host_keys(str(KNOWN_HOSTS))
        self.client.set_missing_host_key_policy(_AskPolicy(ask_host_key))
        # With a password or a named key, don't burn the server's login
        # attempts on every key in the agent first.
        auto = not password and not key_file
        try:
            # A key that has changed raises BadHostKeyException here.
            self.client.connect(
                host, port=port, username=user, password=password or None,
                key_filename=key_file or None, passphrase=passphrase or None,
                allow_agent=auto, look_for_keys=auto,
                timeout=15, banner_timeout=15, auth_timeout=30)
            self.client.get_transport().set_keepalive(30)
            self.by_key = not password           # nothing left to set up
            self.browse = self.transfer = None
            try:
                self.browse = RemoteFS(self.client.open_sftp(), self)
                self.transfer = RemoteFS(self.client.open_sftp(), self)
            except (paramiko.SSHException, EOFError):
                self.browse = self.transfer = None   # terminal only
            # Windows' own OpenSSH server shows paths as /C:/Users/name.
            self.windows = bool(self.browse and re.match(r"/[A-Za-z]:", self.browse.home()))
            for fs in (self.browse, self.transfer):
                if fs and self.windows:
                    fs.windows, fs.has_modes = True, False
        except paramiko.AuthenticationException as e:
            e.accepts = self._accepts(e, user)
            self.client.close()
            raise
        except BaseException:
            self.client.close()
            raise

    def _accepts(self, error, user):
        """Which kinds of login the server takes, or [] if it won't say."""
        if isinstance(error, paramiko.BadAuthenticationType):
            return list(error.allowed_types)
        try:
            self.client.get_transport().auth_none(user)
        except paramiko.BadAuthenticationType as e:
            return list(e.allowed_types)
        except Exception:
            pass
        return []

    def name_it(self, name):
        """A name is only for show: `title` where space is short, and `label`,
        which always has the address too, where it matters which server it is."""
        self.title = name or self.address
        self.label = f"{name} ({self.address})" if name else self.address

    def host_name(self):
        """What the server calls itself, or "" if it won't say."""
        try:
            _, out, _ = self.client.exec_command("hostname", timeout=5)
            name = out.read(200).decode("utf-8", "replace").strip()
        except (paramiko.SSHException, OSError, EOFError):
            return ""
        return name if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,39}", name) else ""

    def shell_kind(self):
        """Which shell a Windows server hands commands to: "cmd", "powershell", or "sh"."""
        if not getattr(self, "_shell", None):
            _, out, _ = self.client.exec_command("echo %OS%-$PSHOME", timeout=30)
            said = out.read(500).decode("utf-8", "replace")
            self._shell = "powershell" if ":\\" in said else "cmd" if "Windows_NT" in said else "sh"
        return self._shell

    def open_fs(self):
        """One more SFTP channel, for work that must not share the panes' own."""
        fs = RemoteFS(self.client.open_sftp(), self)
        if self.windows:
            fs.windows, fs.has_modes = True, False
        return fs

    def shell(self, cols=80, rows=24):
        return self.client.invoke_shell("xterm-256color", cols, rows)

    def find_shell(self):
        """The process id of the terminal opened last, or None. Only a Linux server can say.
        Call it on the thread that opens the terminals, once for each, in the same order."""
        for wait in (0, .2, .5, 1, 2):
            time.sleep(wait)
            _, out, _ = self.client.exec_command(f"exec sh -c '{SHELLS}'", timeout=15)
            # A login shell's name starts with a dash. An AI's command has a terminal too, but no dash.
            found = re.findall(r"^(\d+) (\d+) -", out.read(100_000).decode("utf-8", "replace"), re.M)
            found = [pid for _, pid in sorted((int(b), int(a)) for a, b in found) if pid not in self.shells]
            if found:
                self.shells.append(found[0])
                return found[0]
        return None

    def shell_folder(self, pid):
        """The folder that shell is in now. Uses the file panes' channel, so call it on their thread."""
        path = self.browse.sftp.readlink(f"/proc/{pid}/cwd") or ""
        return path if path.startswith("/") and not path.endswith(" (deleted)") else ""

    def alive(self):
        t = self.client.get_transport()
        return bool(t and t.is_active())

    def close(self):
        self.client.close()


# Every process with a terminal that this login's sshd started: process id, start time, name.
# On one line and without a single quote, because any shell may have to pass it on.
SHELLS = (r'''p=$PPID; c=; read -r c </proc/$p/comm; case $c in ""|sshd*|dropbear*) ;; '''
          r'''*) read -r s </proc/$p/stat; set -- ${s##*) }; p=$2;; esac; '''
          r'''for f in /proc/[0-9]*; do s=; read -r s <$f/stat || continue; n=${s%% *}; set -- ${s##*) }; '''
          r'''if [ "$2" = "$p" ] && [ "$5" != 0 ]; then shift 19; a=; read -r a <$f/cmdline; echo "$n $1 $a"; fi; '''
          r'''done 2>/dev/null''')

FOLLOW = "# Trunkline: tell the file pane which folder this shell is in"
FOLLOW_BASH = FOLLOW + r"""
__trunkline_cwd() { local p=${PWD//%/%25}; printf '\e]7;file://%s%s\a' "$HOSTNAME" "${p// /%20}"; }
case "$TERM" in linux|dumb) ;; *) PROMPT_COMMAND+=${PROMPT_COMMAND:+$'\n'}__trunkline_cwd ;; esac
"""
FOLLOW_ZSH = FOLLOW + r"""
__trunkline_cwd() { local p=${PWD//\%/%25}; printf '\e]7;file://%s%s\a' "$HOST" "${p// /%20}"; }
case "$TERM" in linux|dumb) ;; *) precmd_functions+=(__trunkline_cwd) ;; esac
"""


def follow_setup(session, home=None):
    """Have the server's shell report its folder at each prompt. Adds a few lines to the end of its
    startup file, once. Returns that file's path."""
    _, out, _ = session.client.exec_command('echo "$SHELL"', timeout=15)
    shell = posixpath.basename(out.read(300).decode("utf-8", "replace").strip())
    if shell not in ("bash", "zsh"):
        raise OSError(f"This works with bash and zsh. The server uses {shell or 'something else'}.")
    text = (FOLLOW_BASH if shell == "bash" else FOLLOW_ZSH).encode()
    fs = session.open_fs()
    try:
        path = posixpath.join(home or fs.home(), f".{shell}rc")
        try:
            with fs.sftp.open(path, "rb") as f:
                old = f.read()
        except FileNotFoundError:
            old = b""
        if FOLLOW.encode() not in old:
            with fs.sftp.open(path, "ab") as f:
                f.write((b"" if not old or old.endswith(b"\n") else b"\n") + (b"\n" if old else b"") + text)
    finally:
        fs.close()
    return path


def explain(error, password, key_file):
    """Why a login failed, and what to try."""
    if isinstance(error, paramiko.AuthenticationException):
        takes = getattr(error, "accepts", [])
        words = "password" in takes or "keyboard-interactive" in takes
        if takes and password and not words:
            return ("This server doesn't accept passwords, so the one you typed was never checked. It wants an SSH "
                    "key. Choose a key file, or clear the password to try the keys you already use with ssh.")
        if key_file:
            return "The server didn't accept that key for this user."
        if password:
            return "The server says the user name or password is wrong."
        return ("The server didn't accept any of the SSH keys on this computer."
                + (" It does accept passwords, so enter one." if words else " It doesn't accept passwords either."
                   if takes else ""))
    if "No authentication methods" in str(error):
        return "Enter a password or choose a key file. No SSH keys were found on this computer."
    return f"Couldn't connect: {error}"


def _safe_name(name, windows=False):
    """A server picks its own file names, so never let one leave the folder."""
    bad = name in ("", ".", "..") or "/" in name or "\0" in name
    if windows:
        bad = bad or any(c in name for c in '\\:*?"<>|')
    if bad:
        raise ValueError(f"Unsafe file name: {name!r}")
    return name


class LocalFS:
    remote = False
    windows = os.name == "nt"
    has_modes = os.name != "nt"

    def key(self):
        return "local"

    def close(self):
        pass

    def home(self):
        return str(Path.home())

    def join(self, folder, name):
        if self.windows and folder == "":        # the drive list
            return name
        return os.path.join(folder, _safe_name(name, self.windows))

    def parent(self, path):
        up = os.path.dirname(path)
        return "" if self.windows and up == path else up

    def basename(self, path):
        return os.path.basename(path.rstrip("/\\" if self.windows else "/"))

    def real(self, path):
        return os.path.realpath(os.path.expanduser(path)) if path else ""

    def stat(self, path):
        return os.stat(path)

    def lstat(self, path):
        return os.lstat(path)

    def listdir(self, path):
        if self.windows and path == "":
            drives = (f"{c}:\\" for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ")
            return [Entry(d, True, 0, 0, 0) for d in drives if os.path.exists(d)]
        out = []
        with os.scandir(path) as it:
            for e in it:
                try:
                    link = e.is_symlink()
                    try:
                        st = e.stat()
                    except OSError:              # dangling link
                        st = e.stat(follow_symlinks=False)
                    out.append(Entry(e.name, stat.S_ISDIR(st.st_mode), st.st_size,
                                     st.st_mtime, st.st_mode, link))
                except OSError:
                    continue
        return out

    def mkdir(self, path):
        os.mkdir(path)

    def rename(self, old, new):
        if os.path.lexists(new) and not (
                os.path.exists(old) and os.path.exists(new)
                and os.path.samefile(old, new)):
            raise FileExistsError(f"{new} already exists")
        os.rename(old, new)

    def replace(self, tmp, dst):
        os.replace(tmp, dst)

    def remove(self, path):
        os.remove(path)

    def rmdir(self, path):
        os.rmdir(path)

    def remove_tree(self, path):
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path)
        else:
            os.remove(path)

    def chmod(self, path, mode):
        if self.has_modes:
            os.chmod(path, mode)

    def chown(self, path, uid, gid):
        if self.has_modes:
            os.chown(path, uid, gid)

    def utime(self, path, mtime):
        os.utime(path, (mtime, mtime))

    def create(self, path):
        open(path, "xb").close()


class RemoteFS:
    """One SFTP channel. Paramiko can lose replies when two threads, or a read
    and a write, share a channel, so each channel does one thing at a time."""
    remote = True
    windows = False
    has_modes = True

    def __init__(self, sftp, session):
        self.sftp = sftp
        self.session = session

    def key(self):
        return self.session

    def close(self):
        self.sftp.close()

    def home(self):
        return self.sftp.normalize(".")

    def join(self, folder, name):
        if self.windows and folder == "/" and re.fullmatch(r"[A-Za-z]:", name):
            return "/" + name                    # the drive list
        return posixpath.join(folder, _safe_name(name, self.windows))

    def parent(self, path):
        return posixpath.dirname(path.rstrip("/")) or "/"

    def basename(self, path):
        return posixpath.basename(path.rstrip("/"))

    def real(self, path):
        if path == "~" or path.startswith("~/"):
            path = posixpath.join(self.home(), path[2:])
        return self.sftp.normalize(path)

    def stat(self, path):
        return self.sftp.stat(path)

    def lstat(self, path):
        return self.sftp.lstat(path)

    def listdir(self, path):
        out = []
        for a in self.sftp.listdir_attr(path):
            link = stat.S_ISLNK(a.st_mode or 0)
            mode, size = a.st_mode or 0, a.st_size or 0
            if link:
                try:
                    st = self.sftp.stat(posixpath.join(path, a.filename))
                    mode, size = st.st_mode or 0, st.st_size or 0
                except OSError:
                    pass
            out.append(Entry(a.filename, stat.S_ISDIR(mode), size,
                             a.st_mtime or 0, mode, link))
        return out

    def mkdir(self, path):
        self.sftp.mkdir(path)

    def rename(self, old, new):
        try:
            self.sftp.lstat(new)
        except FileNotFoundError:
            self.sftp.rename(old, new)
        else:
            raise FileExistsError(f"{new} already exists")

    def replace(self, tmp, dst):
        try:
            self.sftp.posix_rename(tmp, dst)
        except OSError:                          # server without the extension
            try:
                self.sftp.remove(dst)
            except FileNotFoundError:
                pass
            self.sftp.rename(tmp, dst)

    def remove(self, path):
        self.sftp.remove(path)

    def rmdir(self, path):
        self.sftp.rmdir(path)

    def remove_tree(self, path):
        if not stat.S_ISDIR(self.sftp.lstat(path).st_mode):
            self.sftp.remove(path)               # a link goes, its target stays
            return
        for name in self.sftp.listdir(path):
            self.remove_tree(self.join(path, name))
        self.sftp.rmdir(path)

    def chmod(self, path, mode):
        if self.has_modes:
            self.sftp.chmod(path, mode)

    def chown(self, path, uid, gid):
        if self.has_modes:
            self.sftp.chown(path, uid, gid)

    def utime(self, path, mtime):
        self.sftp.utime(path, (mtime, mtime))

    def create(self, path):
        self.sftp.open(path, "xb").close()


# ---------------------------------------------------------------- transfers

@dataclass
class Item:
    src: str
    dst: str
    is_dir: bool
    size: int
    exists: bool


class Plan:
    def __init__(self):
        self.items = []
        self.problems = []

    @property
    def conflicts(self):
        return [i for i in self.items if i.exists and not i.is_dir]

    @property
    def total(self):
        return sum(i.size for i in self.items)


def make_plan(src_fs, paths, dst_fs, dst_dir, cancel=None):
    """Walk the sources and note what exists already. Changes nothing."""
    plan = Plan()

    def walk(src, folder, folder_exists):
        if cancel and cancel.is_set():
            raise Cancelled()
        try:
            dst = dst_fs.join(folder, src_fs.basename(src))
            st = src_fs.stat(src)
            is_dir = stat.S_ISDIR(st.st_mode)
            if not is_dir and not stat.S_ISREG(st.st_mode):
                plan.problems.append(f"{src}: not a regular file, skipped")
                return
            if is_dir and stat.S_ISLNK(src_fs.lstat(src).st_mode):
                plan.problems.append(f"{src}: link to a folder, skipped")
                return
            exists = False
            if folder_exists:
                try:
                    old = dst_fs.stat(dst)
                    exists = True
                    if stat.S_ISDIR(old.st_mode) != is_dir:
                        plan.problems.append(
                            f"{dst}: a file and a folder share this name, skipped")
                        return
                except FileNotFoundError:
                    pass
            if exists and src_fs.key() == dst_fs.key():
                a, b = src_fs.real(src), dst_fs.real(dst)
                if a == b:
                    plan.problems.append(f"{src}: source and target are the same")
                    return
            plan.items.append(Item(src, dst, is_dir, 0 if is_dir else st.st_size, exists))
            if is_dir:
                for e in sorted(src_fs.listdir(src), key=lambda e: e.name):
                    walk(src_fs.join(src, e.name), dst, exists)
        except (OSError, ValueError) as e:
            plan.problems.append(f"{src}: {e}")

    real_dst = dst_fs.real(dst_dir)
    for p in paths:
        if src_fs.key() == dst_fs.key():
            sep = "/" if src_fs.remote else os.sep
            real_src = src_fs.real(p)
            if (real_dst + sep).startswith(real_src.rstrip(sep) + sep):
                plan.problems.append(f"{p}: can't copy a folder into itself")
                continue
        walk(p, dst_dir, True)
    return plan


def _copy_bytes(src_fs, src, dst_fs, tmp, size, tick):
    if src_fs.remote and dst_fs.remote:
        with tempfile.TemporaryFile() as f:
            src_fs.sftp.getfo(src, f, lambda d, _: tick(d // 2, size),
                              max_concurrent_prefetch_requests=64)
            f.seek(0)
            dst_fs.sftp.putfo(f, tmp, size, lambda d, _: tick((size + d) // 2, size))
    elif src_fs.remote:
        with open(tmp, "wb") as f:
            src_fs.sftp.getfo(src, f, tick, max_concurrent_prefetch_requests=64)
    elif dst_fs.remote:
        with open(src, "rb") as f:
            dst_fs.sftp.putfo(f, tmp, size, tick)
    else:
        done = 0
        with open(src, "rb") as f, open(tmp, "wb") as g:
            while chunk := f.read(1 << 20):
                g.write(chunk)
                done += len(chunk)
                tick(done, size)


def copy_file(src_fs, src, dst_fs, dst, tick):
    """Copy to a temporary name, then swap it in, so a dropped link never
    leaves half a file under the real name."""
    st = src_fs.stat(src)
    old = None
    try:
        old = dst_fs.stat(dst)
        dst = dst_fs.real(dst)                   # write through a link
    except FileNotFoundError:
        pass
    tmp = dst_fs.join(dst_fs.parent(dst), f".{secrets.token_hex(6)}.part")
    dst_fs.create(tmp)
    try:
        default_mode = stat.S_IMODE(dst_fs.stat(tmp).st_mode)
        dst_fs.chmod(tmp, 0o600)                 # private until it is complete
        _copy_bytes(src_fs, src, dst_fs, tmp, st.st_size, tick)
        if old is not None:
            try:
                dst_fs.chown(tmp, old.st_uid, old.st_gid)
            except (OSError, TypeError):
                pass
            mode = stat.S_IMODE(old.st_mode)
        elif src_fs.has_modes:
            mode = stat.S_IMODE(st.st_mode) & 0o777
        else:
            mode = default_mode
        dst_fs.chmod(tmp, mode)
        dst_fs.utime(tmp, st.st_mtime)
        dst_fs.replace(tmp, dst)
    except BaseException:
        try:
            dst_fs.remove(tmp)
        except Exception:
            pass
        raise


def _under(fs, path, folder):
    sep = "/" if fs.remote else os.sep
    return path == folder or path.startswith(folder.rstrip(sep) + sep)


def rename_plan(plan, paths, fs, cancel=None):
    """The quick part of a move within one computer: rename what has nothing in its way.
    Takes that out of the plan, and returns how many files it was."""
    moved = 0
    for it in [i for i in plan.items if i.src in paths and not i.exists]:
        if cancel and cancel.is_set():
            raise Cancelled()
        try:
            fs.rename(it.src, it.dst)
        except OSError:                          # another disk, usually, so copy it instead
            continue
        moved += sum(not i.is_dir for i in plan.items if _under(fs, i.src, it.src))
        plan.items = [i for i in plan.items if not _under(fs, i.src, it.src)]
        plan.problems = [p for p in plan.problems if not _under(fs, p.split(": ")[0], it.src)]
    return moved


def _remove_moved(src_fs, it, dst_fs, before):
    """Remove the original, once the copy is known to be there and to be another file."""
    path = it.src
    if it.exists:
        # Two logins can lead to one folder. Then the "original" is the copy, and must
        # stay. So set it aside first, and see whether the copy went with it.
        path = src_fs.join(src_fs.parent(it.src), f".{secrets.token_hex(6)}.part")
        src_fs.rename(it.src, path)
    try:
        try:
            there = dst_fs.stat(it.dst)
        except FileNotFoundError:
            raise OSError("both panes show the same file" if it.exists else "the copy is gone") from None
        now = src_fs.stat(path)
        if (now.st_size, now.st_mtime) != (before.st_size, before.st_mtime) or there.st_size != now.st_size:
            raise OSError("it changed while it was being copied")
        src_fs.remove(path)
    except BaseException:
        if path != it.src:
            src_fs.rename(path, it.src)
        raise


def run_plan(plan, src_fs, dst_fs, overwrite, progress=lambda *a: None, cancel=None, move=False):
    """progress(done_bytes, total_bytes, current_name). Returns (copied, problems)."""
    items = [i for i in plan.items if i.is_dir or overwrite or not i.exists]
    total = sum(i.size for i in items)
    base = copied = 0
    problems = list(plan.problems)
    failed_dirs = set()

    def check():
        if cancel and cancel.is_set():
            raise Cancelled()

    for it in items:
        check()
        if dst_fs.parent(it.dst) in failed_dirs:
            if it.is_dir:
                failed_dirs.add(it.dst)
            continue
        name = src_fs.basename(it.src)
        progress(base, total, name)
        try:
            if it.is_dir:
                if not it.exists:
                    dst_fs.mkdir(it.dst)
            else:
                def tick(done, _size, base=base, name=name):
                    check()
                    progress(base + done, total, name)
                before = src_fs.stat(it.src) if move else None
                copy_file(src_fs, it.src, dst_fs, it.dst, tick)
                copied += 1
                if move:
                    try:
                        _remove_moved(src_fs, it, dst_fs, before)
                    except OSError as e:
                        copied -= 1
                        problems.append(f"{it.src}: copied, but the original is still there: {e}")
        except OSError as e:
            problems.append(f"{it.src}: {e}")
            if it.is_dir:
                failed_dirs.add(it.dst)
        base += it.size
    if move:
        for it in reversed([i for i in items if i.is_dir]):
            try:
                if not src_fs.listdir(it.src):   # what was skipped keeps its folder
                    src_fs.rmdir(it.src)
            except OSError as e:
                problems.append(f"{it.src}: the empty folder is still there: {e}")
    progress(total, total, "")
    return copied, problems
