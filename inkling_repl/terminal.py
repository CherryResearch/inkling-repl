"""Fixed status rows above a scrolling terminal; plain output remains pipe-friendly."""

from __future__ import annotations

import os
import re
import shutil
import sys
import threading
import time

from .input import InputLine, Keys


def safe_text(text: object) -> str:
    """Remove terminal controls, including OSC/CSI payloads, from untrusted output."""
    value = str(text)
    value = re.sub(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\|$)", "", value)
    value = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", value)
    value = re.sub(r"\x1b.", "", value)
    return "".join(
        c for c in value if c in "\n\t" or (ord(c) >= 32 and not 127 <= ord(c) <= 159)
    )


class Terminal:
    HEADER_ROWS = 8

    def __init__(self, plain: bool = False, output=None, input_stream=None):
        self.output = output or sys.stdout
        self.input = input_stream or sys.stdin
        self.lock = threading.RLock()
        self.pinned = False
        self.size = (0, 0)
        self.header_cache = []
        self.saved_mode = None
        self.closed = False
        self.handle = None
        self.prompt = None
        self.history = []
        self.deferred = ""
        self.enabled = (
            not plain
            and os.environ.get("TERM") != "dumb"
            and self.output.isatty()
            and self.input.isatty()
        )
        if self.enabled and os.name == "nt":
            import ctypes
            from ctypes import wintypes

            kernel = ctypes.windll.kernel32
            kernel.GetStdHandle.argtypes = [wintypes.DWORD]
            kernel.GetStdHandle.restype = wintypes.HANDLE
            kernel.GetConsoleMode.argtypes = [
                wintypes.HANDLE,
                ctypes.POINTER(wintypes.DWORD),
            ]
            kernel.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
            self.handle = kernel.GetStdHandle(-11)
            mode = wintypes.DWORD()
            if kernel.GetConsoleMode(self.handle, ctypes.byref(mode)):
                self.saved_mode = mode.value
                self.enabled = bool(
                    kernel.SetConsoleMode(self.handle, mode.value | 0x0004)
                )
            else:
                self.enabled = False
        self.color = self.enabled and "NO_COLOR" not in os.environ

    def _style_header(self, row: int, text: str) -> str:
        if not self.color:
            return text
        color = (96, 97, 92, 93, 97, 95, 96, 94)[row]
        if row == 2:
            state = text.lower()
            if any(word in state for word in ("error", "failed", "unavailable")):
                color = 91
            elif "client: ready | server: ready" not in state:
                color = 93
        return f"\x1b[1;{color}m{text}\x1b[0m"

    def _write(self, value: str):
        self.output.write(value)
        self.output.flush()

    def _prompt_text(self):
        width, height = shutil.get_terminal_size((100, 30))
        prefix, line = self.prompt
        prefix = prefix[: max(0, width - 3)]
        visible, cursor = line.visible(max(1, width - len(prefix) - 1))
        return f"\x1b[{height};1H\x1b[2K{prefix}{visible}\x1b[{height};{len(prefix) + cursor + 1}H"

    def readline(self, prefix, poll=None, live=False):
        if not live or not self.pinned:
            return input(prefix)
        line = InputLine(self.history)
        with self.lock:
            _, height = shutil.get_terminal_size((100, 30))
            self.prompt = prefix, line
            self._write(
                f"\x1b7\x1b[{self.HEADER_ROWS + 1};{height - 1}r\x1b8\x1b[1A\r\n\x1b7"
                + self._prompt_text()
            )
        result = None
        try:
            with Keys() as keys:
                while True:
                    if poll:
                        poll()
                    key = keys.get()
                    if key is None:
                        time.sleep(0.03)
                        continue
                    with self.lock:
                        result = line.key(key)
                    if result is not None:
                        if result and (not self.history or self.history[-1] != result):
                            self.history.append(result)
                            self.history = self.history[-100:]
                        return result
                    with self.lock:
                        self._write(self._prompt_text())
        finally:
            with self.lock:
                _, height = shutil.get_terminal_size((100, 30))
                self.prompt = None
                top = self.HEADER_ROWS + 1 if self.pinned and height >= 16 else 1
                region = f"\x1b[{top};{height}r" if height > top else "\x1b[r"
                # Restore the body cursor and full chat region before ordinary output.
                self._write(f"\x1b[{height};1H\x1b[2K\x1b8\x1b7{region}\x1b8")
                if self.deferred:
                    self._write(self.deferred)
                    self.deferred = ""
                if result is not None:
                    self._write(safe_text(prefix + result) + "\n")

    def header(self, lines: list[str], announce: bool = False, force: bool = False):
        with self.lock:
            if self.closed:
                return
            width, height = shutil.get_terminal_size((100, 30))
            use_pinned = self.enabled and width >= 70 and height >= 16
            if self.prompt and not use_pinned:
                # Keep the draft protected while too small for the header. Live
                # events wait in their bounded queue until usable dimensions return.
                if self.size != (width, height) or self.pinned:
                    region = f"\x1b[1;{height - 1}r" if height >= 3 else "\x1b[r"
                    self._write(
                        "\x1b8" + region + "\x1b[1;1H\x1b7" + self._prompt_text()
                    )
                self.pinned = False
                self.size = (width, height)
                return
            if self.pinned and not use_pinned:
                self._write("\x1b[r\x1b[0m\n")
                self.pinned = False
            entering = use_pinned and not self.pinned
            if use_pinned:
                rendered = []
                for row in range(self.HEADER_ROWS):
                    text = safe_text(lines[row] if row < len(lines) else "").replace(
                        "\n", " "
                    )
                    rendered.append(text[: width - 1])
                resized = self.size != (width, height)
                changed = [
                    row
                    for row, text in enumerate(rendered)
                    if force
                    or entering
                    or len(self.header_cache) <= row
                    or self.header_cache[row] != text
                ]
                if changed or resized:
                    # One write minimizes interference with the console's input echo.
                    parts = ["\x1b8"] if self.prompt else []
                    if entering:
                        parts.append("\x1b[2J\x1b[H")
                    parts.append("\x1b7")
                    if entering or resized:
                        bottom = height - 1 if self.prompt else height
                        parts.append(f"\x1b[{self.HEADER_ROWS + 1};{bottom}r")
                    for row in changed:
                        parts.append(
                            f"\x1b[{row + 1};1H\x1b[2K"
                            + self._style_header(row, rendered[row])
                        )
                    parts.append("\x1b8")
                    if resized and self.prompt:
                        parts.append("\x1b[1A\r\n\x1b7")
                    if entering:
                        parts.append(f"\x1b[{self.HEADER_ROWS + 1};1H")
                        if self.prompt:
                            parts.append("\x1b7")
                    if self.prompt:
                        parts.append(self._prompt_text())
                    self._write("".join(parts))
                self.header_cache = rendered
                self.pinned = True
                if self.deferred and self.prompt:
                    self._write("\x1b8" + self.deferred + "\x1b7" + self._prompt_text())
                    self.deferred = ""
            elif announce:
                self._write("\n" + "\n".join(safe_text(x) for x in lines) + "\n\n")
            self.size = (width, height)

    def write(self, text: str):
        with self.lock:
            if self.prompt:
                width, height = shutil.get_terminal_size((100, 30))
                if width < 70 or height < 16:
                    self.deferred = (self.deferred + safe_text(text))[-65536:]
                    return
                self._write("\x1b8" + safe_text(text) + "\x1b7" + self._prompt_text())
            else:
                self._write(safe_text(text))

    def close(self):
        with self.lock:
            self.closed = True
            if self.pinned:
                self._write("\x1b[r\x1b[0m\x1b[?25h\n")
                self.pinned = False
            if self.saved_mode is not None:
                import ctypes

                ctypes.windll.kernel32.SetConsoleMode(self.handle, self.saved_mode)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()
