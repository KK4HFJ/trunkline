"""127.0.0.3 stands in for Docker's address on the server."""
import socket, time
import anyio, pytest
from trunkline import aiconfig, aihost, aitunnel, core
from test_core import run_sshd, server   # noqa: F401
from test_ai import socket_port


@pytest.fixture(scope="module")
def picky(tmp_path_factory): yield from run_sshd(tmp_path_factory, "GatewayPorts clientspecified\n")
@pytest.fixture(scope="module")
def wide(tmp_path_factory): yield from run_sshd(tmp_path_factory, "GatewayPorts yes\n")
@pytest.fixture(scope="module")
def closed(tmp_path_factory): yield from run_sshd(tmp_path_factory, "AllowTcpForwarding no\n")


@pytest.fixture
def login(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "APP_DIR", tmp_path / "app"); monkeypatch.setattr(core, "KNOWN_HOSTS", tmp_path / "app/kh"); made = []
    def go(s): made.append(core.Session("127.0.0.1", s[0], "root", key_file=s[1], ask_host_key=lambda *a: True)); return made[-1]
    yield go
    for s in made: s.close()


def up(address, port):
    try: socket.create_connection((address, port), 2).close(); return True
    except OSError: return False


def test_addresses():
    for good in ("127.0.0.1", "172.17.0.1", " 192.168.1.5 "): aitunnel.check_address(good)
    for bad in ("0.0.0.0", "8.8.8.8", "", "*", "localhost", "::", "1.1.1.1"):
        with pytest.raises(aitunnel.TunnelError): aitunnel.check_address(bad)


def test_server_settings(login, server, picky, wide, closed):
    p = socket_port()
    with pytest.raises(aitunnel.TunnelError, match="isn't listening on 127.0.0.3"): aitunnel.Tunnel(login(server), "127.0.0.3", p, 1)
    time.sleep(.2); assert not up("127.0.0.1", p)                   # and nothing is left behind
    with pytest.raises(aitunnel.TunnelError, match="every network"): aitunnel.Tunnel(login(wide), "127.0.0.3", p, 1)
    time.sleep(.2); assert not up("127.0.0.3", p)
    with pytest.raises(aitunnel.TunnelError): aitunnel.Tunnel(login(closed), "127.0.0.1", p, 1)
    t = aitunnel.Tunnel(login(picky), "127.0.0.3", p, 1); assert up("127.0.0.3", p) and not up("127.0.0.1", p)
    with pytest.raises(aitunnel.TunnelError, match="in use"): aitunnel.Tunnel(login(picky), "127.0.0.3", p, 1)
    t.close(); time.sleep(.2); assert not up("127.0.0.3", p)
    t = aitunnel.Tunnel(login(server), "127.0.0.1", p, 1); assert up("127.0.0.1", p); t.close()


def test_client_through_tunnel(login, picky, tmp_path, monkeypatch):
    import httpx2
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    p, sess, asked = socket_port(), login(picky), []; monkeypatch.setattr(aiconfig, "PORT", socket_port())
    (tmp_path / "f.txt").write_text("body")
    h = aihost.Host(lambda r, s: asked.append(r) or "deny", lambda t: None, lambda: {"sessions": [sess], "roots": [(None, str(tmp_path)), (sess, str(tmp_path))]}, lambda: None)
    h.start({sess.id: "127.0.0.3"}); t = aitunnel.Tunnel(sess, "127.0.0.3", p, h.tunnel_ports[sess.id]); cfg = aiconfig.load()
    async def drive():
        async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {cfg['token']}"}) as hc:
            async with streamable_http_client(f"http://127.0.0.3:{p}/mcp", http_client=hc) as s, ClientSession(*s[:2]) as c:
                await c.initialize(); assert len((await c.list_tools()).tools) == 6
                a = {"path": str(tmp_path / "f.txt")}
                assert (await c.call_tool("read_file", {"where": "server", **a})).content[0].text == "body" and not asked
                assert (await c.call_tool("read_file", {"where": "local", **a})).is_error and "through the tunnel" in asked[0].title and "outside" not in asked[0].title
                for r in await gather(c, 12): assert not r.is_error or "four requests" in r.content[0].text
            assert (await hc.post(f"http://127.0.0.3:{p}/call", json={})).status_code == 404
            assert (await hc.post(f"http://127.0.0.3:{p}/mcp", json={}, headers={"Authorization": "x"})).status_code == 401
    async def gather(c, n):
        out = []
        async with anyio.create_task_group() as g:
            async def one(): out.append(await c.call_tool("status", {}))
            for _ in range(n): g.start_soon(one)
        return out
    anyio.run(drive); assert not h.call("read_file", {"where": "local", "path": str(tmp_path / "f.txt")}, "desk")[1]
    assert "An app on " in asked[0].title or "mcp" in asked[0].title.lower()
    far, near = h.call("status", {}, "An AI app", sess.id)[0], h.call("status", {}, "local-agent-mode-x")[0]; assert "reading anything on this computer" in far and "anything" not in near
    h.call("run_command", {"where": "local", "command": "id"}, "", sess.id); assert asked[-1].title.startswith(f"An app on {sess.label} (through the tunnel) wants")
    h.call("run_command", {"where": "local", "command": "id"}, "local-agent-mode-trunkline"); assert asked[-1].title.startswith("Claude desktop wants")
    h.stop(); t.close()


def test_connections_while_opening_and_closing(login, picky):
    """A client that keeps knocking must never take the SSH login down."""
    import threading
    s, p, go = login(picky), socket_port(), threading.Event(); go.set()
    def knock():
        while go.is_set(): up("127.0.0.3", p)
    ts = [threading.Thread(target=knock, daemon=True) for _ in range(4)]; [t.start() for t in ts]
    try:
        for _ in range(60): aitunnel.Tunnel(s, "127.0.0.3", p, 1).close(); assert s.alive()
    finally: go.clear()
    [t.join(5) for t in ts]; assert s.alive() and s.browse.home()
