"""Runs AI requests under the approval rules. No GUI code: the window supplies
`ask`, `show`, `state`, and `changed`."""
import codecs
import fnmatch
import hmac
import json
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass

from . import aiconfig, changes, core

WAIT = 120                  # seconds an approval stays open
READ_MAX = 100_000
SECRET_DIRS = {".ssh", ".gnupg", ".aws", ".azure", ".kube", ".docker", ".trunkline", ".twinshell", ".password-store",
               "keyrings", "keychains", "ssh", ".mozilla", "credentials", "gcloud", ".claude", ".codex", ".n8n"}
SECRET_FILES = ("*.pem", "*.key", "*.p12", "*.pfx", "*.ppk", "*.kdbx", "*.ovpn", "*.jks", "id_*", ".env", ".env.*",
                "*.env", ".netrc", "_netrc", ".pgpass", ".my.cnf", ".git-credentials", ".npmrc", ".pypirc", "shadow*",
                "gshadow*", "sudoers*", "ssh_host_*", "authorized_keys*", "wg*.conf", "*credential*", "*secret*",
                "*password*", "*token*", "wp-config.php", ".claude.json", "claude_desktop_config.json", ".*_history",
                "login data*", "cookies*", "key4.db", "ntuser.*", "*.kdb", "id.json")
# A backup of a secret is a secret: .env.old, id_rsa.bak-2026, server.key~
COPY = re.compile(r"(\.(bak|backup|old|orig|save|saved|copy|tmp|swp|[0-9]+)([-_.][-\w.]*)?|~| - copy( \(\d+\))?)$")
ANSI = re.compile(r"\x1b(\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(\x07|\x1b\\)?|[PX^_].*?(\x1b\\|$)|[ -/]*[0-~])", re.S)
HIDDEN = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f\u00ad\u200b-\u200f\u2028-\u202e\u2060-\u2069\ufeff\U000e0000-\U000e007f]")


class Denied(Exception):
    pass


@dataclass
class Request:
    client: str
    title: str
    detail: str
    grant: tuple | None      # what "allow for this session" would cover
    scope: str = ""          # the same, in words
    diff: bool = False       # the detail lists changed lines


def secret(path):
    parts = [p.lower() for p in re.split(r"[/\\]+", path) if p]
    names = parts[-1:]
    while names and (shorter := COPY.sub("", names[-1])) not in ("", names[-1]):
        names.append(shorter)
    return any(p in SECRET_DIRS for p in parts) or any(
        fnmatch.fnmatchcase(n, g) for n in names for g in SECRET_FILES)


def plain(text):
    """Command output without the codes that could move the cursor or rewrite what is on screen."""
    text = ANSI.sub("", text).replace("\r\n", "\n").replace("\r", "\n")
    return HIDDEN.sub("", text)


def visible(text):
    """Text for an approval, with anything invisible spelled out."""
    return HIDDEN.sub(lambda m: f"\\u{{{ord(m[0]):x}}}", text)


class Host:
    def __init__(self, ask, show, state, changed):
        self.ask_user, self.show, self.state, self.changed = ask, show, state, changed
        self.grants = set()
        self.stop_flag = threading.Event()
        self.stop_flag.set()
        self.slots = threading.BoundedSemaphore(4)
        self.log_lock = threading.Lock()
        self.http = self.thread = None

    # -- on and off
    def on(self):
        return not self.stop_flag.is_set()

    def start(self, address="127.0.0.1"):
        """`address` is where a tunnel will answer on the server, so that name is accepted too."""
        import uvicorn
        cfg = aiconfig.save()
        if self.thread:
            self.thread.join(5)                      # let the last one release the port
        sock = socket.socket()
        if os.name != "nt":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", cfg["port"]))
            sock.listen(16)                          # callers can queue from here on
        except OSError:
            sock.close()
            raise
        inner = socket.socket()                      # tunnel traffic gets a port of its own
        inner.bind(("127.0.0.1", 0))
        inner.listen(16)
        self.tunnel_port = inner.getsockname()[1]
        self.grants.clear()
        self.stop_flag = threading.Event()
        self.http = uvicorn.Server(uvicorn.Config(self._web(cfg["token"], address), log_config=None, access_log=False,
                                                  timeout_graceful_shutdown=1))
        self.thread = threading.Thread(target=self.http.run, args=([sock, inner],), daemon=True)
        self.thread.start()
        aiconfig.save(on=True)

    def stop(self):
        """End everything now: pending approvals, running commands, and copies."""
        if self.on():
            self.stop_flag.set()
            self.grants.clear()
            if self.http:
                self.http.should_exit = True
            aiconfig.save(on=False)

    def _web(self, token, address):
        from anyio.to_thread import run_sync
        from mcp.server.transport_security import TransportSecuritySettings
        from starlette.responses import JSONResponse
        from starlette.routing import Route

        from .aitools import build_server

        async def call(request):
            body = await request.json()
            text, failed = await run_sync(self.call, str(body["tool"]), dict(body["args"]), str(body["client"]),
                                          abandon_on_cancel=True)
            return JSONResponse({"text": text, "failed": failed})

        inner = build_server(self.call).streamable_http_app(
            json_response=True, stateless_http=True,
            transport_security=TransportSecuritySettings(allowed_hosts=[
                "127.0.0.1:*", "localhost:*", "host.docker.internal:*", f"{address}:*"]),
            custom_starlette_routes=[Route("/call", call, methods=["POST"])])
        want = f"Bearer {token}".encode()

        async def app(scope, receive, send):
            if scope["type"] == "http" and not hmac.compare_digest(
                    dict(scope["headers"]).get(b"authorization", b""), want):
                return await JSONResponse({"error": "A valid token is needed"}, 401)(scope, receive, send)
            if scope["type"] == "http":
                remote = scope["server"][1] == self.tunnel_port
                if remote and scope["path"] != "/mcp":
                    return await JSONResponse({"error": "Not found"}, 404)(scope, receive, send)
                scope = {**scope, "trunkline.remote": remote}
            await inner(scope, receive, send)
        return app

    # -- one request
    def call(self, tool, args, client, remote=False):
        client = plain(client).replace("\n", " ")[:40] or "An AI app"
        if client.startswith("local-agent-mode"):    # what Claude desktop calls itself
            client = "Claude desktop"
        stop = self.stop_flag
        if stop.is_set():
            return "AI access is off in Trunkline.", True
        if remote:
            if client == "An AI app":                # n8n often gives no name
                client = f"An app on {self._name('server')}"
            client += " (through the tunnel)"
        if not self.slots.acquire(blocking=False):
            return "Trunkline is already handling four requests. Wait for one to finish.", True
        began, note = time.time(), {"remote": remote}
        try:
            job = getattr(self, "do_" + tool, None)
            if job is None:
                raise ValueError(f"No tool called {tool}")
            text, failed = job(args, client, stop, note), note.get("failed", False)
        except Denied as e:
            text, failed = str(e), True
            note["result"] = "denied"
        except core.Cancelled:
            text, failed = "The user stopped AI access.", True
            note["result"] = "stopped"
        except KeyError as e:
            text, failed = f"Missing argument: {e}", True
        except Exception as e:
            text, failed = f"{type(e).__name__}: {e}", True
        finally:
            self.slots.release()
        if failed:
            self.show(f"  -> {plain(text)[:300]}\n")
        self._log(began, client, tool, args, failed, note)
        return text, failed

    def _log(self, began, client, tool, args, failed, note):
        kept = {k: (f"<{len(v)} characters>" if k == "content" else v) for k, v in args.items()}
        line = json.dumps({"time": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(began)), "client": client,
                           "tool": tool, "args": kept, "result": "failed" if failed else "ok", **note})
        with self.log_lock:
            core.APP_DIR.mkdir(mode=0o700, exist_ok=True)
            fd = os.open(core.APP_DIR / "ai-log.jsonl", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as f:
                f.write(line + "\n")

    def approve(self, req, stop, note):
        if req.grant and req.grant in self.grants:
            note["approval"] = "session"
            return
        self.show(f"{req.title} (waiting for you)\n")
        answer = self.ask_user(req, stop)            # "once", "session", "deny", or None
        if stop.is_set():
            raise core.Cancelled()
        note["approval"] = answer or "no answer"
        if answer == "session" and req.grant:
            self.grants.add(req.grant)
        elif answer not in ("once", "session"):
            raise Denied("The user denied this." if answer == "deny"
                         else "The user didn't answer in time, so nothing was done.")

    def _fs(self, where):
        if where == "local":
            return core.LocalFS()
        if where != "server":
            raise ValueError("where must be 'local' or 'server'")
        session = self.state()["session"]
        if session is None or session.browse is None:
            raise ValueError("Trunkline isn't connected to a server with file transfer.")
        return session.open_fs()                     # a channel of its own

    def _name(self, where):
        s = self.state()["session"]
        return "this computer" if where == "local" else s.label if s else "the server"

    def _inside(self, fs, where, real):
        """Is this under a folder that a pane shows, and not a likely secret?"""
        if secret(real):
            return False
        sep = "/" if fs.remote else os.sep
        fold = (lambda p: p.lower()) if fs.windows else (lambda p: p)
        for w, root in self.state()["roots"]:
            if w == where and root:
                root = fold(fs.real(root)).rstrip(sep)
                if fold(real) == (root or sep) or fold(real).startswith(root + sep):
                    return True
        return False

    def _may_read(self, fs, where, path, client, stop, note):
        real = fs.real(path)
        # Whoever is at the far end of a tunnel gets no free look at this computer.
        if (note["remote"] and where == "local") or not self._inside(fs, where, real):
            why = "\n\nThis looks like a key, password, or private data." if secret(real) else ""
            self.approve(Request(client, f"{client} wants to read {'' if self._inside(fs, where, real) else
                                 'outside your open folders '}on {self._name(where)}",
                                 visible(real) + why, None), stop, note)
        return real

    # -- the tools
    def do_status(self, a, client, stop, note):
        st = self.state()
        s = st["session"]
        lines = [f"Server: {s.label + (' (Windows)' if s.windows else '') if s else 'not connected'}",
                 f"This computer: {'Windows' if os.name == 'nt' else os.uname().sysname}"]
        lines += [f"Open folder ({w}): {p}" for w, p in st["roots"]]
        free = "Reading under the server's open folder" if note["remote"] else "Reading under the open folders"
        asks = "reading anything on this computer, " if note["remote"] else ""
        return "\n".join(lines + [f"{free} is allowed. Reading elsewhere, {asks}reading keys or password files, "
                                  "writing, copying, and commands need the user's approval."])

    def do_list_files(self, a, client, stop, note):
        fs = self._fs(a["where"])
        try:
            real = self._may_read(fs, a["where"], a["path"], client, stop, note)
            self.show(f"{client} listed {plain(real)}\n")
            es = sorted(fs.listdir(real), key=lambda e: (not e.is_dir, e.name.lower()))
        finally:
            fs.close()
        rows = [f"{'dir ' if e.is_dir else 'file'}  {'' if e.is_dir else e.size:>12}  "
                f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(e.mtime))}  {visible(e.name)}" for e in es[:500]]
        return "\n".join([f"{real}: {len(es)} items" + (", first 500 shown" if len(es) > 500 else "")] + rows)

    def do_read_file(self, a, client, stop, note):
        fs, start = self._fs(a["where"]), int(a.get("offset") or 0)
        try:
            real = self._may_read(fs, a["where"], a["path"], client, stop, note)
            st = fs.stat(real)
            if not core.stat.S_ISREG(st.st_mode):
                raise ValueError("That isn't a regular file.")
            with fs.sftp.open(real, "rb") if fs.remote else open(real, "rb") as f:
                f.seek(start)
                data = f.read(READ_MAX)
        finally:
            fs.close()
        self.show(f"{client} read {plain(real)}\n")
        if b"\0" in data:
            return f"{real} is a binary file, {st.st_size} bytes."
        end = start + len(data)
        more = f"\n\n[Bytes {start} to {end} of {st.st_size}. Use offset={end} for more.]" if end < st.st_size else ""
        return data.decode("utf-8", "replace") + more

    @staticmethod
    def _text(fs, path):
        """(text, "") of a file that is about to be replaced, or (None, why it can't be shown)."""
        whole = "so this is the whole new file:"
        try:
            st = fs.stat(path)
            if not core.stat.S_ISREG(st.st_mode):
                raise ValueError("That isn't a regular file.")
            if st.st_size > changes.LIMIT:
                return None, f"The file there now is too long to compare, {whole}"
            with fs.sftp.open(path, "rb") if fs.remote else open(path, "rb") as f:
                data = f.read()
            if b"\0" in data:
                raise UnicodeError
            return data.decode("utf-8"), ""
        except UnicodeError:
            return None, f"The file there now isn't plain text, {whole}"
        except OSError as e:
            return None, f"The file there now can't be read ({e}), {whole}"

    def do_write_file(self, a, client, stop, note):
        where, text = a["where"], a["content"]
        fs = self._fs(where)
        try:
            folder = fs.real(fs.parent(a["path"]))
            path = fs.join(folder, fs.basename(a["path"]))
            try:
                fs.lstat(path)
                old, path = True, fs.real(path)      # name the file a link leads to
            except FileNotFoundError:
                old = False
            if old and not a.get("overwrite"):
                raise ValueError(f"{path} exists. Pass overwrite=true to replace it.")
            before, why = self._text(fs, path) if old else (None, "")
            if before is None:
                said, body = why, visible(text)
            elif len(before) + len(text) > changes.LIMIT:
                said, body = "Too long to compare, so this is the whole new file:", visible(text)
            else:
                said, body = changes.compare(before, text, visible)
            self.approve(Request(
                client, f"{client} wants to {'change' if old else 'create'} a file on {self._name(where)}",
                "\n".join(x for x in (visible(path), said, "-" * 40, body) if x),
                None if secret(path) else ("write", where, old),
                f"{'changing ANY file' if old else 'creating files'} on {self._name(where)}",
                diff=before is not None), stop, note)
            if old and self._text(fs, path)[0] != before:
                raise ValueError(f"{path} changed while the user was deciding, so nothing was written. Read it again.")
            with tempfile.TemporaryDirectory() as d:
                tmp = os.path.join(d, "new")
                with open(tmp, "w", encoding="utf-8", newline="") as f:
                    f.write(text)
                if os.name != "nt":
                    os.chmod(tmp, 0o644)
                core.copy_file(core.LocalFS(), tmp, fs, path, self._tick(stop))
        finally:
            fs.close()
        self.show(f"{client} wrote {plain(path)}\n")
        self.changed()
        return f"Wrote {path}"

    def do_copy(self, a, client, stop, note):
        src_w, dst_w, over = a["from"], a["to"], bool(a.get("overwrite"))
        src = self._fs(src_w)
        dst = src if src_w == dst_w else self._fs(dst_w)
        try:
            folder = dst.real(a["folder"])
            plan = core.make_plan(src, [src.real(p) for p in a["paths"]], dst, folder, stop)
            files = [i for i in plan.items if not i.is_dir]
            hit = [i for i in files if i.exists]
            risky = [i for i in plan.items if secret(src.real(i.src)) or secret(i.dst)]
            if not plan.items:
                raise ValueError("Nothing to copy. " + "; ".join(plan.problems[:5]))
            text = (f"From {self._name(src_w)}:\n" + "\n".join("  " + visible(p) for p in a["paths"])
                    + f"\nTo {self._name(dst_w)}:\n  {visible(folder)}\n\n{len(files)} files, {plan.total:,} bytes.")
            if hit:
                text += f"\n{len(hit)} already exist and will be " + ("REPLACED:" if over else "skipped:")
                text += "".join(f"\n  {visible(i.dst)}" for i in hit[:20])
            if risky:
                text += "\n\nThese look like keys, passwords, or private data:"
                text += "".join(f"\n  {visible(i.src)}" for i in risky[:20])
            self.approve(Request(client, f"{client} wants to copy files to {self._name(dst_w)}", text,
                                 None if risky else ("copy", src_w, dst_w, over),
                                 f"copying from {self._name(src_w)} to {self._name(dst_w)}"
                                 + (", replacing files" if over else "")), stop, note)
            copied, problems = core.run_plan(plan, src, dst, over, cancel=stop)
        finally:
            src.close()
            dst.close()
        self.show(f"{client} copied {copied} files to {plain(folder)}\n")
        self.changed()
        return f"Copied {copied} files." + ("\nNot copied:\n" + "\n".join(problems[:50]) if problems else "")

    @staticmethod
    def _tick(stop):
        def tick(*_):
            if stop.is_set():
                raise core.Cancelled()
        return tick

    def do_run_command(self, a, client, stop, note):
        where, command, folder = a["where"], a["command"], a.get("folder") or ""
        limit = min(max(int(a.get("timeout") or 60), 1), 600)
        session = self.state()["session"]
        if where == "server" and session is None:
            raise ValueError("Trunkline isn't connected to a server.")
        if where not in ("local", "server"):
            raise ValueError("where must be 'local' or 'server'")
        if where == "server" and session.windows and folder:
            raise ValueError("folder isn't supported on a Windows server. Put the full path in the command.")
        self.approve(Request(client, f"{client} wants to run a command on {self._name(where)}",
                             visible(command) + (f"\n\nIn folder: {visible(folder)}" if folder else ""),
                             ("run", where), f"running ANY command on {self._name(where)}"), stop, note)
        self.show(f"{client} on {self._name(where)}$ {visible(command)}\n")
        kept, size = [], 0

        def got(text):
            nonlocal size
            text = plain(text)
            if size < 2_000_000:                     # a runaway command can't fill memory
                self.show(text)
                kept.append(text)
            size += len(text)
        run = self._run_local if where == "local" else lambda *x: self._run_server(session, *x)
        code = run(command, folder, time.monotonic() + limit, stop, got)
        out = "".join(kept)
        if len(out) > 80_000 or size >= 2_000_000:
            out = f"{out[:20_000]}\n\n[... middle left out, {size:,} characters in all ...]\n\n{out[-60_000:]}"
        end = f"Stopped after {limit} seconds" if code is None else f"Exit status {code}"
        note.update(exit=code, failed=code is None)
        self.show(f"[{end}]\n")
        self.changed()
        return f"{end}\n\n{out}"

    def _run_server(self, session, command, folder, until, stop, got):
        if not session.windows:
            path = folder
            if folder.startswith("~"):
                fs = session.open_fs()
                try:
                    path = fs.real(folder)
                finally:
                    fs.close()
            script = "exec </dev/null\n" + (f"cd {shlex.quote(path)} || exit 1\n" if path else "") + command
            q = shlex.quote(script)
            command = "sh -c " + shlex.quote(
                f"if command -v bash >/dev/null 2>&1; then exec bash -c {q}; else exec sh -c {q}; fi")
        ch = session.client.get_transport().open_session(timeout=15)
        dec = codecs.getincrementaldecoder("utf-8")("replace")
        try:
            ch.get_pty("dumb", 200, 50)              # closing a pty also ends the command
            ch.exec_command(command)
            ch.settimeout(0.2)
            while True:
                if stop.is_set():
                    raise core.Cancelled()
                if time.monotonic() > until:
                    return None
                try:
                    data = ch.recv(32768)
                except TimeoutError:
                    continue
                if not data:
                    return ch.recv_exit_status()
                got(dec.decode(data))
        finally:
            ch.close()

    def _run_local(self, command, folder, until, stop, got):
        nt = os.name == "nt"
        argv = (["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command] if nt
                else [shutil.which("bash") or "/bin/sh", "-c", command])
        p = subprocess.Popen(argv, cwd=os.path.expanduser(folder or "~"), stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=not nt,
                             creationflags=0x08000000 if nt else 0)
        dec = codecs.getincrementaldecoder("utf-8")("replace")

        def pump():
            while data := p.stdout.read1(32768):
                got(dec.decode(data))
        reader = threading.Thread(target=pump, daemon=True)
        reader.start()

        def kill():
            if nt:
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True,
                               creationflags=0x08000000)
            else:
                try:
                    os.killpg(p.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        while p.poll() is None:
            if stop.is_set():
                kill()
                raise core.Cancelled()
            if time.monotonic() > until:
                kill()
                reader.join(2)
                return None
            time.sleep(0.05)
        reader.join(2)
        return p.returncode
