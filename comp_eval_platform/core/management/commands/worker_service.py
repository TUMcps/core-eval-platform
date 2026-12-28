"""Run the remote Docker worker service."""
from dataclasses import asdict, is_dataclass
import hmac
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from comp_eval_platform.compute import remote_docker_service as service
from comp_eval_platform.compute.base import ProvisionPending


def _json_default(value):
    """
    Custom JSON serializer for objects not serializable by default json code.
    Specifically handles Python 'dataclass' instances by converting them 
    into standard dictionaries using asdict(), otherwise raises a TypeError.
    """
    if is_dataclass(value):
        return asdict(value)
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


class _Handler(BaseHTTPRequestHandler):
    """
    Lightweight HTTP request handler that routes API calls to the underlying
    remote_docker_service functions. Acts as the bridge between the network
    and the local Docker daemon.

    Every endpoint except /health needs `Authorization: Bearer <token>` when the service
    runs with a token (see `token`): the service starts containers on this machine.
    """

    #: The shared secret the callers must send, or "" when the service runs with --no-auth.
    token = ""

    def _authorized(self) -> bool:
        """True if no token is required, or the request carries the right one."""
        if not self.token:
            return True
        header = self.headers.get("Authorization", "")
        scheme, _, given = header.partition(" ")
        if scheme.lower() != "bearer":
            return False
        # Constant-time comparison, so the response time does not reveal the token.
        return hmac.compare_digest(given.strip().encode("utf-8"), self.token.encode("utf-8"))

    #: Most request body bytes read and thrown away before answering a refused request.
    MAX_DISCARD = 1_000_000

    def _discard_body(self):
        """
        Read (up to MAX_DISCARD bytes of) the request body without using it.

        If a response is sent and the connection closed while the client's body is still
        unread, the operating system resets the connection, and the client sees a dropped
        connection instead of the 401.
        """
        try:
            remaining = min(int(self.headers.get("Content-Length", "0") or 0), self.MAX_DISCARD)
        except ValueError:
            return
        while remaining > 0:
            chunk = self.rfile.read(min(remaining, 65536))
            if not chunk:
                return
            remaining -= len(chunk)

    def _deny(self):
        """Answer a request without (the right) token."""
        self._discard_body()
        self._send(401, {"detail": "unauthorized"})

    def _send(self, status: int, payload: dict):
        """Helper method to format and send a JSON HTTP response."""
        body = json.dumps(payload, default=_json_default).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict:
        """Helper method to read and parse the incoming JSON request body."""
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length <= 0:
            return {}
        return json.loads(self.rfile.read(length).decode("utf-8") or "{}")

    def log_message(self, *_args):
        """Suppress default standard output logging for every HTTP request to keep console logs clean."""
        return

    def do_GET(self):
        """Handle incoming GET requests (read-only operations)."""
        parsed = urlparse(self.path)
        
        # Simple health check endpoint to verify the service is running
        if parsed.path == "/health":
            self._send(200, {"ok": True})
            return
            
        if not self._authorized():
            self._deny()
            return

        # Fetch the list of running nodes associated with a specific service ID
        if parsed.path == "/nodes":
            query = parse_qs(parsed.query)
            # Fetch the list of running nodes associated with a specific service ID,
            # extract the target node, and serialize its details into a dictionary format for the API response.
            nodes = service.list_nodes(service_id=query.get("service_id", [""])[0])
            self._send(200, {"nodes": [n.to_dict() for n in nodes]})
            return
            
        # Fallback for undefined endpoints
        self._send(404, {"detail": "not found"})

    def do_POST(self):
        """Handle incoming POST requests (state-changing operations)."""
        parsed = urlparse(self.path)
        if not self._authorized():
            self._deny()
            return
        data = self._read_json()

        # Start a new worker container
        if parsed.path == "/provision":
            # Handle the '/provision' endpoint to start a new worker container
            # using the parameters provided in the request body (service ID, node type, image, key, and eni),
            # then serialize and return the resulting container details as a dictionary.
            try:
                result = service.provision(
                    service_id=data.get("service_id", ""),
                    node_type=data.get("node_type", "local"),
                    image=data.get("image", ""),
                    authorized_key=data.get("authorized_key", ""),
                    eni=data.get("eni")
                )
            except ProvisionPending as exc:
                self._send(202, {"pending": str(exc)})
                return
            except Exception as exc:
                # The caller shows this to the submitter; without it they only see a dropped connection.
                self._send(500, {"detail": str(exc)})
                return
            self._send(200, result.to_dict())
            return
            
        # Stop and remove a specific worker container
        if parsed.path == "/terminate":
            service.terminate(data.get("container_id", ""))
            self._send(200, {"ok": True})
            return
            
        # Garbage collect untracked containers for a given service ID
        if parsed.path == "/reap":
            service.reap_untracked(
                service_id=data.get("service_id", ""), 
                tracked_ids=data.get("tracked_ids") or []
            )
            self._send(200, {"ok": True})
            return
            
        # Fallback for undefined endpoints
        self._send(404, {"detail": "not found"})


class Command(BaseCommand):
    """
    Django management command to start the standalone remote Docker worker service.
    Usage: python manage.py <command_name> [--host 0.0.0.0] [--port 9001]
    """
    help = "Run the remote Docker worker service."

    def add_arguments(self, parser):
        """Define command-line arguments for host and port configuration."""
        parser.add_argument("--host", default="0.0.0.0")
        parser.add_argument("--port", default=9001, type=int)
        parser.add_argument(
            "--no-auth", action="store_true",
            help="Run without a WORKER_TOKEN. Only for a local development machine: anyone who can "
                 "reach the port can start containers on this host.",
        )

    def handle(self, *args, **options):
        """Initialize and start the multithreaded HTTP server."""
        token = settings.WORKER_TOKEN
        if not token and not options["no_auth"]:
            raise CommandError(
                "WORKER_TOKEN is not set. The worker service starts containers on this machine, so it "
                "only runs with a token: set WORKER_TOKEN (e.g. `openssl rand -hex 32`) here and on the "
                "website that uses this worker. For local development only, pass --no-auth."
            )
        if token and options["no_auth"]:
            raise CommandError("WORKER_TOKEN is set; remove it or do not pass --no-auth.")
        _Handler.token = token
        # Use ThreadingHTTPServer so the service can handle multiple requests concurrently
        server = ThreadingHTTPServer((options["host"], options["port"]), _Handler)
        self.stdout.write(self.style.SUCCESS(
            f"Worker service listening on {options['host']}:{options['port']}"
            + ("" if token else " WITHOUT authentication (--no-auth)")
        ))
        server.serve_forever()