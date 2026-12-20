"""Real client/HTTP round trips to a private, synthetic loopback router only."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import secrets
from threading import Thread
import unittest
from unittest.mock import patch

from support import module

IDLE = "# TYPE llamacpp:requests_processing gauge\nllamacpp:requests_processing 0\nllamacpp:requests_deferred 0\n"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def respond(self, result, status=200):
        raw = result.encode() if isinstance(result, str) else json.dumps(result).encode()
        self.send_response(status)
        if status == 302:
            self.send_header("Location", self.server.root + "/redirect")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        s = self.server
        s.history.append(self.path)
        if self.headers.get("Authorization") != "Bearer " + s.token:
            return self.respond({}, 401)
        if self.path == "/models":
            return self.respond({"data": s.cards}, s.status)
        if self.path == "/slots?model=sample&autoload=false":
            return self.respond(s.slots)
        if self.path == "/metrics?model=sample&autoload=false":
            return self.respond(s.metrics)
        self.respond({}, 404)

    def do_POST(self):
        s = self.server
        s.posts.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
        if self.headers.get("Authorization") != "Bearer " + s.token:
            return self.respond({}, 401)
        if s.release:
            s.cards[0]["status"]["value"] = "unloaded"
        self.respond({"success": s.success})


def card(model="sample", state="loaded"):
    return {"id": model, "status": {"value": state}}


class RouterTests(unittest.TestCase):
    def setUp(self):
        self.api = module("runtime")
        s = self.s = HTTPServer(("127.0.0.1", 0), Handler)
        s.root = f"http://127.0.0.1:{s.server_port}"
        s.token = secrets.token_urlsafe(24)
        s.slots, s.metrics, s.cards = [{"is_processing": False}], IDLE, [card()]
        s.posts, s.history, s.status = [], [], 200
        s.success = s.release = True
        worker = Thread(target=s.serve_forever, args=(0.01,), daemon=True)
        worker.start()
        self.addCleanup(s.server_close)
        self.addCleanup(worker.join, 1)
        self.addCleanup(s.shutdown)
        self.router = self.api.Router(lambda: (s.root, s.token))

    def test_authenticated_unload_and_confirmation(self):
        sample = self.router.inspect()
        self.assertEqual(sample.state, "idle")
        self.assertNotIn(self.s.token, repr(sample))
        self.assertEqual(self.router.release(sample, lambda send: send()), "unloaded")
        self.assertEqual(self.s.posts, [("/models/unload", {"model": "sample"})])
        self.assertGreaterEqual(self.s.history.count("/slots?model=sample&autoload=false"), 2)
        self.assertEqual(self.s.history[-1], "/models")
        self.assertEqual(self.router.inspect().state, "no resident")

    def test_nonidle_or_unknown_model_never_reaches_post(self):
        for cards in ([], [card(state="loading")], [card(), card("other")],
                      [card("../test")], [card("x?autoload=true")], [{}], [card(), card()]):
            self.s.cards = cards
            with self.subTest(cards=cards):
                self.assertNotEqual(self.router.inspect().state, "idle")
        self.assertFalse(self.s.posts)
        self.assertEqual(set(self.s.history), {"/models"})

    def test_busy_and_ambiguous_telemetry(self):
        for slots in ([], [{}], [{"is_processing": 0}], [{"is_processing": True}],
                      [{"is_processing": False}, {"is_processing": True}], {"error": 1}):
            self.s.slots = slots
            self.assertNotEqual(self.router.inspect().state, "idle")
        self.s.slots = [{"is_processing": False}]
        for metrics in ("", IDLE.replace("processing 0", "processing 1"),
                        IDLE.replace("deferred 0", "deferred 1"), IDLE.replace(" 0", " NaN"),
                        "llamacpp:requests_processing 0\n", IDLE + IDLE):
            self.s.metrics = metrics
            self.assertNotEqual(self.router.inspect().state, "idle")
        self.assertFalse(self.s.posts)

    def test_busy_recheck_and_cancel_at_commit(self):
        idle = self.router.inspect()
        self.s.slots = [{"is_processing": True}]
        self.assertNotEqual(self.router.release(idle, lambda send: send()), "unloaded")
        self.s.slots = [{"is_processing": False}]
        self.assertEqual(self.router.release(idle, lambda send: "cancelled"), "cancelled")
        self.assertFalse(self.s.posts)

    def test_no_redirect_retry_or_error_body_disclosure(self):
        self.s.status = 302
        self.assertNotEqual(self.router.inspect().state, "idle")
        self.assertEqual(self.s.history, ["/models"])
        self.s.status = 401
        self.assertNotEqual(self.router.inspect().state, "idle")
        self.assertFalse(self.s.posts)

    def test_requires_exact_owned_loopback_and_auth_before_connect(self):
        with patch("http.client.HTTPConnection.connect", side_effect=AssertionError) as connect:
            for ep in (None, (self.s.root, ""), (self.s.root, "x\r\n"),
                       ("http://localhost:1234", self.s.token), (self.s.root + "/v1", self.s.token),
                       ("http://127.0.0.1:82@host", self.s.token), ("http://[::1]:8888", self.s.token),
                       ("http://127.0.0.1:65536", self.s.token), ("http://192.0.2.2:3987", self.s.token)):
                self.assertNotEqual(self.api.Router(lambda: ep).inspect().state, "idle")
            connect.assert_not_called()

    def test_ownership_loss_prevents_post(self):
        idle = self.router.inspect()
        def lose_owner(send):
            self.s.root = ""
            return send()
        self.assertNotEqual(self.router.release(idle, lose_owner), "unloaded")
        self.assertFalse(self.s.posts)

    def test_acknowledgment_is_not_proof_of_eviction(self):
        self.s.release = False
        self.assertEqual(self.router.release(self.router.inspect(), lambda fn: fn()), "pending")
        self.assertEqual(len(self.s.posts), 1)

    def test_negative_acknowledgment_is_not_success(self):
        self.s.release = self.s.success = False
        self.assertNotEqual(self.router.release(self.router.inspect(), lambda fn: fn()), "unloaded")
        self.assertEqual(len(self.s.posts), 1)
