"""Chaos proxies: forward real TCP/UDP traffic while the engine applies problems.

Clients connect to the PROXY port; the proxy talks to the real server.

Robustness: the TCP proxy relays at most MAX_TCP_CONNECTIONS connections at once and
never lets a connection survive a link cut or a proxy stop, even one that was still
being set up at that moment. The UDP proxy keeps one upstream socket per client
address only while it is in use: mappings idle for UDP_IDLE_TIMEOUT_S are closed, and
at most MAX_UDP_MAPPINGS exist at once (the least recently used is closed first).
"""

import heapq
import itertools
import socket
import threading
import time
from collections import deque

import config
from network.protocol import ConnectionClosed, ProtocolError, recv_frame, send_message
from network.tcp_server import make_listening_socket

MAX_TCP_CONNECTIONS = 64
UDP_IDLE_TIMEOUT_S = 30.0
MAX_UDP_MAPPINGS = 128


def _disable_udp_connreset(sock):
    """Windows: ignore ICMP 'port unreachable' errors on UDP sockets."""
    if hasattr(socket, "SIO_UDP_CONNRESET"):
        try:
            sock.ioctl(socket.SIO_UDP_CONNRESET, False)
        except (OSError, ValueError):
            pass


def _close_socket(sock):
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    try:
        sock.close()
    except OSError:
        pass


# =====================================================================
# TCP proxy
# =====================================================================

class TCPChaosProxy:
    def __init__(self, engine, upstream_host=config.HOST, upstream_port=config.TCP_SERVER_PORT,
                 listen_host=config.HOST, listen_port=config.CHAOS_PROXY_TCP_PORT,
                 name="tcp-chaos-proxy"):
        self.engine = engine
        self.upstream_host = upstream_host
        self.upstream_port = upstream_port
        self.listen_host = listen_host
        self.port = listen_port
        self.name = name
        self._listener = None
        self._accept_thread = None
        self._running = threading.Event()
        self._stop = threading.Event()
        self._lock = threading.RLock()
        self._pairs = set()               # (client_socket, upstream_socket)
        self.events = deque(maxlen=200)
        self.stats = self._empty_stats()

    @staticmethod
    def _empty_stats():
        return {
            "connections_total": 0,
            "frames_to_server": 0,
            "frames_to_client": 0,
            "bytes_to_server": 0,
            "bytes_to_client": 0,
            "upstream_failures": 0,
            "rejected_link_down": 0,
            "rejected_full": 0,
            "total_added_delay_ms": 0.0,
        }

    @property
    def is_running(self):
        return self._running.is_set()

    def _log(self, level, message):
        with self._lock:
            self.events.append(
                {"time": time.time(), "level": level, "source": self.name, "message": message}
            )

    # ---------- lifecycle ----------

    def start(self):
        if self.is_running:
            return
        sock = make_listening_socket(socket.SOCK_STREAM, self.listen_host, self.port)
        self.port = sock.getsockname()[1]
        sock.listen(16)
        sock.settimeout(0.5)
        self._listener = sock
        self._stop.clear()
        with self._lock:
            self.stats = self._empty_stats()
        self._running.set()
        self.engine.subscribe(self._on_config)
        self._accept_thread = threading.Thread(target=self._accept_loop,
                                               name=f"{self.name}-accept", daemon=True)
        self._accept_thread.start()
        self._log("info", f"proxy on {self.listen_host}:{self.port} -> "
                          f"{self.upstream_host}:{self.upstream_port}")

    def stop(self):
        if not self.is_running:
            return
        self._running.clear()
        self._stop.set()
        self.engine.unsubscribe(self._on_config)
        try:
            self._listener.close()
        except OSError:
            pass
        self.drop_all_connections()
        if self._accept_thread:
            self._accept_thread.join(timeout=2)
        self._log("warning", "proxy stopped")

    def _on_config(self, cfg):
        if not cfg["link_up"]:
            self.drop_all_connections()
            self._log("error", "link down: all proxied TCP connections cut")

    def drop_all_connections(self):
        with self._lock:
            pairs = list(self._pairs)
        for pair in pairs:
            self._close_pair(pair)

    def _close_pair(self, pair):
        with self._lock:
            self._pairs.discard(pair)
        for sock in pair:
            _close_socket(sock)

    # ---------- relaying ----------

    def _accept_loop(self):
        while self._running.is_set():
            try:
                conn, addr = self._listener.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            if not self.engine.link_up:
                with self._lock:
                    self.stats["rejected_link_down"] += 1
                _close_socket(conn)
                continue
            with self._lock:
                full = len(self._pairs) >= MAX_TCP_CONNECTIONS
                if full:
                    self.stats["rejected_full"] += 1
            if full:
                self._log("warning", f"connection refused: {MAX_TCP_CONNECTIONS} connections already relayed")
                _close_socket(conn)
                continue
            threading.Thread(target=self._serve, args=(conn, addr),
                             name=f"{self.name}-conn-{addr[1]}", daemon=True).start()

    def _serve(self, client, addr):
        try:
            upstream = socket.create_connection((self.upstream_host, self.upstream_port), timeout=2.0)
        except OSError as exc:
            with self._lock:
                self.stats["upstream_failures"] += 1
            self._log("error", f"cannot reach upstream server: {exc}")
            _close_socket(client)
            return
        client.settimeout(None)
        upstream.settimeout(None)
        for s in (client, upstream):
            s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        pair = (client, upstream)
        with self._lock:
            self._pairs.add(pair)
            self.stats["connections_total"] += 1
        # The link may have been cut, or the proxy stopped, while this connection was
        # being set up (after drop_all_connections() already ran). Re-check now that it
        # is registered, so it can never survive the cut.
        if not self.engine.link_up or not self._running.is_set():
            with self._lock:
                if not self.engine.link_up:
                    self.stats["rejected_link_down"] += 1
            self._close_pair(pair)
            return
        threading.Thread(target=self._pump_responses, args=(upstream, client, pair),
                         name=f"{self.name}-resp-{addr[1]}", daemon=True).start()
        self._pump_requests(client, upstream, pair)

    def _pump_requests(self, client, upstream, pair):
        """client -> server. Rate limit and delay are applied here."""
        try:
            while self._running.is_set():
                msg, _ = recv_frame(client)
                if not self.engine.link_up:
                    break
                if not self.engine.limiter.acquire(self._stop):
                    break
                delay = self.engine.forward_delay_s()
                if delay > 0 and self._stop.wait(delay):
                    break
                if not self.engine.link_up:
                    break
                # Note: never change a socket's timeout here. Each socket is used by two threads
                # at once (one sending, one receiving), and changing the timeout switches it
                # between blocking and non-blocking under the other thread's feet.
                sent = send_message(upstream, msg)
                with self._lock:
                    self.stats["frames_to_server"] += 1
                    self.stats["bytes_to_server"] += sent
                    self.stats["total_added_delay_ms"] += delay * 1000.0
        except (ConnectionClosed, ProtocolError, OSError, ValueError):
            pass
        finally:
            self._close_pair(pair)

    def _pump_responses(self, upstream, client, pair):
        """server -> client (passed through unchanged)."""
        try:
            while self._running.is_set():
                msg, _ = recv_frame(upstream)
                sent = send_message(client, msg)
                with self._lock:
                    self.stats["frames_to_client"] += 1
                    self.stats["bytes_to_client"] += sent
        except (ConnectionClosed, ProtocolError, OSError, ValueError):
            pass
        finally:
            self._close_pair(pair)

    def get_status(self):
        with self._lock:
            return {
                "name": self.name,
                "listen": f"{self.listen_host}:{self.port}",
                "upstream": f"{self.upstream_host}:{self.upstream_port}",
                "running": self.is_running,
                "active_connections": len(self._pairs),
                "stats": dict(self.stats),
            }


# =====================================================================
# UDP proxy
# =====================================================================

class DelayScheduler:
    """Runs callables after a delay, without blocking the receive loop."""

    def __init__(self):
        self._heap = []
        self._cv = threading.Condition()
        self._counter = itertools.count()
        self._stopped = False
        self._thread = threading.Thread(target=self._run, name="delay-scheduler", daemon=True)
        self._thread.start()

    def schedule(self, delay_s, fn):
        with self._cv:
            heapq.heappush(self._heap, (time.monotonic() + delay_s, next(self._counter), fn))
            self._cv.notify()

    def _run(self):
        while True:
            with self._cv:
                while not self._stopped:
                    if not self._heap:
                        self._cv.wait()
                        continue
                    wait = self._heap[0][0] - time.monotonic()
                    if wait <= 0:
                        break
                    self._cv.wait(timeout=wait)
                if self._stopped:
                    return
                _, _, fn = heapq.heappop(self._heap)
            try:
                fn()
            except Exception:
                pass

    def stop(self):
        with self._cv:
            self._stopped = True
            self._heap.clear()
            self._cv.notify_all()
        self._thread.join(timeout=2)


class UDPChaosProxy:
    """Datagram proxy. Drops and delays apply client -> server only.

    Replies (acks) from the server are relayed back unchanged.
    """

    def __init__(self, engine, upstream_host=config.HOST, upstream_port=config.UDP_SERVER_PORT,
                 listen_host=config.HOST, listen_port=config.CHAOS_PROXY_UDP_PORT,
                 name="udp-chaos-proxy"):
        self.engine = engine
        self.upstream_host = upstream_host
        self.upstream_port = upstream_port
        self.listen_host = listen_host
        self.port = listen_port
        self.name = name
        self._sock = None
        self._thread = None
        self._scheduler = None
        self._running = threading.Event()
        self._lock = threading.RLock()
        self._upstreams = {}              # client_addr -> upstream socket (least recently used first)
        self._last_used = {}              # client_addr -> time.monotonic() of last datagram
        self._return_threads = []
        self._last_sweep = 0.0
        self.events = deque(maxlen=200)
        self.stats = self._empty_stats()

    @staticmethod
    def _empty_stats():
        return {
            "datagrams_received": 0,
            "datagrams_forwarded": 0,
            "datagrams_returned": 0,
            "bytes_received": 0,
            "send_errors": 0,
            "mappings_closed": 0,
            "total_added_delay_ms": 0.0,
        }

    @property
    def is_running(self):
        return self._running.is_set()

    def _log(self, level, message):
        with self._lock:
            self.events.append(
                {"time": time.time(), "level": level, "source": self.name, "message": message}
            )

    def start(self):
        if self.is_running:
            return
        sock = make_listening_socket(socket.SOCK_DGRAM, self.listen_host, self.port)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 20)
        except OSError:
            pass
        _disable_udp_connreset(sock)
        self.port = sock.getsockname()[1]
        sock.settimeout(0.2)
        self._sock = sock
        with self._lock:
            self.stats = self._empty_stats()
            self._upstreams = {}
            self._last_used = {}
            self._return_threads = []
        self._scheduler = DelayScheduler()
        self._running.set()
        self._thread = threading.Thread(target=self._loop, name=f"{self.name}-loop", daemon=True)
        self._thread.start()
        self._log("info", f"proxy on {self.listen_host}:{self.port} -> "
                          f"{self.upstream_host}:{self.upstream_port}")

    def stop(self):
        if not self.is_running:
            return
        self._running.clear()
        try:
            self._sock.close()
        except OSError:
            pass
        with self._lock:
            upstreams = list(self._upstreams.values())
            self._upstreams = {}
            self._last_used = {}
        for up in upstreams:
            try:
                up.close()
            except OSError:
                pass
        if self._scheduler:
            self._scheduler.stop()
        if self._thread:
            self._thread.join(timeout=2)
        self._log("warning", "proxy stopped")

    def _loop(self):
        while self._running.is_set():
            try:
                data, addr = self._sock.recvfrom(65535)
            except socket.timeout:
                self._sweep_idle()
                continue
            except ConnectionResetError:
                continue
            except OSError:
                break
            with self._lock:
                self.stats["datagrams_received"] += 1
                self.stats["bytes_received"] += len(data)
            self._sweep_idle()
            if self.engine.udp_decision() is not None:
                continue                      # dropped (the engine counted it)
            delay = self.engine.forward_delay_s()
            if delay > 0:
                with self._lock:
                    self.stats["total_added_delay_ms"] += delay * 1000.0
                self._scheduler.schedule(delay, lambda d=data, a=addr: self._forward(d, a))
            else:
                self._forward(data, addr)

    def _close_mapping(self, client_addr):
        """Close the upstream socket of one client (its return thread then ends). Lock held."""
        up = self._upstreams.pop(client_addr, None)
        self._last_used.pop(client_addr, None)
        if up is not None:
            try:
                up.close()
            except OSError:
                pass
            self.stats["mappings_closed"] += 1

    def _sweep_idle(self):
        """Close mappings nobody has used for UDP_IDLE_TIMEOUT_S (checked about once a second)."""
        now = time.monotonic()
        with self._lock:
            if now - self._last_sweep < 1.0:
                return
            self._last_sweep = now
            idle = [a for a, used in self._last_used.items() if now - used > UDP_IDLE_TIMEOUT_S]
            for addr in idle:
                self._close_mapping(addr)
            self._return_threads = [t for t in self._return_threads if t.is_alive()]

    def _upstream_for(self, client_addr):
        with self._lock:
            up = self._upstreams.get(client_addr)
            if up is None:
                while len(self._upstreams) >= MAX_UDP_MAPPINGS:
                    self._close_mapping(next(iter(self._upstreams)))
                up = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                _disable_udp_connreset(up)
                up.bind((self.listen_host, 0))
                up.settimeout(0.2)
                self._upstreams[client_addr] = up
                t = threading.Thread(target=self._return_loop, args=(up, client_addr),
                                     name=f"{self.name}-return", daemon=True)
                self._return_threads.append(t)
                t.start()
            else:
                self._upstreams[client_addr] = self._upstreams.pop(client_addr)   # most recently used
            self._last_used[client_addr] = time.monotonic()
            return up

    def _forward(self, data, client_addr):
        if not self.is_running:
            return
        try:
            up = self._upstream_for(client_addr)
            up.sendto(data, (self.upstream_host, self.upstream_port))
            with self._lock:
                self.stats["datagrams_forwarded"] += 1
        except OSError:
            with self._lock:
                self.stats["send_errors"] += 1

    def _return_loop(self, up, client_addr):
        while self._running.is_set():
            try:
                data, _ = up.recvfrom(65535)
            except socket.timeout:
                continue
            except ConnectionResetError:
                continue
            except (OSError, ValueError):          # the mapping was closed (idle or proxy stopped)
                break
            try:
                self._sock.sendto(data, client_addr)
                with self._lock:
                    self.stats["datagrams_returned"] += 1
                    if client_addr in self._last_used:
                        self._last_used[client_addr] = time.monotonic()
            except OSError:
                pass

    def get_status(self):
        with self._lock:
            return {
                "name": self.name,
                "listen": f"{self.listen_host}:{self.port}",
                "upstream": f"{self.upstream_host}:{self.upstream_port}",
                "running": self.is_running,
                "active_mappings": len(self._upstreams),
                "stats": dict(self.stats),
            }
