"""Steady background traffic from lab clients, so the dashboard has something to measure.

TCP clients send real request/response messages (and reconnect automatically if the
connection drops while their server is online). UDP clients send numbered datagrams.
For UDP, "ok" means the datagram was handed to the operating system (UDP gives no
delivery confirmation).
"""

import threading
import time


class _Job:
    def __init__(self, name, rate, payload):
        self.name = name
        self.rate = rate
        self.payload = payload
        self.stop = threading.Event()
        self.thread = None
        self.sent = 0
        self.ok = 0
        self.failed = 0
        self.last_error = None


class TrafficGenerator:
    def __init__(self, lab):
        self.lab = lab
        self._lock = threading.RLock()
        self._jobs = {}

    # ---------- control ----------

    def start(self, client_name, rate_per_s=10.0, payload_size=64):
        node = self.lab.get_node(client_name)          # KeyError if unknown
        if node.kind != "client":
            raise ValueError(f"'{client_name}' is not a client")
        try:
            rate = float(rate_per_s)
        except (TypeError, ValueError):
            raise ValueError("rate must be a number") from None
        if not (0.1 <= rate <= 200):
            raise ValueError("rate must be between 0.1 and 200 messages per second")
        try:
            payload = int(payload_size)
        except (TypeError, ValueError):
            raise ValueError("payload size must be a number") from None
        if not (1 <= payload <= 1000):
            raise ValueError("payload size must be between 1 and 1000 bytes")

        with self._lock:
            old = self._jobs.pop(client_name, None)
        if old:
            self._halt(old)
        if node.client is None:
            node.start()
        job = _Job(client_name, rate, payload)
        job.thread = threading.Thread(target=self._run, args=(job,),
                                      name=f"traffic-{client_name}", daemon=True)
        with self._lock:
            self._jobs[client_name] = job
        job.thread.start()

    def start_all(self, rate_per_s=10.0, payload_size=64):
        for node in self.lab.clients():
            self.start(node.name, rate_per_s, payload_size)

    @staticmethod
    def _halt(job):
        job.stop.set()
        if job.thread:
            job.thread.join(timeout=3)

    def stop(self, client_name):
        with self._lock:
            job = self._jobs.get(client_name)
        if job:
            self._halt(job)

    def stop_all(self):
        with self._lock:
            jobs = list(self._jobs.values())
        for job in jobs:
            self._halt(job)

    # ---------- reporting ----------

    def is_running(self, client_name):
        with self._lock:
            job = self._jobs.get(client_name)
        return bool(job and job.thread and job.thread.is_alive() and not job.stop.is_set())

    def status(self):
        with self._lock:
            jobs = list(self._jobs.values())
        return {
            j.name: {
                "running": bool(j.thread and j.thread.is_alive() and not j.stop.is_set()),
                "rate_per_s": j.rate,
                "payload_size": j.payload,
                "sent": j.sent,
                "ok": j.ok,
                "failed": j.failed,
                "last_error": j.last_error,
            }
            for j in jobs
        }

    # ---------- the worker ----------

    def _run(self, job):
        interval = 1.0 / job.rate
        next_t = time.monotonic()
        last_reconnect = 0.0
        while not job.stop.is_set():
            try:
                node = self.lab.get_node(job.name)
            except KeyError:
                break
            client = node.client

            if node.protocol == "tcp":
                if client is None or node.status != "connected":
                    now = time.monotonic()
                    if now - last_reconnect >= 1.0:
                        last_reconnect = now
                        if node.server_node.status == "online":
                            node.start()                 # reconnect attempt
                    job.last_error = node.last_error or "not connected"
                    job.stop.wait(0.2)
                    next_t = time.monotonic()
                    continue
                result = client.send_text("x" * job.payload)
                job.sent += 1
                if result["ok"]:
                    job.ok += 1
                else:
                    job.failed += 1
                    job.last_error = result["error"]
            else:
                if client is None:
                    job.last_error = "client not started"
                    job.stop.wait(0.2)
                    next_t = time.monotonic()
                    continue
                job.sent += 1
                if client.send_next(job.payload) is not None:
                    job.ok += 1
                else:
                    job.failed += 1
                    job.last_error = "send failed"

            next_t += interval
            delay = next_t - time.monotonic()
            if delay > 0:
                job.stop.wait(delay)
            elif delay < -1.0:
                next_t = time.monotonic()                # we fell far behind: do not burst
