"""Lock events over the network: the board serves, the Mac listens (DECISIONS.md D36).

One JSON object per line over TCP. The board's EventServer accepts any number of listeners; send() only
queues, so a slow or vanished listener never stalls the camera loop. A listener can send "ping <x>" and gets
{"type": "pong", "x": <x>} back, to measure the round trip.
"""
import json
import queue
import socket
import threading
import time


class EventServer:
    def __init__(self, port=5005, log=print):
        self.port, self.log = port, log
        self._clients = []  # one queue per connected listener
        self._lock = threading.Lock()
        self._sock = socket.create_server(("0.0.0.0", port), reuse_port=True)
        threading.Thread(target=self._accept, daemon=True).start()

    def send(self, event):
        line = (json.dumps({**event, "t": time.time()}) + "\n").encode()
        with self._lock:
            for q in self._clients:
                q.put(line)

    def _accept(self):
        while True:
            conn, addr = self._sock.accept()
            q = queue.Queue()
            with self._lock:
                self._clients.append(q)
            self.log(f"[events] listener connected: {addr[0]}")
            threading.Thread(target=self._serve, args=(conn, addr, q), daemon=True).start()

    def _serve(self, conn, addr, q):
        conn.settimeout(0.05)
        buf = b""
        try:
            while True:
                try:
                    while True:
                        conn.sendall(q.get_nowait())
                except queue.Empty:
                    pass
                try:
                    data = conn.recv(1024)
                except socket.timeout:
                    continue
                if not data:
                    break
                buf += data
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    if line.startswith(b"ping "):
                        x = line[5:].decode()
                        conn.sendall((json.dumps({"type": "pong", "x": x}) + "\n").encode())
        except OSError:
            pass
        finally:
            with self._lock:
                self._clients.remove(q)
            conn.close()
            self.log(f"[events] listener disconnected: {addr[0]}")


class EventClient:
    """for event in EventClient(host, port): ...  Reconnects forever; yields {"type": "connected"} each time."""

    def __init__(self, host, port=5005, retry_s=2.0):
        self.host, self.port, self.retry_s = host, port, retry_s
        self.sock = None

    def ping(self):
        if self.sock:
            self.sock.sendall(f"ping {time.perf_counter()}\n".encode())

    def __iter__(self):
        while True:
            try:
                self.sock = socket.create_connection((self.host, self.port), timeout=5)
                self.sock.settimeout(None)
                self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)  # notice a link that silently died
                yield {"type": "connected"}
                for line in self.sock.makefile("r"):
                    event = json.loads(line)
                    if event.get("type") == "pong":
                        event["rtt_ms"] = 1000 * (time.perf_counter() - float(event["x"]))
                    yield event
                yield {"type": "disconnected", "error": "the lock closed the connection (app restarted?)"}
            except OSError as e:
                yield {"type": "disconnected", "error": str(e)}
            self.sock = None
            time.sleep(self.retry_s)
