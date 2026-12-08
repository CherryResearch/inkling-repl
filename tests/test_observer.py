import io
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from inkling_repl.client import Client
from inkling_repl.input import InputLine, cells
from inkling_repl.observer import Observer, is_loopback
from inkling_repl.terminal import Terminal


class ObserverTests(unittest.TestCase):
    def setUp(self):
        self.output = io.StringIO()
        self.client = Client("http://127.0.0.1:18000")
        self.observer = Observer(
            self.client, lambda text, style=None: self.output.write(text)
        )

    def start(self, request_id="other", **source):
        self.observer.accept(
            {
                "type": "request.start",
                "request_id": request_id,
                "model": "test-model",
                "input": "New benign prompt",
                "source": {"label": "Float", "peer_ip": "127.0.0.1", **source},
            }
        )

    def ready(self):
        self.observer.accept({"type": "ready", "live_only": True})

    def test_requires_live_only_and_never_displays_unattached_chunks(self):
        self.start()
        self.observer.accept(
            {"type": "request.output", "request_id": "old", "text": "prior text"}
        )
        self.assertEqual(self.output.getvalue(), "")
        self.ready()
        self.observer.accept(
            {"type": "request.output", "request_id": "old", "text": "prior text"}
        )
        self.assertNotIn("prior text", self.output.getvalue())
        self.observer.accept({"type": "ready", "live_only": False})
        self.assertTrue(self.observer.stopped.is_set())

    def test_own_turns_and_duplicate_ready_or_completion_are_hidden(self):
        self.ready()
        self.ready()
        self.start("mine", client_id=self.client.client_id)
        self.observer.accept(
            {"type": "request.output", "request_id": "mine", "text": "own answer"}
        )
        self.observer.accept(
            {"type": "request.end", "request_id": "mine", "status": "completed"}
        )
        self.start()
        self.observer.accept(
            {
                "type": "request.reasoning",
                "request_id": "other",
                "text": "Published thought.",
            }
        )
        self.observer.accept(
            {"type": "request.output", "request_id": "other", "text": "Hello "}
        )
        self.observer.accept(
            {"type": "request.output", "request_id": "other", "text": "there."}
        )
        end = {"type": "request.end", "request_id": "other", "status": "completed"}
        self.observer.accept(end)
        self.observer.accept(end)
        self.start()
        output = self.output.getvalue()
        self.assertNotIn("own answer", output)
        self.assertEqual(output.count("Live watch ready"), 1)
        self.assertEqual(output.count("New benign prompt"), 1)
        self.assertEqual(output.count("completed]"), 1)
        self.assertIn("float @ 127.0.0.1", output)
        self.assertIn("Published thought.", output)
        self.assertIn("Hello there.", output)

    def test_cancel_error_and_disconnect_do_not_claim_completion(self):
        self.ready()
        for state in ("cancelled", "error"):
            self.start(state)
            self.observer.accept(
                {"type": "request.end", "request_id": state, "status": state}
            )
        self.start("interrupted")
        for _ in range(3):
            self.observer.accept({"type": "observer.state", "state": "disconnected"})
        output = self.output.getvalue()
        self.assertIn("cancelled]", output)
        self.assertIn("error]", output)
        self.assertNotIn("completed]", output)
        self.assertEqual(output.count("Live watch disconnected"), 1)
        self.assertEqual(self.observer.active, {})

    def test_tool_only_and_output_limit_endings_explain_missing_text(self):
        self.ready()
        for finish, label in (
            ("tool_calls", "tool call requested"),
            ("length", "output limit reached"),
        ):
            self.start(finish)
            self.observer.accept(
                {
                    "type": "request.end",
                    "request_id": finish,
                    "status": "completed",
                    "finish_reason": finish,
                }
            )
            self.assertIn(label, self.output.getvalue())
        self.assertNotIn("arguments", self.output.getvalue())

    def test_loopback_gate(self):
        for url in (
            "http://127.0.0.1:18000",
            "http://localhost:18000",
            "http://[::1]:18000",
        ):
            self.assertTrue(is_loopback(url))
        for url in (
            "http://192.168.1.2:18000",
            "https://example.com",
            "http://localhost.example.com",
        ):
            self.assertFalse(is_loopback(url))

    def test_own_stream_does_not_fill_live_display_queue(self):
        client_id = self.client.client_id

        def events(stopped, opened):
            yield {"type": "ready", "live_only": True}
            yield {
                "type": "request.start",
                "request_id": "own",
                "source": {"client_id": client_id},
            }
            for _ in range(1000):
                yield {
                    "type": "request.output",
                    "request_id": "own",
                    "text": "own chunk",
                }
            yield {"type": "request.end", "request_id": "own", "status": "completed"}
            self.observer.stopped.set()

        self.client.live_events = events
        self.observer._run()
        self.assertFalse(self.observer.lost)
        self.assertEqual(self.observer.events.qsize(), 1)

    def test_own_inference_headers_are_correlated_without_replay(self):
        with patch("urllib.request.urlopen") as opened:
            self.client.request(
                "/v1/chat/completions", {"messages": [], "stream": True}
            )
            request = opened.call_args.args[0]
            headers = {key.lower(): value for key, value in request.header_items()}
        self.assertEqual(headers["x-inkling-client-id"], self.client.client_id)
        self.assertEqual(headers["x-inkling-client"], "Inkling REPL")
        self.assertTrue(headers["x-inkling-request-id"])
        self.assertNotIn("last-event-id", headers)

    def test_transport_requests_live_only_without_replay_cursor(self):
        captured = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                captured.append((self.path, dict(self.headers)))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                self.wfile.write(
                    b'event: ready\ndata: {"live_only":true}\n\n: heartbeat\n\n'
                )

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            client = Client(f"http://127.0.0.1:{server.server_port}")
            self.assertEqual(
                list(client.live_events(threading.Event())),
                [{"type": "ready", "live_only": True}],
            )
            path, headers = captured[0]
            self.assertEqual(path, "/api/live/events")
            self.assertEqual(headers["X-Maya-Live-Observer"], "1")
            self.assertNotIn("Last-Event-Id", headers)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


class InputTests(unittest.TestCase):
    def test_editing_history_and_unicode_width(self):
        line = InputLine(["earlier"])
        for key in "hello":
            line.key(key)
        line.key("LEFT")
        line.key("\x08")
        line.key("p")
        self.assertEqual(line.key("\r"), "helpo")
        line.key("UP")
        self.assertEqual(line.text, "earlier")
        line.key("DOWN")
        self.assertEqual(line.text, "helpo")
        line.key("HOME")
        line.key("DELETE")
        self.assertEqual(line.text, "elpo")
        self.assertEqual(cells("a界🙂e\u0301"), 6)
        line.text, line.cursor = "abc界🙂def", 6
        visible, cursor = line.visible(6)
        self.assertLess(cells(visible), 6)
        self.assertLess(cursor, 6)

    def terminal(self):
        output = io.StringIO()
        terminal = Terminal(plain=True, output=output, input_stream=io.StringIO())
        terminal.enabled = terminal.pinned = True
        return terminal, output

    def test_live_output_and_header_refresh_preserve_draft(self):
        terminal, output = self.terminal()
        keys = iter(["h", "i", "LEFT", "!", "END", "\r"])

        class FakeKeys:
            def __enter__(self):
                return self

            def __exit__(self, *_):
                pass

            def get(self):
                return next(keys)

        wrote = False

        def poll():
            nonlocal wrote
            if terminal.prompt[1].text == "hi" and not wrote:
                terminal.write("\nexternal output\n")
                terminal.header(["model", "endpoint", "ready"])
                wrote = True

        with (
            patch("shutil.get_terminal_size", return_value=(100, 30)),
            patch("inkling_repl.terminal.Keys", FakeKeys),
        ):
            self.assertEqual(terminal.readline("you> ", poll, live=True), "h!i")
        self.assertTrue(wrote)
        self.assertIn("external output", output.getvalue())
        self.assertIn("you> h!i\n", output.getvalue())
        self.assertIn("\x1b[9;29r", output.getvalue())
        self.assertIn("\x1b[30;1H\x1b[2Kyou> hi", output.getvalue())
        self.assertIsNone(terminal.prompt)

    def test_plain_mode_keeps_conventional_input(self):
        terminal = Terminal(
            plain=True, output=io.StringIO(), input_stream=io.StringIO()
        )
        with (
            patch("builtins.input", return_value="unchanged") as normal,
            patch("inkling_repl.terminal.Keys") as keys,
        ):
            self.assertEqual(terminal.readline("you> ", live=True), "unchanged")
        normal.assert_called_once_with("you> ")
        keys.assert_not_called()

    def test_resize_during_draft_defers_activity_and_uses_valid_regions(self):
        terminal, output = self.terminal()
        line = InputLine()
        for char in "keep my draft":
            line.key(char)
        terminal.prompt = "you> ", line
        with patch("shutil.get_terminal_size", return_value=(45, 8)):
            terminal.header(["model"])
            terminal.write("new activity\n")
        self.assertFalse(terminal.pinned)
        self.assertIn("\x1b[1;7r", output.getvalue())
        self.assertNotIn("new activity", output.getvalue())
        self.assertEqual(terminal.prompt[1].text, "keep my draft")
        with patch("shutil.get_terminal_size", return_value=(45, 2)):
            terminal.header(["model"])
        self.assertNotIn("\x1b[9;2r", output.getvalue())
        with patch("shutil.get_terminal_size", return_value=(100, 30)):
            terminal.header(["model"])
        self.assertTrue(terminal.pinned)
        self.assertIn("\x1b[9;29r", output.getvalue())
        self.assertIn("new activity", output.getvalue())
        self.assertEqual(terminal.deferred, "")
        self.assertEqual(terminal.prompt[1].text, "keep my draft")

    def test_interrupted_editor_restores_body_region(self):
        terminal, output = self.terminal()
        with (
            patch("shutil.get_terminal_size", return_value=(100, 30)),
            patch("inkling_repl.terminal.Keys") as keys,
        ):
            keys.return_value.__enter__.return_value.get.return_value = "\x03"
            with self.assertRaises(KeyboardInterrupt):
                terminal.readline("you> ", live=True)
        self.assertIsNone(terminal.prompt)
        self.assertTrue(output.getvalue().endswith("\x1b[9;30r\x1b8"))


if __name__ == "__main__":
    unittest.main()
