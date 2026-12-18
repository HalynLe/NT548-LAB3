import json
import os
from http.client import HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from time import perf_counter
from urllib.parse import urlsplit
from urllib.request import urlopen

from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest


REQUESTS = Counter(
    "lab3_http_requests_total",
    "Number of HTTP requests served by the application",
    ["method", "route", "status"],
)
DURATION = Histogram(
    "lab3_http_request_duration_seconds",
    "Time spent serving application HTTP requests",
    ["method", "route"],
)

ROUTES = {
    "gateway": {"/", "/catalog", "/orders"},
    "catalog": {"/catalog"},
    "orders": {"/orders"},
}


def serve_route(service, route):
    if route == "other":
        return 404, {"error": "route not found"}
    if route == "/":
        return 200, {"service": "gateway", "routes": ["/catalog", "/orders"]}
    if service == "catalog":
        return 200, {"products": [{"id": "book-01", "name": "DevOps handbook"}]}
    if service == "orders":
        return 200, {"orders": [{"id": "order-01", "product": "book-01"}]}

    backend = route[1:]
    upstream = os.getenv(f"{backend.upper()}_URL", f"http://{backend}:8080")
    try:
        with urlopen(f"{upstream}{route}", timeout=2) as response:
            return 200, json.load(response)
    except (HTTPException, OSError, ValueError):
        return 502, {"error": f"{backend} is unavailable"}


class Handler(BaseHTTPRequestHandler):
    def send_body(self, status, content_type, body):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/healthz":
            self.send_body(200, "text/plain; charset=utf-8", b"ok\n")
            return
        if path == "/metrics":
            self.send_body(200, CONTENT_TYPE_LATEST, generate_latest())
            return

        route = path if path in ROUTES[self.server.service] else "other"
        started = perf_counter()
        status, payload = serve_route(self.server.service, route)
        REQUESTS.labels("GET", route, str(status)).inc()
        DURATION.labels("GET", route).observe(perf_counter() - started)
        self.send_body(status, "application/json", json.dumps(payload).encode("utf-8"))


class ServiceServer(ThreadingHTTPServer):
    def __init__(self, address, service):
        self.service = service
        super().__init__(address, Handler)


if __name__ == "__main__":
    service = os.environ.get("SERVICE", "gateway")
    if service not in ROUTES:
        raise SystemExit(f"Unknown SERVICE: {service}")
    address = (os.getenv("HOST", "127.0.0.1"), int(os.getenv("PORT", "8080")))
    with ServiceServer(address, service) as server:
        server.serve_forever()
