"""Virtual network nodes: servers (with their chaos link) and clients.

Only loopback addresses (127.x.x.x) are accepted, so the lab can never
reach beyond this computer.
"""

import ipaddress
import re
import select
import socket

from chaos.engine import ChaosEngine
from chaos.proxy import TCPChaosProxy, UDPChaosProxy
from network.tcp_client import TCPClient
from network.tcp_server import TCPServer
from network.udp_client import UDPClient
from network.udp_server import UDPServer

NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
PROTOCOLS = ("tcp", "udp")


# ---------- validation helpers ----------

def validate_name(name):
    if not isinstance(name, str) or not NAME_RE.match(name):
        raise ValueError("name must be 1-32 characters: letters, digits, '-' or '_'")
    return name


def validate_protocol(protocol):
    protocol = str(protocol).lower()
    if protocol not in PROTOCOLS:
        raise ValueError("protocol must be 'tcp' or 'udp'")
    return protocol


def validate_ip(ip):
    try:
        addr = ipaddress.ip_address(str(ip).strip())
    except ValueError:
        raise ValueError(f"invalid IP address: {ip}") from None
    if addr.version != 4 or not addr.is_loopback:
        raise ValueError("only loopback IPv4 addresses (127.x.x.x) are allowed in the lab")
    return str(addr)


def validate_port(port):
    try:
        port = int(port)
    except (TypeError, ValueError):
        raise ValueError("port must be a number") from None
    if not (1024 <= port <= 65535):
        raise ValueError("port must be between 1024 and 65535")
    return port


def _tcp_peer_closed(sock):
    """True if the remote side has closed the connection (checked without sending).

    Never raises: a socket that is being closed by another thread at this very moment
    (select() then raises ValueError or TypeError) simply counts as closed.
    """
    if sock is None:
        return True
    try:
        if sock.fileno() < 0:
            return True
        readable, _, _ = select.select([sock], [], [], 0)
        if not readable:
            return False
        return sock.recv(1, socket.MSG_PEEK) == b""
    except BlockingIOError:
        return False                       # data is not there after all: still open
    except (OSError, ValueError, TypeError):
        return True


# ---------- server node ----------

class ServerNode:
    kind = "server"

    def __init__(self, name, protocol, ip, port, proxy_port, seed=None):
        self.name = name
        self.protocol = protocol
        self.ip = ip
        self.port = port
        self.proxy_port = proxy_port
        self.last_error = None
        self.engine = ChaosEngine(seed=seed, name=f"chaos:{name}")
        if protocol == "tcp":
            self.server = TCPServer(host=ip, port=port, name=name)
            self.proxy = TCPChaosProxy(self.engine, upstream_host=ip, upstream_port=port,
                                       listen_port=proxy_port, name=f"{name}-link")
        else:
            self.server = UDPServer(host=ip, port=port, name=name)
            self.proxy = UDPChaosProxy(self.engine, upstream_host=ip, upstream_port=port,
                                       listen_port=proxy_port, name=f"{name}-link")

    @property
    def server_address(self):
        return (self.ip, self.port)

    def path(self):
        """The hops from this entry point to the server: (label, host, port)."""
        return [(f"{self.name} link", "127.0.0.1", self.proxy_port), (f"{self.name} (server itself)", self.ip, self.port)]

    def path_engines(self):
        return [self.engine]

    @property
    def status(self):
        return "online" if (self.server.is_running and self.proxy.is_running) else "offline"

    @property
    def link_state(self):
        if self.status == "offline":
            return "server_offline"
        cfg = self.engine.get_config()
        if not cfg["link_up"]:
            return "down"
        if (cfg["latency_ms"] > 0 or cfg["jitter_ms"] > 0 or cfg["udp_drop_pct"] > 0
                or cfg["rate_limit_msgs_per_s"] is not None):
            return "degraded"
        return "healthy"

    def start(self):
        if self.status == "online":
            return True
        try:
            self.server.start()
            self.proxy.start()
        except OSError as exc:
            self.last_error = f"cannot start: {exc}"
            self.proxy.stop()
            self.server.stop()
            return False
        self.last_error = None
        return True

    def stop(self):
        self.proxy.stop()
        self.server.stop()

    def describe(self):
        if self.protocol == "tcp":
            st = self.server.get_status()
            detail = (f"{st['active_connections']} active connection(s), "
                      f"{st['stats']['messages_received']} messages received")
        else:
            st = self.server.get_status()
            detail = (f"{st['stats']['datagrams_received']} datagrams received, "
                      f"{len(st['sessions'])} session(s)")
        return {
            "name": self.name,
            "kind": "server",
            "protocol": self.protocol,
            "ip": self.ip,
            "port": self.port,
            "proxy_port": self.proxy_port,
            "status": self.status,
            "link_state": self.link_state,
            "chaos": self.engine.get_config(),
            "target": None,
            "detail": detail,
            "last_error": self.last_error,
        }


# ---------- router node (multi-hop) ----------

class RouterNode:
    """A router hop in front of a server: client -> router -> server link -> server.

    It is a chaos link with its OWN settings (latency, jitter, drops, rate limit, link up/down),
    so a problem can be placed on one hop of a longer path. Clients attached to a router send
    through it; the router forwards to the server's link. It exposes the same attributes as a
    ServerNode where diagnostics need them (protocol, proxy_port, engine, server, status), so every
    measurement tool also works "through the router".
    """
    kind = "router"

    def __init__(self, name, upstream, port, seed=None):
        self.name = name
        self.upstream = upstream                  # the ServerNode this router forwards to
        self.protocol = upstream.protocol
        self.ip = "127.0.0.1"
        self.port = port                          # where clients connect
        self.proxy_port = port
        self.last_error = None
        self.engine = ChaosEngine(seed=seed, name=f"chaos:{name}")
        cls = TCPChaosProxy if upstream.protocol == "tcp" else UDPChaosProxy
        self.proxy = cls(self.engine, upstream_host="127.0.0.1", upstream_port=upstream.proxy_port,
                         listen_port=port, name=f"{name}-hop")

    @property
    def server(self):
        """The real server at the end of the path (for delivery reports)."""
        return self.upstream.server

    @property
    def server_address(self):
        return (self.upstream.ip, self.upstream.port)

    def path(self):
        """The hops from this entry point to the server: (label, host, port)."""
        return [(f"{self.name} (router hop)", "127.0.0.1", self.port)] + self.upstream.path()

    def path_engines(self):
        return [self.engine] + self.upstream.path_engines()

    @property
    def status(self):
        return "online" if self.proxy.is_running else "offline"

    @property
    def link_state(self):
        if self.status == "offline":
            return "router_offline"
        cfg = self.engine.get_config()
        if not cfg["link_up"]:
            return "down"
        if (cfg["latency_ms"] > 0 or cfg["jitter_ms"] > 0 or cfg["udp_drop_pct"] > 0
                or cfg["rate_limit_msgs_per_s"] is not None):
            return "degraded"
        return "healthy"

    def start(self):
        if self.status == "online":
            return True
        try:
            self.proxy.start()
        except OSError as exc:
            self.last_error = f"cannot start: {exc}"
            self.proxy.stop()
            return False
        self.last_error = None
        return True

    def stop(self):
        self.proxy.stop()

    def describe(self):
        st = self.proxy.get_status()
        if self.protocol == "tcp":
            detail = (f"{st['active_connections']} connection(s) routed, "
                      f"{st['stats']['frames_to_server']} messages forwarded")
        else:
            detail = (f"{st['stats']['datagrams_forwarded']} datagrams forwarded, "
                      f"{self.engine.get_stats()['udp_dropped_total']} dropped on this hop")
        return {
            "name": self.name,
            "kind": "router",
            "protocol": self.protocol,
            "ip": self.ip,
            "port": self.port,
            "proxy_port": self.proxy_port,
            "status": self.status,
            "link_state": self.link_state,
            "chaos": self.engine.get_config(),
            "target": self.upstream.name,
            "detail": detail,
            "last_error": self.last_error,
        }


# ---------- client node ----------

class ClientNode:
    kind = "client"

    def __init__(self, name, protocol, ip, server_node):
        self.name = name
        self.protocol = protocol
        self.ip = ip                      # display label (clients connect from loopback)
        self.server_node = server_node
        self.client = None
        self.last_error = None

    @property
    def status(self):
        if self.protocol == "tcp":
            c = self.client
            if c is not None and c.connected and _tcp_peer_closed(c.sock):
                c.close()
                c.last_error = "connection closed by the remote side"
                self.last_error = c.last_error
            return "connected" if (c is not None and c.connected) else "disconnected"
        return "online" if self.client is not None else "offline"

    def start(self):
        self.stop()
        port = self.server_node.proxy_port
        if self.protocol == "tcp":
            client = TCPClient(port=port, name=self.name)
            ok = client.connect()
            self.client = client
            self.last_error = None if ok else client.last_error
            return ok
        self.client = UDPClient(port=port, name=self.name)
        self.last_error = None
        return True

    def stop(self):
        if self.client is not None:
            self.client.close()
            self.client = None

    def describe(self):
        if self.client is None:
            detail = "not started"
        elif self.protocol == "tcp":
            s = self.client.get_status()
            avg = s["rtt_avg_ms"]
            detail = (f"{s['stats']['responses_received']} responses, "
                      f"avg RTT {avg:.2f} ms" if avg is not None else "no responses yet")
        else:
            s = self.client.get_summary()
            detail = f"{s['sent']} datagrams sent, {s['acks_received']} acked"
        return {
            "name": self.name,
            "kind": "client",
            "protocol": self.protocol,
            "ip": self.ip,
            "port": None,
            "proxy_port": self.server_node.proxy_port,
            "status": self.status,
            "link_state": None,
            "chaos": None,
            "target": self.server_node.name,
            "detail": detail,
            "last_error": self.last_error,
        }
