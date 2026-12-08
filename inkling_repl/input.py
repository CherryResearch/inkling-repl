"""Small line editor used only while live activity needs a protected prompt row."""

from __future__ import annotations

import os
import codecs
import select
import sys
import unicodedata


def cells(text):
    return sum(
        (
            0
            if unicodedata.combining(c)
            else 2 if unicodedata.east_asian_width(c) in "WF" else 1
        )
        for c in text
    )


class InputLine:
    def __init__(self, history=()):
        self.text = ""
        self.cursor = 0
        self.history = list(history)
        self.history_index = len(self.history)
        self.draft = ""

    def key(self, key):
        if key in ("\r", "\n"):
            return self.text
        if key == "\x03":
            raise KeyboardInterrupt
        if key in ("\x04", "\x1a") and not self.text:
            raise EOFError
        if key == "LEFT":
            self.cursor = max(0, self.cursor - 1)
        elif key == "RIGHT":
            self.cursor = min(len(self.text), self.cursor + 1)
        elif key in ("HOME", "\x01"):
            self.cursor = 0
        elif key in ("END", "\x05"):
            self.cursor = len(self.text)
        elif key in ("\x08", "\x7f") and self.cursor:
            self.text = self.text[: self.cursor - 1] + self.text[self.cursor :]
            self.cursor -= 1
        elif key == "DELETE":
            self.text = self.text[: self.cursor] + self.text[self.cursor + 1 :]
        elif key == "\x15":
            self.text = self.text[self.cursor :]
            self.cursor = 0
        elif key == "\x17":
            start = self.cursor
            while start and self.text[start - 1].isspace():
                start -= 1
            while start and not self.text[start - 1].isspace():
                start -= 1
            self.text = self.text[:start] + self.text[self.cursor :]
            self.cursor = start
        elif key in ("UP", "DOWN"):
            if self.history_index == len(self.history):
                self.draft = self.text
            self.history_index = max(
                0,
                min(len(self.history), self.history_index + (-1 if key == "UP" else 1)),
            )
            self.text = (
                self.draft
                if self.history_index == len(self.history)
                else self.history[self.history_index]
            )
            self.cursor = len(self.text)
        elif len(key) == 1 and key.isprintable():
            self.text = self.text[: self.cursor] + key + self.text[self.cursor :]
            self.cursor += 1
        return None

    def visible(self, width):
        start = 0
        while start < self.cursor and cells(self.text[start : self.cursor]) >= width:
            start += 1
        end = start
        while end < len(self.text) and cells(self.text[start : end + 1]) < width:
            end += 1
        return self.text[start:end], cells(self.text[start : self.cursor])


class Keys:
    def __enter__(self):
        self.saved = None
        self.decoder = codecs.getincrementaldecoder("utf-8")("replace")
        if os.name != "nt":
            import termios
            import tty

            self.saved = termios.tcgetattr(sys.stdin.fileno())
            tty.setcbreak(sys.stdin.fileno())
        return self

    def __exit__(self, *_):
        if self.saved is not None:
            import termios

            termios.tcsetattr(sys.stdin.fileno(), termios.TCSADRAIN, self.saved)

    def get(self):
        if os.name == "nt":
            import msvcrt

            if not msvcrt.kbhit():
                return None
            key = msvcrt.getwch()
            if key in ("\x00", "\xe0"):
                return {
                    "K": "LEFT",
                    "M": "RIGHT",
                    "G": "HOME",
                    "O": "END",
                    "H": "UP",
                    "P": "DOWN",
                    "S": "DELETE",
                }.get(msvcrt.getwch(), "")
            if 0xD800 <= ord(key) <= 0xDBFF:
                key = (
                    (key + msvcrt.getwch())
                    .encode("utf-16", "surrogatepass")
                    .decode("utf-16", "replace")
                )
            return key
        if not select.select([sys.stdin], [], [], 0)[0]:
            return None
        raw = os.read(sys.stdin.fileno(), 1)
        if not raw:
            raise EOFError
        key = self.decoder.decode(raw)
        if not key:
            return None
        if key == "\x1b":
            sequence = ""
            while select.select([sys.stdin], [], [], 0.01)[0]:
                sequence += os.read(sys.stdin.fileno(), 1).decode("ascii", "replace")
                if sequence[-1].isalpha() or sequence.endswith("~"):
                    break
            return {
                "[A": "UP",
                "[B": "DOWN",
                "[C": "RIGHT",
                "[D": "LEFT",
                "[H": "HOME",
                "[F": "END",
                "[3~": "DELETE",
                "[1~": "HOME",
                "[4~": "END",
            }.get(sequence, "")
        return key
