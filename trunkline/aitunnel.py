"""Lets an n8n on the server reach AI access, through the SSH login. No GUI code."""
import ipaddress
import socket
import threading

import paramiko


class TunnelError(Exception):
    pass


def check_address(text):
    """Only loopback and private addresses. Never one that means 'everywhere'."""
    try:
        ip = ipaddress.IPv4Address(text.strip())
    except ValueError:
        raise TunnelError(f"{text!r} isn't an IPv4 address.") from None
    if ip.is_unspecified or not (ip.is_loopback or ip.is_private):
        raise TunnelError(f"{ip} could be reached from outside. Use 127.0.0.1 or a private Docker address.")
    return str(ip)


class Tunnel:
    """The server listens on address:port and passes each connection to `target`,
    a port on this computer."""

    def __init__(self, session, address, port, target):
        self.address, self.port, self.target = check_address(address), port, target
        self.transport = session.client.get_transport()
        self.slots = threading.BoundedSemaphore(16)
        self.closed = False
        # Paramiko has no handler until the server answers, and drops it before
        # the server stops. A connection in either gap would crash its thread
        # and end the whole SSH login, so ours is set early and left in place.
        self.transport._tcp_handler = self._arrived
        try:
            self.transport.request_port_forward(self.address, port, self._arrived)
        except paramiko.SSHException as e:
            raise TunnelError(f"The server refused the tunnel. Port {port} may be in use there, or its SSH "
                              "settings may not allow tunnels.") from e
        try:
            # 127.0.0.2 answers only if the server is listening on every address.
            if self._answers("127.0.0.2"):
                raise TunnelError("The server would open this port to every network it is on (GatewayPorts yes), "
                                  "so the tunnel was closed. Set GatewayPorts to clientspecified.")
            if not self._answers(self.address):
                raise TunnelError(f"The server isn't listening on {self.address}. Its SSH settings need "
                                  "GatewayPorts clientspecified, and that address must exist there. "
                                  "Reconnect after changing the setting.")
        except BaseException:
            self.close()
            raise

    def _answers(self, address):
        """Ask the server to connect to itself, over the same login."""
        try:
            ch = self.transport.open_channel("direct-tcpip", (address, self.port), ("127.0.0.1", 0), timeout=10)
        except paramiko.ChannelException as e:
            if e.code == 1:                          # not allowed, so nothing was learned
                raise TunnelError("The server doesn't allow the check that this tunnel is safe "
                                  "(AllowTcpForwarding), so it was closed.") from e
            return False
        ch.close()
        return True

    def _arrived(self, ch, origin, server):
        """On Paramiko's own thread, so hand the work over at once."""
        if self.closed or not self.slots.acquire(blocking=False):
            return ch.close()
        threading.Thread(target=self._carry, args=(ch,), daemon=True).start()

    def _carry(self, ch):
        try:
            with socket.create_connection(("127.0.0.1", self.target), 10) as s:
                s.settimeout(None)

                def up():
                    try:
                        while data := ch.recv(32768):
                            s.sendall(data)
                        s.shutdown(socket.SHUT_WR)
                    except OSError:
                        pass
                t = threading.Thread(target=up, daemon=True)
                t.start()
                while data := s.recv(32768):
                    ch.sendall(data)
        except OSError:
            pass
        finally:
            ch.close()
            self.slots.release()

    def close(self):
        self.closed = True
        try:
            if self.transport.is_active():       # what cancel_port_forward sends, handler kept
                self.transport.global_request("cancel-tcpip-forward", (self.address, self.port), wait=True)
        except (paramiko.SSHException, OSError, EOFError):
            pass
