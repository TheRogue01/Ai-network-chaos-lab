"""NetworkLab: creates, wires, starts and stops virtual nodes."""

import threading

import config
from network.nodes import (
    ClientNode,
    RouterNode,
    ServerNode,
    validate_ip,
    validate_name,
    validate_port,
    validate_protocol,
)

ACTIVE_CLIENT_STATUSES = ("connected", "online")


class NetworkLab:
    def __init__(self, seed=None, base_port=9001):
        self.seed = seed
        self.base_port = base_port
        self._lock = threading.RLock()
        self._servers = {}
        self._routers = {}
        self._clients = {}

    # ---------- building the network ----------

    def _check_new_name(self, name):
        validate_name(name)
        if name in self._servers or name in self._routers or name in self._clients:
            raise ValueError(f"a device named '{name}' already exists")

    def _used_ports(self):
        used = set()
        for s in self._servers.values():
            used.update((s.port, s.proxy_port))
        for r in self._routers.values():
            used.add(r.port)
        return used

    def _next_free_port(self, start):
        used = self._used_ports()
        port = start
        while port in used:
            port += 1
        if port > 65535:
            raise ValueError("no free port left")
        return port

    def add_server(self, name, protocol, ip="127.0.0.1", port=None, proxy_port=None):
        with self._lock:
            self._check_new_name(name)
            protocol = validate_protocol(protocol)
            ip = validate_ip(ip)
            port = self._next_free_port(self.base_port) if port is None else validate_port(port)
            if port in self._used_ports():
                raise ValueError(f"port {port} is already used by the lab")
            if proxy_port is None:
                proxy_port = self._next_free_port(port + 100)
                if proxy_port == port:
                    proxy_port = self._next_free_port(port + 1)
            else:
                proxy_port = validate_port(proxy_port)
            if proxy_port == port or proxy_port in self._used_ports():
                raise ValueError(f"proxy port {proxy_port} is already used by the lab")
            node = ServerNode(name, protocol, ip, port, proxy_port, seed=self.seed)
            self._servers[name] = node
            return node

    def add_router(self, name, server_name, port=None):
        """Put a router hop in front of a server: clients attached to the router reach the
        server through two chaos links (the router hop, then the server's own link)."""
        with self._lock:
            self._check_new_name(name)
            server = self._servers.get(server_name)
            if server is None:
                raise ValueError(f"unknown server '{server_name}'")
            port = self._next_free_port(server.port + 400) if port is None else validate_port(port)
            if port in self._used_ports():
                raise ValueError(f"port {port} is already used by the lab")
            node = RouterNode(name, server, port, seed=self.seed)
            self._routers[name] = node
            return node

    def add_client(self, name, protocol, server_name, ip=None):
        """Attach a client to a server, or to a router in front of a server."""
        with self._lock:
            self._check_new_name(name)
            protocol = validate_protocol(protocol)
            server = self._servers.get(server_name) or self._routers.get(server_name)
            if server is None:
                raise ValueError(f"unknown server or router '{server_name}'")
            if server.protocol != protocol:
                kind = "router" if server.kind == "router" else "server"
                raise ValueError(f"a {protocol.upper()} client cannot connect to a "
                                 f"{server.protocol.upper()} {kind}")
            if ip is None or str(ip).strip() == "":
                n = 1
                taken = {c.ip for c in self._clients.values()}
                while f"127.0.1.{n}" in taken:
                    n += 1
                ip = f"127.0.1.{n}"
            else:
                ip = validate_ip(ip)
                if ip in {c.ip for c in self._clients.values()}:
                    raise ValueError(f"client IP {ip} is already used")
            node = ClientNode(name, protocol, ip, server)
            self._clients[name] = node
            return node

    def remove_node(self, name):
        with self._lock:
            node = self.get_node(name)
            if node.kind == "server":
                for router in [r for r in self._routers.values() if r.upstream is node]:
                    self.remove_node(router.name)
                for client in [c for c in self._clients.values() if c.server_node is node]:
                    client.stop()
                    del self._clients[client.name]
                node.stop()
                del self._servers[name]
            elif node.kind == "router":
                for client in [c for c in self._clients.values() if c.server_node is node]:
                    client.stop()
                    del self._clients[client.name]
                node.stop()
                del self._routers[name]
            else:
                node.stop()
                del self._clients[name]

    # ---------- lookup ----------

    def get_node(self, name):
        with self._lock:
            if name in self._servers:
                return self._servers[name]
            if name in self._routers:
                return self._routers[name]
            if name in self._clients:
                return self._clients[name]
        raise KeyError(f"no device named '{name}'")

    def servers(self):
        with self._lock:
            return list(self._servers.values())

    def routers(self):
        with self._lock:
            return list(self._routers.values())

    def links(self):
        """Every node that carries a chaos link: servers, then routers."""
        return self.servers() + self.routers()

    def clients(self):
        with self._lock:
            return list(self._clients.values())

    def clients_behind(self, node):
        """Clients whose path goes through `node` (a server or a router)."""
        out = []
        for c in self.clients():
            hop = c.server_node
            while hop is not None:
                if hop is node:
                    out.append(c)
                    break
                hop = getattr(hop, "upstream", None)
        return out

    # ---------- start / stop ----------

    def start_node(self, name):
        return self.get_node(name).start()

    def stop_node(self, name):
        self.get_node(name).stop()

    def start_all(self):
        results = {}
        for s in self.servers():
            results[s.name] = s.start()
        for r in self.routers():
            results[r.name] = r.start()
        for c in self.clients():
            results[c.name] = c.start()
        return results

    def stop_all(self):
        for c in self.clients():
            c.stop()
        for r in self.routers():
            r.stop()
        for s in self.servers():
            s.stop()

    def shutdown(self):
        self.stop_all()

    # ---------- reporting ----------

    def get_topology(self):
        nodes, edges = [], []
        for s in self.servers():
            nodes.append(s.describe())
        for r in self.routers():
            d = r.describe()
            nodes.append(d)
            edges.append({                         # the backbone: router -> server link
                "client": r.name,
                "server": r.upstream.name,
                "protocol": r.protocol,
                "link_state": r.upstream.link_state if d["status"] == "online" else "router_offline",
                "client_status": d["status"],
                "chaos": r.upstream.engine.get_config(),
                "kind": "backbone",
            })
        for c in self.clients():
            d = c.describe()
            nodes.append(d)
            state = c.server_node.link_state
            if state in ("healthy", "degraded") and d["status"] not in ACTIVE_CLIENT_STATUSES:
                state = "inactive"
            edges.append({
                "client": c.name,
                "server": c.server_node.name,
                "protocol": c.protocol,
                "link_state": state,
                "client_status": d["status"],
                "chaos": c.server_node.engine.get_config(),
                "kind": "access",
            })
        return {"nodes": nodes, "edges": edges}

    def get_summary(self):
        topo = self.get_topology()
        servers = [n for n in topo["nodes"] if n["kind"] == "server"]
        routers = [n for n in topo["nodes"] if n["kind"] == "router"]
        clients = [n for n in topo["nodes"] if n["kind"] == "client"]
        links = {}
        for e in topo["edges"]:
            links[e["link_state"]] = links.get(e["link_state"], 0) + 1
        return {
            "servers_total": len(servers),
            "servers_online": sum(1 for n in servers if n["status"] == "online"),
            "routers_total": len(routers),
            "routers_online": sum(1 for n in routers if n["status"] == "online"),
            "clients_total": len(clients),
            "clients_active": sum(1 for n in clients if n["status"] in ACTIVE_CLIENT_STATUSES),
            "links": links,
        }

    # ---------- quick real-traffic test ----------

    def send_test(self, client_name, count=10):
        """Send real test traffic from one client through its link."""
        node = self.get_node(client_name)
        if node.kind != "client":
            raise ValueError(f"'{client_name}' is not a client")
        if node.client is None:
            return {"protocol": node.protocol, "ok": False, "error": "client is not started"}
        if node.protocol == "tcp":
            if node.status != "connected":
                return {"protocol": "tcp", "ok": False, "error": "client is not connected"}
            r = node.client.send_text("test message from the topology page")
            return {"protocol": "tcp", "ok": r["ok"], "rtt_ms": r["rtt_ms"], "error": r["error"]}
        before = node.client.get_summary()
        summary = node.client.send_burst(count, interval_s=0.002, ack_wait_s=1.0)
        sent = summary["sent"] - before["sent"]              # this test only, not the client's lifetime total
        acks = summary["acks_received"] - before["acks_received"]
        return {
            "protocol": "udp",
            "ok": sent > 0 and acks == sent,
            "sent": sent,
            "acks_received": acks,
            "ack_loss_pct": (100.0 * (sent - acks) / sent) if sent else 0.0,
            "rtt_avg_ms": summary["rtt_avg_ms"],
            "error": None,
        }

    # ---------- multi-hop demo ----------

    def add_multi_hop_demo(self, start=True):
        """Add router-1 in front of the first TCP server and tcp-client-3 behind it.

        Path: tcp-client-3 -> router-1 -> tcp-server-1 link -> tcp-server-1. Returns the router.
        Safe to call twice (it reuses what already exists).
        """
        with self._lock:
            router = self._routers.get("router-1")
            if router is None:
                server = next((s for s in self.servers() if s.protocol == "tcp"), None)
                if server is None:
                    raise ValueError("the multi-hop demo needs a TCP server")
                router = self.add_router("router-1", server.name)
            if "tcp-client-3" not in self._clients:
                self.add_client("tcp-client-3", "tcp", router.name)
        if start:
            if router.upstream.status != "online":
                router.upstream.start()
            router.start()
            client = self.get_node("tcp-client-3")
            if client.status != "connected":
                client.start()
        return router

    # ---------- a message typed by the user ----------

    MAX_MESSAGE_CHARS = 1000

    def send_message(self, client_name, text, count=1):
        """Send a user-typed message `count` times from one client through its link.

        TCP: every message must come back as an identical echo; the RTT of each is measured.
        UDP: each copy is a numbered datagram; the server acknowledges what it receives.
        Results are real measurements, and UDP loss here is application-level.
        """
        node = self.get_node(client_name)
        if node.kind != "client":
            raise ValueError(f"'{client_name}' is not a client")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("type a message first")
        if len(text) > self.MAX_MESSAGE_CHARS:
            raise ValueError(f"messages are limited to {self.MAX_MESSAGE_CHARS} characters")
        try:
            count = int(count)
        except (TypeError, ValueError):
            raise ValueError("count must be a number") from None
        if not (1 <= count <= 100):
            raise ValueError("count must be between 1 and 100")
        if node.client is None:
            return {"protocol": node.protocol, "ok": False, "sent": 0, "error": "client is not started"}

        if node.protocol == "tcp":
            if node.status != "connected":
                return {"protocol": "tcp", "ok": False, "sent": 0, "error": "client is not connected"}
            replies, rtts, echoes, error = 0, [], [], None
            for _ in range(count):
                r = node.client.send_text(text)
                if not r["ok"]:
                    error = r["error"]
                    break
                echo = (r["response"] or {}).get("echo")
                echoes.append(echo)
                if echo == text:
                    replies += 1
                    rtts.append(r["rtt_ms"])
            sent = len(echoes) + (1 if error else 0)
            return {
                "protocol": "tcp",
                "ok": error is None and replies == count,
                "sent": sent,
                "replies": replies,
                "echo": echoes[-1] if echoes else None,
                "rtt_avg_ms": (sum(rtts) / len(rtts)) if rtts else None,
                "rtt_max_ms": max(rtts) if rtts else None,
                "error": error,
            }

        seqs = []
        try:
            for _ in range(count):
                seq = node.client.send_next(text=text)
                if seq is not None:
                    seqs.append(seq)
        except ValueError as exc:                  # too large for one datagram
            return {"protocol": "udp", "ok": False, "sent": len(seqs), "error": str(exc)}
        rtts = [node.client.wait_for_ack(seq, timeout_s=1.5) for seq in seqs]
        acked = [r for r in rtts if r is not None]
        return {
            "protocol": "udp",
            "ok": bool(seqs) and len(acked) == len(seqs),
            "sent": len(seqs),
            "acked": len(acked),
            "not_acked": len(seqs) - len(acked),
            "sequence_numbers": seqs,
            "rtt_avg_ms": (sum(acked) / len(acked)) if acked else None,
            "rtt_max_ms": max(acked) if acked else None,
            "error": None if seqs else "nothing could be sent",
        }


def build_default_lab(seed=None):
    """The starter network: 2 servers and 3 clients (not started yet)."""
    lab = NetworkLab(seed=seed)
    lab.add_server("tcp-server-1", "tcp", "127.0.0.1", config.TCP_SERVER_PORT, config.CHAOS_PROXY_TCP_PORT)
    lab.add_server("udp-server-1", "udp", "127.0.0.1", config.UDP_SERVER_PORT, config.CHAOS_PROXY_UDP_PORT)
    lab.add_client("tcp-client-1", "tcp", "tcp-server-1")
    lab.add_client("tcp-client-2", "tcp", "tcp-server-1")
    lab.add_client("udp-client-1", "udp", "udp-server-1")
    return lab
