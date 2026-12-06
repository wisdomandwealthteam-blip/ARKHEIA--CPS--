"""Bounded stdlib clearance sidecar; all decisions use trusted ClearanceService.

One process/writer per JSONL ledger. No requests, headers or bodies are logged.
"""
from __future__ import annotations

import argparse
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .ingress import Admission, BODY_TIMEOUT_SECONDS, MAX_BODY_BYTES, NANOSECONDS
from .service import ClearanceService, JSON_HEADERS, UNAVAILABLE, engine_from_env, floor_ns_from_env

MAX_READ = MAX_BODY_BYTES


def make_handler(service: ClearanceService) -> type[BaseHTTPRequestHandler]:
    body_admission = Admission()

    class Handler(BaseHTTPRequestHandler):
        server_version = "ARKHEIA-Clearance/1.0"
        sys_version = ""
        timeout = BODY_TIMEOUT_SECONDS

        def _reply(self, status, headers, payload):
            self.send_response(status)
            for k, v in headers:
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def _serve(self, method: str) -> None:
            rejected = body_admission.acquire()
            if rejected is not None:
                self.close_connection = True
                return self._reply(429 if rejected == "rate_limited" else 503, JSON_HEADERS, UNAVAILABLE)
            try:
                lengths = self.headers.get_all("Content-Length", [])
                length_hdr = lengths[0] if len(lengths) == 1 else "0"
                if (len(lengths) > 1 or not length_hdr or any(c not in "0123456789" for c in length_hdr)
                        or self.headers.get_all("Transfer-Encoding", [])):
                    self.close_connection = True
                    return self._reply(400, JSON_HEADERS, UNAVAILABLE)
                normalized = length_hdr.lstrip("0") or "0"
                if len(normalized) > 5 or int(normalized) > MAX_READ:
                    self.close_connection = True
                    return self._reply(413, JSON_HEADERS, UNAVAILABLE)
                length = int(normalized)
                body = bytearray()
                deadline = time.monotonic_ns() + BODY_TIMEOUT_SECONDS * NANOSECONDS
                try:
                    while len(body) < length:
                        remaining = deadline - time.monotonic_ns()
                        if remaining <= 0:
                            raise TimeoutError()
                        self.connection.settimeout(max(1, remaining // NANOSECONDS))
                        chunk = self.rfile.read1(min(8192, length - len(body)))
                        if not chunk:
                            self.close_connection = True
                            return self._reply(400, JSON_HEADERS, UNAVAILABLE)
                        body.extend(chunk)
                except (TimeoutError, socket.timeout):
                    self.close_connection = True
                    return self._reply(408, JSON_HEADERS, UNAVAILABLE)
                headers = {k.lower(): v for k, v in self.headers.items()}
                status, out_headers, payload = service.dispatch(method, self.path, bytes(body), headers)
                self._reply(status, out_headers, payload)
            finally:
                body_admission.release()

        def do_POST(self) -> None:
            self._serve("POST")

        def do_GET(self) -> None:
            self._serve("GET")

        def log_message(self, fmt: str, *args) -> None:
            return

    return Handler


class BoundedHTTPServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, *args, **kwargs):
        self._workers = threading.BoundedSemaphore(16)
        super().__init__(*args, **kwargs)

    def process_request(self, request, client_address):
        if not self._workers.acquire(blocking=False):
            try:
                request.setblocking(False)
                request.sendall(b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            except OSError:
                pass
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._workers.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._workers.release()

    def handle_error(self, request, client_address):
        # stdlib otherwise prints raw exception messages/tracebacks.
        return


def build_server(service: ClearanceService, host: str = "127.0.0.1", port: int = 8090) -> ThreadingHTTPServer:
    return BoundedHTTPServer((host, port), make_handler(service))


def main() -> None:
    ap = argparse.ArgumentParser(description="ARKHEIA Mandate / Aegis-Swarm clearance sidecar")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8090)
    args = ap.parse_args()
    service = ClearanceService(engine_from_env(), floor_ns_from_env())
    srv = build_server(service, args.host, args.port)
    print(f"arkheia-clearance listening on {args.host}:{args.port} key={service.engine.public_key_id}")
    srv.serve_forever()


if __name__ == "__main__":
    main()
