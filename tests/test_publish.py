from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import unittest

from axo_fleet import publish

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = json.loads((ROOT / "server/fixtures/snapshots.json").read_text())
BASE = FIXTURES["base"]


class Server(BaseHTTPRequestHandler):
    answer = 200, {"message": "stored"}, {}
    seen: list = []

    def do_PUT(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.seen.append((self.path, dict(self.headers), json.loads(body)))
        status, value, headers = self.answer
        self.send_response(status)
        for name, text in headers.items():
            self.send_header(name, text)
        self.end_headers()
        self.wfile.write(json.dumps(value).encode())

    def do_GET(self):
        self.seen.append((self.path, dict(self.headers), None))
        self.send_response(200)
        self.end_headers()

    def log_message(self, *_):
        pass


class FormatTests(unittest.TestCase):
    """The server runs the same fixtures."""

    def test_valid(self):
        self.assertEqual(publish.check(BASE), BASE)
        for name, change in FIXTURES["valid"].items():
            with self.subTest(name):
                publish.check(BASE | change)

    def test_invalid(self):
        for name, change in FIXTURES["invalid"].items():
            with self.subTest(name), self.assertRaises(ValueError):
                publish.check(BASE | change)


class SendTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.file = Path(temp.name) / "credentials.json"
        self.write('{"client_id": "writer.access", "client_secret": "example-value"}')
        Server.seen = []
        Server.answer = 200, {"message": "stored"}, {}
        server = HTTPServer(("127.0.0.1", 0), Server)
        self.url = f"http://127.0.0.1:{server.server_port}/snapshot"
        thread = Thread(target=server.serve_forever)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)

    def write(self, text, mode=0o600):
        self.file.write_text(text)
        os.chmod(self.file, mode)

    def run_cli(self, *args, text=None):
        done = subprocess.run([sys.executable, "-m", "axo_fleet", "publish", *args], cwd=ROOT, text=True,
                              input=json.dumps(BASE) if text is None else text, capture_output=True, timeout=30)
        self.assertNotIn("example-value", done.stdout + done.stderr)
        return done.returncode, json.loads(done.stdout)

    def send(self, **options):
        return self.run_cli("--url", self.url, "--credentials", str(self.file), **options)

    def test_sends_snapshot_with_service_token(self):
        self.assertEqual(self.send(), (0, {"fleet": "demo", "taken_at": BASE["taken_at"], "sent": True}))
        (path, headers, body), = Server.seen
        self.assertEqual((path, body), ("/snapshot", BASE))
        self.assertEqual(headers["Cf-Access-Client-Id"], "writer.access")
        self.assertEqual(headers["Cf-Access-Client-Secret"], "example-value")

    def test_check_sends_nothing(self):
        self.assertEqual(self.run_cli("--check")[1]["sent"], False)
        self.assertEqual(Server.seen, [])

    def test_empty_reader_output_sends_nothing(self):
        self.assertEqual(self.send(text="")[0], 2)
        self.assertEqual(Server.seen, [])

    def test_refusal_fails(self):
        Server.answer = 409, {"message": "a newer snapshot is already stored"}, {}
        code, report = self.send()
        self.assertEqual((code, report["error"]), (2, "status server refused the snapshot (HTTP 409)"))

    def test_sign_in_redirect_is_a_failure_and_is_not_followed(self):
        Server.answer = 302, {}, {"Location": "/sign-in"}
        self.assertEqual(self.send()[0], 2)
        self.assertEqual([path for path, *_ in Server.seen], ["/snapshot"])

    def test_sign_in_page_is_not_success(self):
        Server.answer = 200, {"message": "sign in"}, {}
        self.assertEqual(self.send()[0], 2)

    def test_credentials_must_be_private_and_are_never_printed(self):
        self.write(self.file.read_text(), mode=0o644)
        self.assertEqual(self.send()[0], 2)
        self.write('{"client_id": "writer.access", "example-value": "example-value", "example-value": 1}')
        self.assertEqual(self.send()[0], 2)
        self.assertEqual(Server.seen, [])

    def test_plain_http_is_refused(self):
        with self.assertRaisesRegex(ValueError, "https"):
            publish.send("http://fleet.example.com/snapshot", BASE, {})


if __name__ == "__main__":
    unittest.main()
