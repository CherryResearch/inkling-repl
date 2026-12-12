"""HTTP and SSE transport; never accesses server chat history or log endpoints."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
from typing import Callable, Iterator

from . import __version__

TINKER_URL = "https://tinker.thinkingmachines.dev/services/tinker-prod/oai/api"


class ClientError(Exception):
    """An actionable connection, provider, or malformed-response error."""


@dataclass
class Settings:
    model: str | None = None
    temperature: float | None = None
    thinking: str | float | None = None
    max_tokens: int | None = None

    def payload(self, messages: list[dict]) -> dict:
        value = {"messages": messages, "stream": True}
        for key, item in (
            ("model", self.model),
            ("temperature", self.temperature),
            ("reasoning_effort", self.thinking),
            ("max_tokens", self.max_tokens),
        ):
            if item is not None:
                value[key] = item
        return value


def error_text(value: object) -> str:
    if isinstance(value, dict):
        value = value.get("error", value)
        if isinstance(value, dict):
            return str(
                value.get("message") or value.get("type") or "Server reported an error"
            )
    return str(value)


class Client:
    def __init__(self, url: str, api_key: str | None = None, timeout: float = 120):
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ValueError(
                "URL must start with http:// or https:// and include a host"
            )
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError(
                "Use a URL without credentials, query parameters, or fragments"
            )
        try:
            parsed.port
        except ValueError as exc:
            raise ValueError("URL contains an invalid port") from exc
        path = parsed.path.rstrip("/")
        if path.endswith("/v1"):
            path = path[:-3]
        self.url = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))
        self.is_tinker = self.url == TINKER_URL
        self.api_key = api_key
        self.timeout = timeout
        self.client_id = uuid.uuid4().hex

    def request(
        self,
        path: str,
        payload: dict | None = None,
        timeout: float | None = None,
        extra_headers: dict | None = None,
    ):
        headers = {
            "Accept": "application/json",
            "User-Agent": f"Inkling-REPL/{__version__} (+https://github.com/CherryResearch/inkling-repl)",
        }
        data = None
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers.update(
                {"Content-Type": "application/json", "Accept": "text/event-stream"}
            )
        if path == "/v1/chat/completions":
            headers.update(
                {
                    "X-Inkling-Client": "Inkling REPL",
                    "X-Inkling-Client-ID": self.client_id,
                    "X-Inkling-Request-ID": uuid.uuid4().hex,
                }
            )
        headers.update(extra_headers or {})
        request = urllib.request.Request(self.url + path, data=data, headers=headers)
        if self.api_key:
            request.add_unredirected_header("Authorization", "Bearer " + self.api_key)
        try:
            return urllib.request.urlopen(request, timeout=timeout or self.timeout)
        except urllib.error.HTTPError as exc:
            detail = exc.read(4096).decode("utf-8", "replace")
            try:
                detail = error_text(json.loads(detail))
            except (ValueError, TypeError):
                pass
            raise ClientError(f"HTTP {exc.code}: {detail or exc.reason}") from exc
        except (urllib.error.URLError, OSError) as exc:
            raise ClientError(
                f"Cannot reach {self.url}: {getattr(exc, 'reason', exc)}"
            ) from exc

    def get_json(
        self, path: str, payload: dict | None = None, timeout: float = 3
    ) -> dict:
        try:
            with self.request(path, payload=payload, timeout=timeout) as response:
                value = json.load(response)
        except (ValueError, UnicodeError) as exc:
            raise ClientError(f"Invalid JSON from {path}") from exc
        except OSError as exc:
            raise ClientError(f"Read failed for {path}: {exc}") from exc
        if not isinstance(value, dict):
            raise ClientError(f"Expected an object from {path}")
        return value

    def live_events(self, stopped: threading.Event, opened=None):
        """Subscribe from now; never send a replay cursor or read history."""
        with self.request(
            "/api/live/events",
            timeout=15,
            extra_headers={"Accept": "text/event-stream", "X-Maya-Live-Observer": "1"},
        ) as response:
            if opened:
                opened(response)
            name, data = "message", []
            for raw in response:
                if stopped.is_set():
                    return
                line = raw.decode("utf-8", "replace").rstrip("\r\n")
                if line.startswith("event:"):
                    name = line[6:].strip()
                elif line.startswith("data:"):
                    data.append(line[5:].lstrip())
                elif not line and data:
                    try:
                        event = json.loads("\n".join(data))
                    except ValueError as exc:
                        raise ClientError("Malformed live event") from exc
                    if not isinstance(event, dict):
                        raise ClientError("Malformed live event")
                    event.setdefault("type", name)
                    yield event
                    name, data = "message", []

    def metadata(self) -> dict:
        if self.is_tinker:
            # The hosted inventory verifies API access, not which weights are loaded.
            status = {"health": {"model_label": "Tinker"}, "hosted": True}
            try:
                inventory = self.get_json("/v1/models")
                if not isinstance(inventory.get("data"), list):
                    raise ClientError("Expected a model list from Tinker")
            except ClientError as exc:
                status["error"] = str(exc)
            return status

        result = {
            "health": {},
            "context": {},
            "machine": {},
            "defaults": {},
            "model_state": "unknown",
        }
        try:
            result["health"] = self.get_json("/health")
        except ClientError as exc:
            result["error"] = str(exc)
        for path, name in (("/api/context", "context"), ("/v1/status", "machine")):
            try:
                value = self.get_json(path)
                if name == "machine":
                    result[name] = value.get("machine", {})
                    result["is_maya"] = value.get("service") == "maya"
                else:
                    result[name] = value
            except ClientError:
                pass  # Optional Maya extensions; generic compatible servers may omit them.
        try:
            shared = self.get_json("/settings").get("defaults")
            if isinstance(shared, dict):
                recommended = result["health"].get("defaults") or {}
                defaults = (
                    {**recommended, **shared}
                    if isinstance(recommended, dict)
                    else shared
                )
                result["defaults"] = {
                    key: value
                    for key, value in defaults.items()
                    if key in {"temperature", "reasoning_effort", "max_tokens"}
                    and isinstance(value, (str, int, float))
                    and not isinstance(value, bool)
                }
        except ClientError:
            pass  # Recommended defaults alone cannot establish current shared settings.
        try:
            inventory = self.get_json("/v1/models").get("data")
            model = result["health"].get("model")
            if isinstance(inventory, list):
                match = next(
                    (
                        item
                        for item in inventory
                        if isinstance(item, dict) and item.get("id") == model
                    ),
                    None,
                )
                status = match.get("status") if match else None
                state = status.get("value") if isinstance(status, dict) else status
                if state in ("loaded", "unloaded", "loading"):
                    result["model_state"] = state
                elif result.get("is_maya") and model and not inventory:
                    result["model_state"] = "not loaded"
        except ClientError:
            pass  # A generic model listing without lifecycle metadata is not liveness.
        return result

    def stream(
        self,
        messages: list[dict],
        settings: Settings,
        opened: Callable | None = None,
        cancelled: threading.Event | None = None,
    ) -> Iterator[dict]:
        """Yield reasoning/text/model/usage/finish events, rejecting incomplete streams."""
        try:
            with self.request(
                "/v1/chat/completions", settings.payload(messages)
            ) as response:
                if opened:
                    opened(response)
                data: list[str] = []
                completed = False
                event_name = "message"
                for raw in response:
                    if cancelled and cancelled.is_set():
                        return
                    line = raw.decode("utf-8", "replace").rstrip("\r\n")
                    if line.startswith("event:"):
                        event_name = line[6:].strip()
                    elif line.startswith("data:"):
                        data.append(line[5:].lstrip(" "))
                    elif not line and data:
                        text = "\n".join(data)
                        data = []
                        if text.strip() == "[DONE]":
                            completed = True
                            break
                        try:
                            packet = json.loads(text)
                        except ValueError as exc:
                            raise ClientError("Malformed SSE JSON from server") from exc
                        if not isinstance(packet, dict):
                            raise ClientError("Malformed SSE packet from server")
                        if "error" in packet or event_name == "error":
                            raise ClientError(error_text(packet))
                        event_name = "message"
                        if packet.get("model"):
                            yield {"model": str(packet["model"])}
                        if isinstance(packet.get("usage"), dict):
                            yield {"usage": packet["usage"]}
                        for choice in packet.get("choices") or []:
                            delta = choice.get("delta") or {}
                            if delta.get("tool_calls"):
                                raise ClientError(
                                    "The model requested tools; this text client does not execute tools"
                                )
                            for key, label in (
                                ("reasoning_content", "reasoning"),
                                ("content", "text"),
                            ):
                                if isinstance(delta.get(key), str) and delta[key]:
                                    yield {label: delta[key]}
                            if choice.get("finish_reason") is not None:
                                completed = True
                                yield {"finish": str(choice["finish_reason"])}
                if not completed and not (cancelled and cancelled.is_set()):
                    raise ClientError(
                        "Connection ended before the response completed; partial output was not saved"
                    )
        except (OSError, urllib.error.URLError) as exc:
            raise ClientError(f"Stream interrupted: {exc}") from exc
