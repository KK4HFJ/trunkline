"""Edit a server file in the user's own editor: fetch a copy, open it, and send
each save back. No GUI code in this file."""
import hashlib
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field

from . import core

MAX = 20_000_000
# Opened with the system's own viewer. Everything else that isn't text is refused:
# a file from a server must never be started as a program.
VIEW = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".pdf"}
LINUX = (("mousepad", "Mousepad"), ("gnome-text-editor", "Text Editor"), ("gedit", "gedit"), ("kate", "Kate"),
         ("xed", "Xed"), ("pluma", "Pluma"), ("geany", "Geany"), ("code", "VS Code"), ("codium", "VSCodium"))


class Refused(Exception):
    pass


class Conflict(Exception):
    """The server's copy isn't the one the user started from."""


def editors():
    """[(name, command)] for the editors found here, the plainest first."""
    if sys.platform == "darwin":
        return [("the default text editor", ["open", "-t"])]
    if os.name != "nt":
        return [(name, [p]) for exe, name in LINUX if (p := shutil.which(exe))]
    env, found = os.environ, []
    for root, tail, name in (("SystemRoot", r"System32\notepad.exe", "Notepad"),
                             ("ProgramFiles", r"Notepad++\notepad++.exe", "Notepad++"),
                             ("ProgramFiles(x86)", r"Notepad++\notepad++.exe", "Notepad++"),
                             ("LOCALAPPDATA", r"Programs\Microsoft VS Code\Code.exe", "VS Code"),
                             ("ProgramFiles", r"Microsoft VS Code\Code.exe", "VS Code"),
                             ("ProgramFiles", r"Sublime Text\sublime_text.exe", "Sublime Text")):
        path = os.path.join(env.get(root, ""), tail)
        if env.get(root) and os.path.exists(path) and name not in {n for n, _ in found}:
            found.append((name, [path]))
    return found


def notepad_opens(path):
    """Would Windows open this in Notepad, or not know what to use? Then the chosen
    editor is better. A file with a program of its own, such as .ino or .html, is not ours."""
    ext = os.path.splitext(path)[1]
    if os.name != "nt":
        return False
    import ctypes
    from ctypes import wintypes
    ask = ctypes.WinDLL("shlwapi").AssocQueryStringW
    ask.argtypes = [ctypes.c_int, ctypes.c_int, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPWSTR,
                    ctypes.POINTER(wintypes.DWORD)]
    said = []
    for what in (2, 4):                          # its program, and that program's name
        text, size = ctypes.create_unicode_buffer(1024), wintypes.DWORD(1024)
        if ext and ask(0, what, ext, None, text, ctypes.byref(size)) == 0:
            said.append(text.value.replace("/", "\\").rsplit("\\", 1)[-1].lower())
    if any(s in ("notepad.exe", "notepad") for s in said):
        return True
    if said and "openwith.exe" not in said:
        return False
    try:                                         # no program: text goes to the editor
        with open(path, "rb") as f:
            return b"\0" not in f.read(100_000)
    except OSError:
        return False


def command_for(program):
    """The command for a program the user picked."""
    return ["open", "-a", program] if program.endswith(".app") else [program]


def launch(command, path):
    detach = {"creationflags": 0x00000208} if os.name == "nt" else {"start_new_session": True}
    N = subprocess.DEVNULL
    return subprocess.Popen([*command, path], stdin=N, stdout=N, stderr=N, close_fds=True, **detach)


def local_name(name):
    """A tame name for the local copy. The server picks names, and Windows reads
    some of them, such as CON or a:b, as something else."""
    name = re.sub(r"[^\w.() +@=,-]", "_", name).strip(" .") if os.name == "nt" else name
    if os.name == "nt" and re.fullmatch(r"(con|prn|aux|nul|com\d|lpt\d)(\..*)?", name, re.I):
        name = "_" + name
    return name[-120:] or "file"


def digest(data):
    return hashlib.sha256(data).digest()


@dataclass
class Edit:
    site: str                # which login it belongs to
    path: str                # on the server
    local: str
    seen: tuple = ()         # size and time of the server's copy when last in step
    mode: int = 0o644
    sent: bytes = b""        # digest of what the server has
    tried: bytes = b""       # digest that failed or was declined, so it isn't tried forever
    look: tuple = ()         # what the last check of the local file saw
    how: str = "text"        # or "view"
    busy: bool = field(default=False, compare=False)
    editor: str = ""         # the program it was opened in
    program: object = field(default=None, compare=False)     # that program, while it runs
    since: float = 0.0
    closed: bool = False     # its editor has ended. Still watched, but no longer listed

    @property
    def name(self):
        return self.path.rsplit("/", 1)[-1]

    def read(self):
        with open(self.local, "rb") as f:
            return f.read()

    def unsent(self):
        try:
            return digest(self.read()) != self.sent
        except OSError:
            return False

    def poll(self):
        """True once a save is there to send, and has stopped changing."""
        try:
            st = os.stat(self.local)
        except OSError:                          # some editors swap the file on saving
            return False
        now = st.st_mtime_ns, st.st_size
        if self.look == (*now, True):
            return False
        still, self.look = self.look == now, now
        if self.busy or not still:
            return False
        self.look = (*now, True)                 # read it once, not every second
        d = digest(self.read())
        return d not in (self.sent, self.tried)

    def forget(self):
        shutil.rmtree(os.path.dirname(self.local), ignore_errors=True)


def _mark(st):
    return st.st_size, st.st_mtime


def fetch(fs, path, site, edit=None):
    """Bring the file here. `edit` is one already open."""
    path = fs.real(path)
    st = fs.stat(path)
    if not stat.S_ISREG(st.st_mode):
        raise Refused("That isn't a regular file.")
    if st.st_size > MAX:
        raise Refused("That file is too big to edit this way. Copy it to this computer first.")
    if edit is None:
        root = core.APP_DIR / "edit"
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        folder = tempfile.mkdtemp(prefix=secrets.token_hex(4), dir=root)       # private to this user
        edit = Edit(site, path, os.path.join(folder, local_name(fs.basename(path))))
    elif edit.unsent() or _mark(st) == edit.seen:
        return edit                              # the copy here is as new, or newer
    try:
        core.copy_file(fs, path, core.LocalFS(), edit.local, lambda *a: None)
        os.chmod(edit.local, 0o600)              # a read-only copy couldn't be saved
        data = edit.read()
        edit.how = _how(path, data)
    except BaseException:
        if not edit.sent:
            edit.forget()
        raise
    edit.seen, edit.mode, edit.sent, edit.tried = _mark(st), stat.S_IMODE(st.st_mode), digest(data), b""
    now = os.stat(edit.local)
    edit.look = (now.st_mtime_ns, now.st_size, True)
    return edit


def _how(path, data):
    if os.path.splitext(path)[1].lower() in VIEW:
        return "view"
    if b"\0" in data[:100_000] and not data.startswith((b"\xff\xfe", b"\xfe\xff")):      # UTF-16 is text
        raise Refused("That isn't a text file. Copy it to this computer to open it.")
    return "text"


def push(fs, edit, force=False):
    """Send the local copy back, unless the server's copy changed meanwhile."""
    data = edit.read()                           # one moment's content, whatever is saved next
    try:
        st, gone = fs.stat(edit.path), False
    except FileNotFoundError:
        st, gone = None, True
    if not force and (gone or _mark(st) != edit.seen):
        raise Conflict(digest(data), gone)
    with tempfile.TemporaryDirectory(dir=core.APP_DIR) as d:
        tmp = os.path.join(d, "save")
        with open(tmp, "wb") as f:
            f.write(data)
        core.copy_file(core.LocalFS(), tmp, fs, edit.path, lambda *a: None)
    if gone:
        fs.chmod(edit.path, edit.mode)
    edit.seen, edit.sent, edit.tried = _mark(fs.stat(edit.path)), digest(data), b""
