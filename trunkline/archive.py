"""Compress and extract, on this computer or on the server. No GUI code."""
import os
import re
import secrets
import shlex
import stat
import tarfile
import tempfile
import time

import pyzipper

from .core import Cancelled

CHUNK = 1 << 18
TAR_ENDS = (".tar.gz", ".tgz", ".tar.bz2", ".tar.xz", ".tar")


class NeedPassword(Exception):
    """The archive is encrypted and the password is missing or wrong."""


def kind(name):
    n = name.lower()
    return "zip" if n.endswith(".zip") else "tar" if n.endswith(TAR_ENDS) else None


def stem(name):
    for end in (".zip",) + TAR_ENDS:
        if name.lower().endswith(end) and len(name) > len(end):
            return name[:-len(end)]
    return name + " extracted"


def exists(fs, path):
    try:
        fs.lstat(path)
        return True
    except FileNotFoundError:
        return False


def _check(cancel):
    if cancel and cancel.is_set():
        raise Cancelled()


def _walk(fs, paths, problems, cancel):
    """Yield (path, name inside the archive, stat). Links to folders are left out."""
    def go(path, name):
        _check(cancel)
        try:
            st = fs.stat(path)
            if stat.S_ISDIR(st.st_mode):
                if stat.S_ISLNK(fs.lstat(path).st_mode):
                    problems.append(f"{path}: link to a folder, skipped")
                    return
                kids = sorted(e.name for e in fs.listdir(path))
                yield path, name + "/", st
                for k in kids:
                    yield from go(fs.join(path, k), f"{name}/{k}")
            elif stat.S_ISREG(st.st_mode):
                yield path, name, st
            else:
                problems.append(f"{path}: not a regular file, skipped")
        except (OSError, ValueError) as e:
            problems.append(f"{path}: {e}")
    for p in paths:
        yield from go(p, fs.basename(p))


def compress(fs, paths, out, password="", progress=lambda *a: None, cancel=None):
    """Write `out`, a .zip or .tar.gz, next to nothing it would overwrite.
    Returns a list of problems."""
    if exists(fs, out):
        raise FileExistsError(f"{out} already exists")
    folder, problems = fs.parent(out), []
    tmp = fs.join(folder, f".{secrets.token_hex(6)}.part")
    fs.create(tmp)
    try:
        fs.chmod(tmp, 0o600)
        if kind(out) == "zip":
            _zip(fs, paths, tmp, password, problems, progress, cancel)
        elif password:
            raise ValueError("Only ZIP archives can have a password")
        elif fs.remote and fs.windows:
            raise ValueError("Use ZIP on a Windows server. tar.gz isn't supported there yet.")
        elif fs.remote:
            progress(0, 0, "Compressing on the server")
            here = fs.parent(paths[0])
            names = " ".join(shlex.quote("./" + fs.basename(p)) for p in paths)
            _exec(fs, f"cd {shlex.quote(here)} && exec tar czf {shlex.quote(tmp)} {names}", cancel)
        else:
            _tar(fs, paths, tmp, problems, progress, cancel)
        if not password:
            fs.chmod(tmp, 0o644)
        fs.rename(tmp, out)
    except BaseException:
        try:
            fs.remove(tmp)
        except Exception:
            pass
        raise
    return problems


def _zip(fs, paths, tmp, password, problems, progress, cancel):
    items = list(_walk(fs, paths, problems, cancel))
    total = sum(st.st_size for _, n, st in items if not n.endswith("/"))
    done = 0
    # A server's files stream through here. Only the finished archive, already
    # encrypted if there is a password, is held on this computer's disk.
    raw = tempfile.TemporaryFile() if fs.remote else open(tmp, "wb")
    with raw, pyzipper.AESZipFile(raw, "w", pyzipper.ZIP_DEFLATED, allowZip64=True) as z:
        if password:
            z.setpassword(password.encode())
            z.setencryption(pyzipper.WZ_AES, nbits=256)
        for path, name, st in items:
            _check(cancel)
            when = time.localtime(max(st.st_mtime or 0, 315619200))[:6]
            info = z.zipinfo_cls(name, when)
            info.create_system = 3
            info.external_attr = (st.st_mode & 0xFFFF) << 16
            if name.endswith("/"):
                info.external_attr |= 0x10
                info.compress_type = pyzipper.ZIP_STORED
                z.writestr(info, b"")
                continue
            info.compress_type = pyzipper.ZIP_DEFLATED
            try:
                src = fs.sftp.open(path, "rb") if fs.remote else open(path, "rb")
            except OSError as e:
                problems.append(f"{path}: {e}")
                continue
            with src, z.open(info, "w", force_zip64=st.st_size > 1 << 30) as dst:
                if fs.remote:
                    src.prefetch(st.st_size, 64)
                while data := src.read(CHUNK):
                    _check(cancel)
                    dst.write(data)
                    done += len(data)
                    progress(done, total, name)
        if fs.remote:
            z.close()
            size = raw.tell()
            raw.seek(0)

            def tick(sent, _):
                _check(cancel)
                progress(sent, size, "Uploading the archive")
            fs.sftp.putfo(raw, tmp, size, tick)


def _tar(fs, paths, tmp, problems, progress, cancel):
    items = list(_walk(fs, paths, problems, cancel))
    total = sum(st.st_size for _, n, st in items if not n.endswith("/"))
    done = 0
    with tarfile.open(tmp, "w:gz") as t:
        for path, name, st in items:
            _check(cancel)
            progress(done, total, name)
            try:
                t.add(path, name.rstrip("/"), recursive=False)
            except OSError as e:
                problems.append(f"{path}: {e}")
            done += 0 if name.endswith("/") else st.st_size


def _exec(fs, command, cancel):
    """Run on the server, on its own channel. The pty means that closing the
    channel also stops the command."""
    ch = fs.session.client.get_transport().open_session()
    try:
        ch.get_pty()
        ch.exec_command(command)
        ch.settimeout(0.2)
        said = b""
        while True:
            _check(cancel)
            try:
                data = ch.recv(4096)
            except TimeoutError:
                continue
            if not data:
                break
            said = (said + data)[-2000:]
        code = ch.recv_exit_status()
        if code:
            raise OSError(said.decode("utf-8", "replace").strip() or f"tar failed ({code})")
    finally:
        ch.close()


def _parts(path):
    return [p for p in re.split(r"[/\\]" if os.name == "nt" else "/", path) if p not in ("", ".")]


def _stays_inside(out, m):
    """Python's own filter could be fooled by chains of links (CVE-2025-4517), and many
    installed versions still can be. So write nothing through a link, and make no link
    that leads out. With this, the filter is the second line of defense."""
    for name in [m.name] + ([m.linkname] if m.islnk() else []):
        if ".." in _parts(name):
            raise OSError("its path leads out of a folder, skipped")
        at = out
        for part in _parts(name):
            at = os.path.join(at, part)
            if os.path.islink(at):
                raise OSError("it would be written through a link, skipped")
    if m.issym():
        to, up = _parts(m.linkname), 0
        while up < len(to) and to[up] == "..":
            up += 1
        # Only leading ..s can be counted: a later one may follow another link.
        if (m.linkname.startswith(("/", "\\")) or os.path.splitdrive(m.linkname)[0]
                or up > len(_parts(m.name)) - 1 or ".." in to[up:]):
            raise OSError("it is a link that may lead outside, skipped")


def extract(fs, path, password="", progress=lambda *a: None, cancel=None):
    """Unpack into a new folder beside the archive. Returns (folder, problems)."""
    parent, base = fs.parent(path), stem(fs.basename(path))
    name, n = base, 2
    while exists(fs, fs.join(parent, name)):
        name, n = f"{base} ({n})", n + 1
    out, problems = fs.join(parent, name), []
    if kind(path) == "zip":
        with tempfile.TemporaryFile() if fs.remote else open(path, "rb") as raw:
            if fs.remote:
                def tick(got, size):
                    _check(cancel)
                    progress(got, size, "Fetching the archive")
                fs.sftp.getfo(path, raw, tick, max_concurrent_prefetch_requests=64)
                raw.seek(0)
            try:
                z = pyzipper.AESZipFile(raw)
            except pyzipper.BadZipFile as e:
                raise OSError(f"Not a readable ZIP file: {e}") from e
            with z:
                _password(z, password)
                fs.mkdir(out)
                try:
                    _unzip(fs, z, out, problems, progress, cancel)
                except BaseException:
                    fs.remove_tree(out)
                    raise
        return out, problems
    if fs.remote and fs.windows:
        raise ValueError("Copy this one to your computer to extract it. "
                         "Tar isn't supported on a Windows server yet.")
    if not fs.remote and not hasattr(tarfile, "data_filter"):
        raise OSError("This Python can't extract tar files safely. Use Python 3.10.12, 3.11.4, or newer.")
    fs.mkdir(out)
    try:
        if fs.remote:
            progress(0, 0, "Extracting on the server")
            flag = {"gz": "z", "tgz": "z", "bz2": "j", "xz": "J"}.get(path.lower().rsplit(".", 1)[1], "")
            _exec(fs, f"cd {shlex.quote(out)} && exec tar x{flag}of {shlex.quote(path)}", cancel)
        else:
            with tarfile.open(path) as t:
                for m in t:
                    _check(cancel)
                    progress(0, 0, m.name)
                    try:
                        _stays_inside(out, m)
                        t.extract(m, out, filter="data")   # refuses paths that escape
                    except (tarfile.FilterError, OSError) as e:
                        problems.append(f"{m.name}: {e}")
    except tarfile.TarError as e:
        fs.remove_tree(out)
        raise OSError(f"Not a readable tar file: {e}") from e
    except BaseException:
        fs.remove_tree(out)
        raise
    return out, problems


def _password(z, password):
    """Settle the password before anything is written."""
    locked = [i for i in z.infolist() if i.flag_bits & 1 and not i.is_dir()]
    if not locked:
        return
    if not password:
        raise NeedPassword()
    z.setpassword(password.encode())
    try:
        with z.open(min(locked, key=lambda i: i.file_size)) as f:
            while f.read(CHUNK):
                pass
    except (RuntimeError, pyzipper.BadZipFile) as e:
        raise NeedPassword() from e


def _unzip(fs, z, out, problems, progress, cancel):
    infos = z.infolist()
    total, done, made = sum(i.file_size for i in infos), 0, {out}
    for i in infos:
        _check(cancel)
        try:
            if stat.S_ISLNK(i.external_attr >> 16):
                problems.append(f"{i.filename}: link, skipped")
                continue
            parts = i.filename.rstrip("/").split("/")
            here = out
            for p in parts if i.is_dir() else parts[:-1]:
                here = fs.join(here, p)          # join refuses "..", "/x", and the like
                if here not in made:
                    fs.mkdir(here)
                    made.add(here)
            if i.is_dir():
                continue
            dst = fs.join(here, parts[-1])
            fs.create(dst)                       # and a repeated name fails here
        except (OSError, ValueError) as e:
            problems.append(f"{i.filename}: {e}")
            continue
        try:
            with z.open(i) as src:
                if fs.remote:
                    def tick(sent, _, base=done, name=i.filename):
                        _check(cancel)
                        progress(base + sent, total, name)
                    fs.sftp.putfo(src, dst, i.file_size, tick)
                    done += i.file_size
                else:
                    with open(dst, "wb") as f:
                        while data := src.read(CHUNK):
                            _check(cancel)
                            f.write(data)
                            done += len(data)
                            progress(done, total, i.filename)
        except (pyzipper.BadZipFile, NotImplementedError, RuntimeError) as e:
            fs.remove(dst)
            problems.append(f"{i.filename}: {e}")
            continue
        mode = (i.external_attr >> 16) & 0o777
        if mode:
            fs.chmod(dst, mode)
        try:
            fs.utime(dst, time.mktime(i.date_time + (0, 0, -1)))
        except (OverflowError, ValueError):
            pass
