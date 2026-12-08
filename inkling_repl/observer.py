"""Ephemeral live activity: subscribe from now, omit own turns, never persist."""

from __future__ import annotations

import ipaddress
import queue
import threading
import urllib.parse
from collections import deque


def is_loopback(url: str) -> bool:
    host = urllib.parse.urlsplit(url).hostname
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class Observer:
    def __init__(self, client, write):
        self.client, self.write = client, write
        self.stopped = threading.Event()
        self.events = queue.Queue(maxsize=512)
        self.thread = None
        self.response = None
        self.state = "off"
        self.active = {}
        self.stream_key = None
        self.lost = False
        self.seen = deque(maxlen=1024)
        self.own_requests = set()

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.stopped.clear()
        self.state = "connecting"
        self.thread = threading.Thread(
            target=self._run, name="inkling-live", daemon=True
        )
        self.thread.start()

    def stop(self):
        self.stopped.set()
        self.state = "off"
        self.active.clear()
        self.stream_key = None
        response = self.response
        if response:
            # Closing a blocked socket must never freeze the input prompt.
            def close():
                try:
                    response.close()
                except (OSError, ValueError):
                    pass

            threading.Thread(target=close, daemon=True).start()

    def _put(self, event):
        try:
            self.events.put_nowait(event)
        except queue.Full:
            self.lost = True

    def _run(self):
        previous = None
        while not self.stopped.is_set():
            try:

                def opened(response):
                    self.response = response

                for event in self.client.live_events(self.stopped, opened):
                    if self.stopped.is_set():
                        return
                    request_id = event.get("request_id")
                    if (
                        event.get("type") == "request.start"
                        and (event.get("source") or {}).get("client_id")
                        == self.client.client_id
                    ):
                        self.own_requests.add(request_id)
                    if request_id in self.own_requests:
                        if event.get("type") == "request.end":
                            self.own_requests.discard(request_id)
                        continue
                    self._put(event)
                    if event.get("type") == "ready":
                        previous = "on"
                if self.stopped.is_set():
                    return
                raise OSError("Live connection closed")
            except Exception as exc:
                if self.stopped.is_set():
                    return
                message = str(exc)
                unavailable = "HTTP 404" in message or "HTTP 403" in message
                state = "unavailable" if unavailable else "disconnected"
                if previous != state:
                    self._put({"type": "observer.state", "state": state})
                    previous = state
                if unavailable:
                    return
                self.stopped.wait(3)
            finally:
                self.response = None
                self.own_requests.clear()

    def drain(self):
        if self.stopped.is_set():
            return
        if self.lost:
            while True:
                try:
                    self.events.get_nowait()
                except queue.Empty:
                    break
            self.active.clear()
            self.stream_key = None
            self.lost = False
            self.write(
                "\n[Live activity skipped: display queue filled. Watching new requests.]\n"
            )
        for _ in range(512):
            try:
                event = self.events.get_nowait()
            except queue.Empty:
                return
            self.accept(event)

    def accept(self, event):
        kind = event.get("type")
        if kind == "ready":
            if event.get("live_only") is not True:
                self.stop()
                self.write(
                    "\n[Live watch stopped: server did not promise live-only events.]\n"
                )
                return
            if self.state != "on":
                self.write(
                    "\n[Live watch ready: new requests only; own turns hidden.]\n",
                    style="muted",
                )
            self.state = "on"
            return
        if kind == "observer.state":
            state = event["state"]
            if self.state != state:
                self.write(
                    "\n[Live watch "
                    + state
                    + "; /watch on retries. No history is replayed.]\n"
                )
            self.state = state
            self.active.clear()
            self.stream_key = None
            return
        if kind == "gap":
            self.active.clear()
            self.stream_key = None
            self.write(
                "\n[Live gap: slow observer; reconnecting for new requests only.]\n"
            )
            return
        if self.state != "on":
            return
        request_id = event.get("request_id")
        if not isinstance(request_id, str):
            return
        short_id = request_id.rsplit("-", 1)[-1][-8:]
        if kind == "request.start":
            source = event.get("source") or {}
            if request_id in self.seen:
                return
            self.seen.append(request_id)
            if (
                source.get("client_id") == self.client.client_id
                or request_id in self.active
            ):
                return
            if len(self.active) >= 128:
                return
            self.active[request_id] = True
            self.stream_key = None
            label = source.get("label") or "unlabelled client"
            if label == "Float":
                label = "float"
            peer = source.get("peer_ip") or "unknown"
            text = event.get("input") or "(no text input reported)"
            suffix = " [truncated by server]" if event.get("input_truncated") else ""
            self.write("\n[Live ", style="muted")
            self.write(f"#{short_id}", style="id")
            self.write("] ", style="muted")
            self.write(label, style="source")
            self.write(
                f" @ {peer} | {event.get('model') or 'model unknown'}\n", style="muted"
            )
            self.write("input> ", style="input")
            self.write(f"{text}{suffix}\n")
        elif request_id in self.active and kind in (
            "request.reasoning",
            "request.output",
        ):
            text = event.get("text")
            if not isinstance(text, str) or not text:
                return
            key = request_id, kind
            if self.stream_key != key:
                label = "reasoning" if kind == "request.reasoning" else "output"
                style = "reasoning" if kind == "request.reasoning" else "answer"
                separator = "\n\n" if self.stream_key is not None else "\n"
                self.write(f"{separator}{label}> ", style=style)
                self.write(f"[#{short_id}] ", style="id")
                self.stream_key = key
            self.write(
                text, style="reasoning" if kind == "request.reasoning" else "answer"
            )
            if event.get("truncated"):
                self.write(" [chunk truncated by server]", style="muted")
        elif kind == "request.end" and request_id in self.active:
            del self.active[request_id]
            self.stream_key = None
            status = event.get("status") or "ended"
            finish = event.get("finish_reason")
            finish_label = {
                "tool_calls": "tool call requested",
                "length": "output limit reached",
            }.get(finish, finish)
            detail = f"; {finish_label}" if finish and finish != "stop" else ""
            self.write("\n[Live ", style="muted")
            self.write(f"#{short_id}", style="id")
            self.write(f" {status}{detail}]\n", style="muted")
