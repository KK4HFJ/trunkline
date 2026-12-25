"""trunkline-mcp: the helper that Claude desktop and Claude Code start.

It lists the tools even when Trunkline is closed, and passes each call to the
running window. It holds no login of its own."""
import json
import urllib.error
import urllib.request

import anyio

from . import aiconfig
from .aitools import build_server

OFF = ("Trunkline isn't taking AI requests. Ask the user to open Trunkline, connect if needed, "
       "and click 'AI access'.")


def forward(tool, args, client, remote=False):
    cfg = aiconfig.load()
    if not cfg.get("on"):                        # never offer the token to a stranger on the port
        return OFF, True
    req = urllib.request.Request(
        f"http://127.0.0.1:{cfg['port']}/call",
        json.dumps({"tool": tool, "args": args, "client": client}).encode(),
        {"Content-Type": "application/json", "Authorization": f"Bearer {cfg['token']}"})
    direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with direct.open(req, timeout=900) as r:
            out = json.load(r)
        return out["text"], out["failed"]
    except urllib.error.HTTPError as e:
        return f"Trunkline refused the request ({e.code}).", True
    except OSError:
        return OFF, True


async def _serve():
    from mcp.server.stdio import stdio_server
    server = build_server(forward)
    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())


def main():
    anyio.run(_serve)


if __name__ == "__main__":
    main()
