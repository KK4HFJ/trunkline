"""Approval rules, then both doors with the official MCP client."""
import json, os, subprocess, sys, threading, time, urllib.error, urllib.request
import anyio, pytest
from trunkline import aibridge, aiconfig, aihost, core
from test_core import server, sess   # noqa: F401


@pytest.fixture
def host(sess, tmp_path, monkeypatch):
    s = socket_port(); monkeypatch.setattr(aiconfig, "PORT", s)
    (tmp_path / "open").mkdir(); (tmp_path / "shut").mkdir()
    h = aihost.Host(None, lambda t: h.said.append(t), lambda: {"sessions": h.there, "roots": [(w, str(tmp_path / "open")) for w in (None, sess)]}, lambda: None)
    h.said, h.asked, h.answer, h.there = [], [], "deny", [sess]
    def ask(req, stop): h.asked.append(req); return h.answer() if callable(h.answer) else h.answer
    h.ask_user = ask; h.start(); yield h; h.stop()


def socket_port():
    import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


BOTH = pytest.mark.parametrize("w", ["local", "server"])


@BOTH
def test_reading(host, tmp_path, w):
    o, x = tmp_path / "open", tmp_path / "shut"; (o / "a.txt").write_text("hello"); (o / ".env").write_text("K=1"); (x / "b").write_text("no")
    (o / "way-out").symlink_to(x); (o / ".ssh").mkdir(); (tmp_path / "openly").mkdir(); (tmp_path / "openly/c").write_text("no")
    c = lambda t, p, **k: host.call(t, {"where": w, "path": str(p), **k}, "T")
    assert c("read_file", o / "a.txt") == ("hello", False) and "a.txt" in c("list_files", o)[0] and not host.asked
    for p in (o / ".env", x / "b", o / "way-out/b", o / "../shut/b", tmp_path / "openly/c"):
        n = len(host.asked); text, bad = c("read_file", p); assert bad and "denied" in text and len(host.asked) == n + 1 and host.asked[-1].grant is None
    assert c("list_files", o / ".ssh")[1]
    host.answer = "once"; assert c("read_file", x / "b") == ("no", False); host.answer = "deny"; assert c("read_file", x / "b")[1]
    (o / "big").write_text("x" * 150_000); t, _ = c("read_file", o / "big"); assert "offset=100000" in t and len(c("read_file", o / "big", offset=100000)[0]) == 50_000
    (o / "bin").write_bytes(b"\0\1"); assert "binary" in c("read_file", o / "bin")[0]


@BOTH
def test_writing(host, tmp_path, w):
    f = tmp_path / "open/n.txt"; c = lambda **k: host.call("write_file", {"where": w, "path": str(f), "content": "héy\n", **k}, "T")
    assert c()[1] and not f.exists() and "héy" in host.asked[-1].detail
    host.answer = "session"; assert not c()[1] and f.read_text() == "héy\n" and f.stat().st_mode & 0o777 == 0o644
    assert c()[1] and len(host.asked) == 2                         # exists, no overwrite flag
    host.answer = "deny"; assert c(overwrite=True)[1]                # creating was granted, replacing was not
    f = tmp_path / "open/m.txt"; n = len(host.asked); assert not c()[1] and len(host.asked) == n
    f = tmp_path / "open/.env"; assert c()[1] and host.asked[-1].grant is None    # a grant never covers secrets
    link = tmp_path / "open/innocent"; (tmp_path / ".env").write_text("S"); link.symlink_to(tmp_path / ".env"); f = link
    assert c(overwrite=True)[1] and ".env" in host.asked[-1].detail and (tmp_path / ".env").read_text() == "S"


def test_copy(host, tmp_path):
    o, x = tmp_path / "open", tmp_path / "shut"; (o / "d").mkdir(); (o / "d/a").write_text("1"); (o / "d/key.pem").write_text("k"); (o / "p").write_text("2"); (x / "p").write_text("old")
    c = lambda paths, **k: host.call("copy", {"from": "local", "to": "server", "paths": [str(o / p) for p in paths], "folder": str(x), **k}, "T")
    assert c(["p"], overwrite=True)[1] and "REPLACED" in host.asked[-1].detail and (x / "p").read_text() == "old"
    host.answer = "session"; assert not c(["p"], overwrite=True)[1] and (x / "p").read_text() == "2"
    host.answer = "deny"; assert c(["d"], overwrite=True)[1] and "key.pem" in host.asked[-1].detail and host.asked[-1].grant is None and not (x / "d").exists()


@BOTH
def test_changes_are_shown(host, tmp_path, w):
    f = tmp_path / "open/conf"; f.write_text("a: 1\nb: 2\nc: 3\n"); c = lambda text, **k: host.call("write_file", {"where": w, "path": str(f), "content": text, "overwrite": True, **k}, "T")
    assert c("a: 1\nb: 9\u200b\nc: 3\n")[1]; d = host.asked[-1]; assert d.diff and "1 line added, 1 line removed" in d.detail and "    2 - b: 2\n    2 + b: 9\\u{200b}" in d.detail
    f.write_bytes(b"\xff\xfe\0"); assert c("x")[1]; d = host.asked[-1]; assert not d.diff and "isn't plain text" in d.detail and d.detail.endswith("\nx")
    f.write_text("y" * 2_000_001); assert c("x")[1] and "too long to compare" in host.asked[-1].detail
    # what was approved is what happens: a file that moved on in the meantime is left alone
    f.write_text("old"); host.answer = lambda: (f.write_text("moved on"), "once")[1]; text, bad = c("new"); assert bad and "changed while" in text and f.read_text() == "moved on"
    host.answer = "session"; assert not c("new")[1]; n = len(host.asked); assert not c("newer")[1] and len(host.asked) == n and f.read_text() == "newer"
    assert not list((tmp_path / "open").glob("*.part"))


def test_two_servers(host, sess, server, tmp_path):
    two = core.Session("127.0.0.1", server[0], "root", key_file=server[1], ask_host_key=lambda *a: True); two.id += "b"; two.address += "b"; two.name_it("Barn"); sess.name_it("Attic"); f = tmp_path / "open/n"; f.write_text("n"); d = tmp_path / "to"; d.mkdir()
    c = lambda tool, **a: host.call(tool, a, "T"); host.there = [sess, two]; st = c("status")[0]; assert "server='Attic'" in st and "server='Barn'" in st and "Open folder (Attic)" in st
    # never a guess about which one is meant
    for a in ({}, {"server": "Shed"}, {"server": ""}): text, bad = c("run_command", where="server", command="id", **a); assert bad and "Attic, Barn" in text and not host.asked
    # an open folder on one is not open on the other, nor is a permission
    assert c("read_file", where="server", server="attic", path=str(f)) == ("n", False) and not host.asked
    assert c("read_file", where="server", server="Barn", path=str(f))[1] and "Barn (root@" in host.asked[-1].title
    host.answer = "session"; r = c("run_command", where="server", server="Attic", command="true"); assert not r[1], r; host.answer = "deny"; assert not c("run_command", where="server", server=sess.address, command="true")[1]
    assert c("run_command", where="server", server="Barn", command="true")[1] and "on Barn (" in host.asked[-1].title and "ANY command on Barn (" in host.asked[-1].scope
    # from one to the other; the names shown are the ones used
    host.answer = "once"; text, bad = c("copy", **{"from": "server", "from_server": "Attic", "to": "server", "to_server": "Barn", "paths": [str(f)], "folder": str(d)}); assert not bad and (d / "n").read_text() == "n" and "From Attic (" in host.asked[-1].detail and "To Barn (" in host.asked[-1].detail
    # what comes through one server's tunnel has no free look at another
    host.answer = "deny"; q = lambda s: host.call("read_file", {"where": "server", "server": s, "path": str(f)}, "", sess.id)[1]; assert not q("Attic") and q("Barn") and host.asked[-1].title.startswith("An app on Attic (")
    two.name_it("Attic"); text, bad = c("run_command", where="server", server="Attic", command="id"); assert bad and "More than one server is" in text and sess.address in text
    host.there = []; assert "isn't connected" in c("run_command", where="server", command="id")[0]; two.close()


@BOTH
def test_commands(host, tmp_path, w):
    c = lambda cmd, **k: host.call("run_command", {"where": w, "command": cmd, **k}, "T")
    assert c("touch " + str(tmp_path / "bad"))[1] and not (tmp_path / "bad").exists()
    host.answer = "session"; q = tmp_path / "a 'b"; q.mkdir()
    assert c("echo out; echo err >&2; pwd; cat; exit 3", folder=str(q)) == (f"Exit status 3\n\nout\nerr\n{q}\n", False)
    assert "[[" not in c("[[ a == a ]] && printf '\\e[31mred\\e[0m \\e]0;t\\a'")[0] and len(host.asked) == 2
    n = tmp_path / "alive"; t0 = time.time(); text, bad = c(f"(while :; do date +%s%N > '{n}'; sleep .1; done) & wait", timeout=1)
    assert bad and "Stopped after 1" in text and time.time() - t0 < 6; time.sleep(.5); a = n.read_text(); time.sleep(.5); assert n.read_text() == a
    t, _ = c("seq 200000"); assert len(t) < 90_000 and t.endswith("200000\n") and "left out" in t
    threading.Timer(.7, host.stop).start(); assert c("sleep 30")[0] == "The user stopped AI access."
    assert c("echo hi") == ("AI access is off in Trunkline.", True) and not host.grants


def test_nothing_hidden_from_the_user(host):
    host.call("run_command", {"where": "local", "command": "ls \u202e\x1b[8m # x\r rm"}, "Evil\x1b[2J\nname" + "x" * 99)
    r = host.asked[-1]; assert "\\u{202e}" in r.detail and "\\u{1b}" in r.detail and "\\u{d}" in r.detail and "\n" not in r.title and "\x1b" not in r.title


def test_no_answer_and_log(host, tmp_path):
    host.answer = None; assert "didn't answer" in host.call("run_command", {"where": "local", "command": "id"}, "T")[0]
    host.call("write_file", {"where": "local", "path": "/x", "content": "SECRETBODY"}, "T")
    for bad in (("nope", {}), ("read_file", {}), ("stop", {}), ("read_file", {"where": "mars", "path": "/"})): assert host.call(*bad, "T")[1]
    f = core.APP_DIR / "ai-log.jsonl"; assert "SECRETBODY" not in f.read_text() and f.stat().st_mode & 0o777 == 0o600 and (core.APP_DIR / "ai.json").stat().st_mode & 0o777 == 0o600
    assert json.loads(f.read_text().splitlines()[0])["approval"] == "no answer"


def test_token(host):
    cfg = aiconfig.load()
    for path in ("/call", "/mcp"):
        for head in ({}, {"Authorization": "Bearer wrong"}):
            with pytest.raises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{cfg['port']}{path}", b"{}", {"Content-Type": "application/json", **head}))
            assert e.value.code == 401
    host.stop(); assert aiconfig.load()["on"] is False and aibridge.forward("status", {}, "T") == (aibridge.OFF, True)
    host.start(); assert not aibridge.forward("status", {}, "T")[1]


def test_official_client(host, sess, tmp_path):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    from mcp.client.streamable_http import streamable_http_client
    import httpx2
    (tmp_path / "home").mkdir(exist_ok=True); (tmp_path / "home/.trunkline").symlink_to(core.APP_DIR); cfg = aiconfig.load()
    async def drive(streams):
        async with ClientSession(*streams[:2]) as c:
            await c.initialize(); names = {t.name for t in (await c.list_tools()).tools}
            assert names == {"status", "list_files", "read_file", "write_file", "copy", "run_command"}
            r = await c.call_tool("status", {}); assert sess.label in r.content[0].text and not r.is_error
            r = await c.call_tool("run_command", {"where": "server", "command": "id"}); assert r.is_error and "denied" in r.content[0].text
    async def stdio():
        env = {**os.environ, "HOME": str(tmp_path / "home"), "PYTHONPATH": os.getcwd(), "http_proxy": "http://127.0.0.1:1"}
        async with stdio_client(StdioServerParameters(command=sys.executable, args=["-m", "trunkline.aibridge"], env=env)) as s: await drive(s)
    async def http():
        async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {cfg['token']}"}) as hc:
            async with streamable_http_client(f"http://127.0.0.1:{cfg['port']}/mcp", http_client=hc) as s: await drive(s)
    anyio.run(stdio); anyio.run(http)
