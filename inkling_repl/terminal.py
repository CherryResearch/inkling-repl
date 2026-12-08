"""Fixed status rows above a scrolling terminal; plain output remains pipe-friendly."""

from __future__ import annotations

import os
import re
import shutil
import sys
import threading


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

    def header(self, lines: list[str], announce: bool = False, force: bool = False):
        with self.lock:
            if self.closed:
                return
            width, height = shutil.get_terminal_size((100, 30))
            use_pinned = self.enabled and width >= 70 and height >= 16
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
                    parts = ["\x1b[2J\x1b[H"] if entering else []
                    parts.append("\x1b7")
                    if entering or resized:
                        parts.append(f"\x1b[{self.HEADER_ROWS + 1};{height}r")
                    for row in changed:
                        parts.append(
                            f"\x1b[{row + 1};1H\x1b[2K"
                            + self._style_header(row, rendered[row])
                        )
                    parts.append("\x1b8")
                    if entering:
                        parts.append(f"\x1b[{self.HEADER_ROWS + 1};1H")
                    self._write("".join(parts))
                self.header_cache = rendered
                self.pinned = True
            elif announce:
                self._write("\n" + "\n".join(safe_text(x) for x in lines) + "\n\n")
            self.size = (width, height)

    def write(self, text: str):
        with self.lock:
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
