import io
import os
import unittest
from unittest.mock import patch

from inkling_repl.cli import Repl
from inkling_repl.client import Client, Settings
from inkling_repl.observer import Observer
from inkling_repl.terminal import Terminal, safe_text


class StylingTests(unittest.TestCase):
    def terminal(self, theme="dark", depth=24):
        output = io.StringIO()
        terminal = Terminal(plain=True, output=output, input_stream=io.StringIO())
        terminal.color = True
        terminal.theme = theme
        terminal.color_depth = depth
        return terminal, output

    def test_multiline_reasoning_and_answers_reset_each_fragment(self):
        terminal, output = self.terminal()
        terminal.write("First line\nSecond line", style="reasoning")
        terminal.write("Answer", style="answer")
        self.assertIn(
            "\x1b[38;2;155;201;255mFirst line\nSecond line\x1b[0m", output.getvalue()
        )
        self.assertIn("\x1b[1;38;2;243;246;251mAnswer\x1b[0m", output.getvalue())
        self.assertTrue(output.getvalue().endswith("\x1b[0m"))

    def test_model_controls_cannot_become_styles(self):
        terminal, output = self.terminal()
        terminal.write(
            "safe\x1b[2J\x1b]52;c;secret\x07\u202eevil\u2069\u200d", style="reasoning"
        )
        value = output.getvalue()
        self.assertNotIn("\x1b[2J", value)
        self.assertNotIn("secret", value)
        self.assertNotIn("\u202e", value)
        self.assertNotIn("\u2069", value)
        self.assertIn("\u200d", value)
        self.assertEqual(safe_text(value), "safeevil\u200d")

    def test_no_color_plain_and_redirected_outputs_add_no_style_escapes(self):
        class Tty(io.StringIO):
            def isatty(self):
                return True

        for mode in ("plain", "redirected", "no_color"):
            with (
                self.subTest(mode=mode),
                patch.dict(
                    os.environ,
                    {"TERM": "xterm-256color", "INKLING_THEME": "dark"},
                    clear=True,
                ),
                patch("os.name", "posix"),
            ):
                if mode == "no_color":
                    os.environ["NO_COLOR"] = ""
                output = io.StringIO() if mode == "redirected" else Tty()
                terminal = Terminal(
                    plain=mode == "plain", output=output, input_stream=Tty()
                )
                terminal.write("reasoning\nanswer", style="reasoning")
                self.assertEqual(output.getvalue(), "reasoning\nanswer")

    def test_light_and_indexed_palettes_and_native_fallback(self):
        terminal, _ = self.terminal(theme="light")
        self.assertIn("38;2;36;90;140", terminal.styled("reason", "reasoning"))
        self.assertIn("38;2;32;100;58", terminal.styled("id", "id"))
        terminal.color_depth = 256
        self.assertIn("38;5;25", terminal.styled("reason", "reasoning"))
        terminal.theme = "native"
        self.assertEqual(terminal.styled("reason", "reasoning"), "reason")
        self.assertEqual(terminal.styled("done", "muted"), "done")
        self.assertEqual(terminal.styled("answer", "answer"), "\x1b[1manswer\x1b[0m")

    def test_background_inference_is_conservative_and_override_wins(self):
        for background, expected in (
            ("0", "dark"),
            ("15", "light"),
            ("7", "native"),
            ("8", "native"),
            ("", "native"),
        ):
            with patch.dict(os.environ, {"COLORFGBG": "15;" + background}, clear=True):
                terminal = Terminal(
                    plain=True, output=io.StringIO(), input_stream=io.StringIO()
                )
                self.assertEqual(terminal.theme, expected)
        with patch.dict(
            os.environ, {"INKLING_THEME": "light", "COLORFGBG": "15;0"}, clear=True
        ):
            self.assertEqual(Terminal(plain=True).theme, "light")

    def test_conventional_prompt_keeps_plain_text_for_line_editor(self):
        terminal, _ = self.terminal()
        with patch("builtins.input", return_value="draft") as prompt:
            self.assertEqual(terminal.readline("you> ", live=False), "draft")
        prompt.assert_called_once_with("you> ")

    def test_external_stream_styles_ids_and_only_canonical_float_label(self):
        terminal, output = self.terminal()
        observer = Observer(Client("http://127.0.0.1:18000"), terminal.write)
        observer.accept({"type": "ready", "live_only": True})
        request_id = "live-123456789abcdef0"
        observer.accept(
            {
                "type": "request.start",
                "request_id": request_id,
                "input": "A new prompt",
                "model": "test",
                "source": {"label": "Float", "peer_ip": "127.0.0.1"},
            }
        )
        observer.accept(
            {
                "type": "request.reasoning",
                "request_id": request_id,
                "text": "Published reasoning",
            }
        )
        observer.accept(
            {"type": "request.output", "request_id": request_id, "text": "Final answer"}
        )
        observer.accept(
            {"type": "request.end", "request_id": request_id, "status": "completed"}
        )
        value = output.getvalue()
        self.assertIn("\x1b[38;2;184;230;184m#9abcdef0\x1b[0m", value)
        self.assertIn("\x1b[38;2;155;201;255mPublished reasoning\x1b[0m", value)
        self.assertIn("\x1b[1;38;2;243;246;251mFinal answer\x1b[0m", value)
        self.assertIn("float @ 127.0.0.1", safe_text(value))
        self.assertIn(request_id, observer.seen)
        observer.accept(
            {
                "type": "request.start",
                "request_id": "next",
                "input": "Other prompt",
                "source": {"label": "My Float"},
            }
        )
        self.assertIn("My Float", safe_text(output.getvalue()))

    def test_own_stream_uses_same_reasoning_and_answer_palette_without_watch(self):
        terminal, output = self.terminal()
        client = Client("http://127.0.0.1:18000")

        def stream(*args):
            yield {"reasoning": "Own published reasoning."}
            yield {"text": "Own answer."}
            yield {"finish": "stop"}

        client.stream = stream
        repl = Repl(client, terminal, Settings(model="test"), watch=False)
        repl.generate("Own prompt")
        self.assertIn(
            "\x1b[38;2;155;201;255mOwn published reasoning.\x1b[0m", output.getvalue()
        )
        self.assertIn("\x1b[1;38;2;243;246;251mOwn answer.\x1b[0m", output.getvalue())


if __name__ == "__main__":
    unittest.main()
