import io
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from inkling_repl.client import TINKER_URL, Client, ClientError, Settings
from inkling_repl.cli import Repl, main, set_parameter
from inkling_repl.terminal import Terminal, safe_text


class TinkerTests(unittest.TestCase):
    def test_hosted_check_uses_tinker_key_and_only_the_inventory(self):
        environment = {
            "TINKER_API_KEY": "test-credential",
            "INKLING_API_KEY": "other-credential",
            "INKLING_URL": "https://example.invalid",
        }
        output = io.StringIO()
        with (
            patch.dict("os.environ", environment),
            patch("socket.getaddrinfo", return_value=[]),
            patch(
                "urllib.request.urlopen", return_value=io.BytesIO(b'{"data":[]}')
            ) as opened,
            patch("sys.stdout", output),
        ):
            self.assertEqual(main(["--tinker", "--check"]), 0)
        opened.assert_called_once()
        request = opened.call_args.args[0]
        self.assertEqual(request.full_url, TINKER_URL + "/v1/models")
        self.assertEqual(request.get_header("Authorization"), "Bearer test-credential")
        self.assertNotIn("Authorization", request.headers)
        self.assertIn("Inkling-REPL/", request.get_header("User-agent"))
        self.assertIn("Server: API reachable", output.getvalue())
        self.assertIn("thinkingmachines/Inkling-2-Mini", output.getvalue())
        self.assertNotIn("test-credential", output.getvalue())

    def test_hosted_chat_skips_maya_controls_and_polling(self):
        client = Client(TINKER_URL + "/v1")
        output = io.StringIO()
        terminal = Terminal(plain=True, output=output, input_stream=io.StringIO())
        with patch("socket.getaddrinfo", return_value=[]):
            repl = Repl(client, terminal, Settings("test-model"))
        with (
            patch.object(client, "get_json", return_value={"data": []}) as fetch,
            patch.object(
                terminal, "readline", side_effect=["/load", "/context 32768", "/quit"]
            ),
        ):
            self.assertEqual(repl.run(), 0)
        fetch.assert_called_once_with("/v1/models")
        self.assertIsNone(repl.worker)
        self.assertIn("requires a Maya server", output.getvalue())

    def test_no_access_is_reported_and_no_key_goes_to_a_custom_url(self):
        output = io.StringIO()
        with (
            patch.dict("os.environ", {"TINKER_API_KEY": "test-credential"}, clear=True),
            patch("socket.getaddrinfo", return_value=[]),
            patch("sys.stdout", output),
            patch.object(Client, "get_json", side_effect=ClientError("Denied")),
        ):
            self.assertEqual(main(["--tinker", "--check"]), 1)
            self.assertIn("Denied", output.getvalue())
            with patch.object(Repl, "run", autospec=True, return_value=0) as call:
                main(["--url", "https://example.invalid"])
                self.assertIsNone(call.call_args.args[0].client.api_key)


class Handler(BaseHTTPRequestHandler):
    packets = []
    requests = []
    post_status = 200
    context = {"context": 32768, "min": 4096, "max": 65536, "reload": None}
    shared_defaults = {}
    inventory = []
    missing_endpoints = set()

    def log_message(self, *args):
        pass

    def send_json(self, value, status=200):
        body = json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.requests.append(("GET", self.path, None))
        values = {
            "/health": {
                "status": "ok",
                "model": "inkling-test",
                "unloaded": False,
                "max_context": 32768,
                "defaults": {"temperature": 0.8, "reasoning_effort": "high"},
            },
            "/api/context": self.context,
            "/v1/status": {
                "service": "maya",
                "machine": {
                    "gpu": {
                        "name": "Synthetic GPU",
                        "used_mib": 1234,
                        "total_mib": 9999,
                    },
                    "ram": {"used_gib": 4.5},
                },
            },
            "/settings": {"defaults": self.shared_defaults},
            "/v1/models": {"data": self.inventory},
        }
        (
            self.send_json(values[self.path])
            if self.path in values and self.path not in self.missing_endpoints
            else self.send_json({}, 404)
        )

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.requests.append(("POST", self.path, body))
        if self.post_status != 200:
            self.send_json(
                {"error": {"message": "synthetic request rejected"}}, self.post_status
            )
            return
        if self.path != "/v1/chat/completions":
            self.send_json({"status": "accepted"}, 202)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for packet in self.packets:
            text = packet if isinstance(packet, str) else json.dumps(packet)
            self.wfile.write(("data: " + text + "\r\n\r\n").encode())
        self.wfile.flush()


class HttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.url = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()

    def setUp(self):
        Handler.requests = []
        Handler.post_status = 200
        Handler.context = {"context": 32768, "min": 4096, "max": 65536, "reload": None}
        Handler.shared_defaults = {}
        Handler.inventory = [{"id": "inkling-test", "status": {"value": "loaded"}}]
        Handler.missing_endpoints = set()
        Handler.packets = [
            {
                "model": "inkling-test",
                "choices": [{"delta": {"reasoning_content": "Thinking."}}],
            },
            {"choices": [{"delta": {"content": "Hello."}}]},
            {"choices": [{"delta": {}, "finish_reason": "stop"}]},
            "[DONE]",
        ]
        self.client = Client(self.url + "/v1/")

    def make_repl(self):
        output = io.StringIO()
        terminal = Terminal(plain=True, output=output, input_stream=io.StringIO())
        repl = Repl(self.client, terminal, Settings(model="inkling-test"))
        return repl, output

    def test_metadata_uses_only_nonconversation_endpoints(self):
        data = self.client.metadata()
        self.assertEqual(data["machine"]["gpu"]["used_mib"], 1234)
        self.assertEqual(data["context"]["context"], 32768)
        self.assertEqual(
            [r[1] for r in Handler.requests],
            ["/health", "/api/context", "/v1/status", "/settings", "/v1/models"],
        )

    def test_auto_settings_reflect_shared_defaults_without_freezing_requests(self):
        Handler.shared_defaults = {
            "temperature": 0.7,
            "reasoning_effort": "low",
            "max_tokens": 2048,
        }
        repl, _ = self.make_repl()
        repl.refresh()
        repl.select_server_model()
        header = "\n".join(repl.lines())
        self.assertIn("temp=auto:0.7", header)
        self.assertIn("think=auto:low", header)
        self.assertIn("output=auto:2048", header)
        self.assertIn("System RAM 4.5/unknown", header)
        self.assertIn("VRAM 1234/9999 MiB", repl.lines()[6])
        self.assertLessEqual(len(repl.lines()[6]), 79)
        self.assertLessEqual(len(repl.lines()[3]), 79)
        self.assertEqual(
            repl.settings.payload([]),
            {"model": "inkling-test", "messages": [], "stream": True},
        )
        Handler.shared_defaults["temperature"] = 0.4
        repl.refresh()
        self.assertIn("temp=auto:0.4", "\n".join(repl.lines()))
        set_parameter(repl.settings, "/temperature", "0.9")
        repl.refresh()
        self.assertEqual(repl.settings.payload([])["temperature"], 0.9)

    def test_missing_shared_settings_reports_unknown_instead_of_recommendation(self):
        Handler.missing_endpoints = {"/settings"}
        repl, _ = self.make_repl()
        repl.refresh()
        self.assertIn("temp=auto:?", "\n".join(repl.lines()))

    def test_dead_engine_does_not_inherit_health_ok_readiness(self):
        repl, _ = self.make_repl()
        repl.status = "ready"
        Handler.inventory = []
        repl.refresh()
        self.assertEqual(repl.metadata["health"]["status"], "ok")
        self.assertEqual(repl.metadata["model_state"], "not loaded")
        self.assertEqual(repl.status, "waiting for server")
        self.assertIn("Server: not loaded", "\n".join(repl.lines()))

    def test_inventory_lifecycle_is_required_for_ready_and_tracks_unload(self):
        repl, _ = self.make_repl()
        repl.refresh()
        self.assertEqual(repl.server_state(), "ready")
        Handler.inventory[0]["status"]["value"] = "unloaded"
        repl.refresh()
        self.assertEqual(repl.server_state(), "unloaded")
        Handler.inventory = [{"id": "inkling-test", "object": "model"}]
        repl.refresh()
        self.assertEqual(repl.server_state(), "unknown")
        self.assertEqual(repl.idle_status(), "waiting for server")
        Handler.missing_endpoints = {"/v1/models"}
        repl.refresh()
        self.assertEqual(repl.server_state(), "unknown")

    def test_streams_reasoning_and_answer_and_requested_parameters(self):
        settings = Settings("inkling-test", 0.7, "high", 42)
        events = list(
            self.client.stream([{"role": "user", "content": "hello"}], settings)
        )
        self.assertIn({"reasoning": "Thinking."}, events)
        self.assertIn({"text": "Hello."}, events)
        self.assertIn({"finish": "stop"}, events)
        payload = Handler.requests[0][2]
        self.assertEqual(payload["max_tokens"], 42)
        self.assertEqual(payload["temperature"], 0.7)
        self.assertEqual(payload["reasoning_effort"], "high")

    def test_default_request_omits_unrequested_settings(self):
        self.assertEqual(Settings().payload([]), {"messages": [], "stream": True})

    def test_http_error_preserves_server_detail(self):
        Handler.post_status = 409
        with self.assertRaisesRegex(
            ClientError, "HTTP 409: synthetic request rejected"
        ):
            list(self.client.stream([], Settings()))

    def test_stream_error_and_malformed_packet_are_visible(self):
        for packet, message in [
            ({"error": {"message": "out of memory"}}, "out of memory"),
            ("not json", "Malformed SSE JSON"),
        ]:
            with self.subTest(packet=packet):
                Handler.packets = [packet]
                with self.assertRaisesRegex(ClientError, message):
                    list(self.client.stream([], Settings()))

    def test_premature_eof_is_not_success(self):
        Handler.packets = [{"choices": [{"delta": {"content": "partial"}}]}]
        with self.assertRaisesRegex(ClientError, "before the response completed"):
            list(self.client.stream([], Settings()))

    def test_tool_calls_are_never_executed(self):
        Handler.packets = [
            {"choices": [{"delta": {"tool_calls": [{"name": "delete"}]}}]}
        ]
        with self.assertRaisesRegex(ClientError, "does not execute tools"):
            list(self.client.stream([], Settings()))

    def test_repl_only_retains_completed_visible_answer(self):
        repl, output = self.make_repl()
        repl.generate("hello")
        self.assertEqual(len(repl.messages), 2)
        self.assertEqual(repl.messages[-1]["content"], "Hello.")
        Handler.packets = [{"choices": [{"delta": {"content": "partial"}}]}]
        repl.generate("second turn")
        self.assertEqual(len(repl.messages), 2)
        self.assertIn("partial", output.getvalue())
        self.assertIn("not added", output.getvalue())
        self.assertEqual(repl.status, "error")

    def test_shared_mutations_default_no(self):
        repl, output = self.make_repl()
        for command, value in [("/load", ""), ("/unload", ""), ("/context", "16384")]:
            with patch("builtins.input", return_value=""):
                repl.server_command(command, value)
        self.assertFalse(any(r[0] == "POST" for r in Handler.requests))
        self.assertIn("every connected client", output.getvalue())

    def test_confirmed_model_mutations_use_current_server_model(self):
        repl, _ = self.make_repl()
        repl.settings.model = "another-requested-model"
        with patch("builtins.input", return_value="yes"):
            repl.server_command("/unload", "")
            repl.server_command("/load", "")
        posts = [r for r in Handler.requests if r[0] == "POST"]
        self.assertEqual(
            posts,
            [
                ("POST", "/models/unload", {"model": "inkling-test"}),
                ("POST", "/models/load", {"model": "inkling-test"}),
            ],
        )

    def test_context_reload_reports_actual_reverted_size(self):
        repl, _ = self.make_repl()
        with patch("builtins.input", return_value="y"):
            repl.server_command("/context", "16,384")
        self.assertIn(
            ("POST", "/api/context", {"max_context": 16384}), Handler.requests
        )
        Handler.context["reload"] = {
            "to": 16384,
            "state": "failed",
            "error": "could not load",
        }
        repl.refresh()
        self.assertEqual(repl.status, "context change failed")
        self.assertIn("Context: 32768", "\n".join(repl.lines()))
        self.assertIn("could not load", "\n".join(repl.lines()))

    def test_context_bounds_rejected_before_confirmation_or_mutation(self):
        repl, _ = self.make_repl()
        with patch("builtins.input") as prompt:
            with self.assertRaises(ValueError):
                repl.server_command("/context", "999999")
        prompt.assert_not_called()
        self.assertFalse(any(r[0] == "POST" for r in Handler.requests))

    def test_cancel_returns_prompt_without_adding_partial_turn(self):
        repl, output = self.make_repl()
        closed = threading.Event()

        class SlowClient:
            url = "http://127.0.0.1:18000"

            def stream(self, history, settings, opened, cancelled):
                class Response:
                    def close(self):
                        closed.set()

                opened(Response())
                cancelled.wait(2)
                return
                yield  # This fake transport has no tokens before cancellation.

        repl.client = SlowClient()
        with patch("inkling_repl.cli.queue.Queue.get", side_effect=KeyboardInterrupt):
            repl.generate("cancel me")
        self.assertTrue(closed.wait(1))
        self.assertEqual(repl.messages, [])
        self.assertEqual(repl.status, "cancelled")
        self.assertIn("Cancelled", output.getvalue())


class TerminalTests(unittest.TestCase):
    def test_untrusted_terminal_sequences_are_removed(self):
        value = "hello\x1b[2Jworld\x1b]52;c;payload\x07\x1b[31m!\x00\x9b\r\n"
        self.assertEqual(safe_text(value), "helloworld!\n")

    def test_plain_output_contains_no_escapes(self):
        output = io.StringIO()
        with Terminal(
            plain=True, output=output, input_stream=io.StringIO()
        ) as terminal:
            terminal.header(["status"], announce=True)
            terminal.write("answer\x1b[2J")
        self.assertNotIn("\x1b", output.getvalue())

    def test_fixed_header_resize_and_cleanup(self):
        output = io.StringIO()
        terminal = Terminal(plain=True, output=output, input_stream=io.StringIO())
        terminal.enabled = True
        with patch("shutil.get_terminal_size", return_value=(100, 30)):
            terminal.header(["status"])
        self.assertIn("\x1b[9;30r", output.getvalue())
        with patch("shutil.get_terminal_size", return_value=(100, 40)):
            terminal.header(["new status"])
        self.assertIn("\x1b[9;40r", output.getvalue())
        terminal.close()
        self.assertTrue(output.getvalue().endswith("\x1b[r\x1b[0m\x1b[?25h\n"))
        before = output.getvalue()
        terminal.header(["late worker"])
        self.assertEqual(output.getvalue(), before)

    def test_narrow_terminal_falls_back(self):
        output = io.StringIO()
        terminal = Terminal(plain=True, output=output, input_stream=io.StringIO())
        terminal.enabled = True
        with patch("shutil.get_terminal_size", return_value=(45, 20)):
            terminal.header(["status"], announce=True)
        self.assertFalse(terminal.pinned)
        self.assertNotIn("\x1b", output.getvalue())

    def test_idle_refresh_batches_changes_without_resetting_margins(self):
        class Output(io.StringIO):
            def __init__(self):
                super().__init__()
                self.writes = []

            def write(self, text):
                self.writes.append(text)
                return super().write(text)

        output = Output()
        terminal = Terminal(plain=True, output=output, input_stream=io.StringIO())
        terminal.enabled = True
        with patch("shutil.get_terminal_size", return_value=(100, 30)):
            terminal.header(["model", "ready"])
            self.assertEqual(len(output.writes), 1)
            terminal.header(["model", "ready"])
            self.assertEqual(len(output.writes), 1)
            terminal.header(["model", "generating"])
        self.assertEqual(len(output.writes), 2)
        refresh = output.writes[-1]
        self.assertEqual(refresh, "\x1b7\x1b[2;1H\x1b[2Kgenerating\x1b8")

    def test_prompt_boundary_can_restore_header_after_console_input_scroll(self):
        output = io.StringIO()
        terminal = Terminal(plain=True, output=output, input_stream=io.StringIO())
        terminal.enabled = True
        lines = [
            "Inkling REPL",
            "Endpoint",
            "Ready",
            "Parameters",
            "Model",
            "GPU",
            "RAM",
            "Commands",
        ]
        with patch("shutil.get_terminal_size", return_value=(100, 30)):
            terminal.header(lines)
            output.seek(0)
            output.truncate()
            terminal.header(lines, force=True)
        restored = output.getvalue()
        for row, line in enumerate(lines, 1):
            self.assertIn(f"\x1b[{row};1H\x1b[2K{line}", restored)
        self.assertNotIn("\x1b[9;30r", restored)
        self.assertTrue(restored.startswith("\x1b7"))
        self.assertTrue(restored.endswith("\x1b8"))

    def test_no_color_preserves_colorless_fixed_header(self):
        class Tty(io.StringIO):
            def isatty(self):
                return True

        with (
            patch.dict("os.environ", {"NO_COLOR": "", "TERM": "xterm"}),
            patch("os.name", "posix"),
        ):
            terminal = Terminal(output=Tty(), input_stream=Tty())
        self.assertTrue(terminal.enabled)
        self.assertFalse(terminal.color)

    def test_header_colors_are_bright_and_reset_before_chat(self):
        output = io.StringIO()
        terminal = Terminal(plain=True, output=output, input_stream=io.StringIO())
        terminal.enabled = terminal.color = True
        terminal.theme = "dark"
        with patch("shutil.get_terminal_size", return_value=(100, 30)):
            terminal.header(["Inkling REPL", "Endpoint", "Client: error"])
        self.assertIn("\x1b[1;96mInkling REPL\x1b[0m", output.getvalue())
        self.assertIn("\x1b[1;91mClient: error\x1b[0m", output.getvalue())
        self.assertIn("\x1b[0m\x1b8", output.getvalue())

    def test_parameter_validation_preserves_previous_value(self):
        settings = Settings(temperature=0.5)
        with self.assertRaises(ValueError):
            set_parameter(settings, "/temperature", "nan")
        self.assertEqual(settings.temperature, 0.5)
        set_parameter(settings, "/think", "0.83")
        self.assertEqual(settings.thinking, 0.83)
        set_parameter(settings, "/think", "auto")
        self.assertIsNone(settings.thinking)


if __name__ == "__main__":
    unittest.main()
