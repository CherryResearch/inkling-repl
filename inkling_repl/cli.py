"""Interactive chat, requested settings, and a continuously refreshed status header."""

from __future__ import annotations

import argparse
import os
import queue
import socket
import sys
import threading
import time
import urllib.parse

from .client import TINKER_URL, Client, ClientError, Settings
from .terminal import Terminal
from .observer import Observer, is_loopback


HELP = """Type a message and press Enter. Each line sends one turn.
/help                 Show commands
/reset                Clear only this client's in-memory conversation
/refresh              Refresh server health, context and resources
/watch on|off         Observe new shared requests (local interactive terminals)
/temperature VALUE    Set 0..2, or auto to use the server default
/think VALUE          none|minimal|low|medium|high|xhigh, 0..0.99, or auto
/max-tokens VALUE     Positive output-token cap, or auto
/model ID             Select the model requested on the next turn
/context TOKENS       Reload the server with this context capacity (confirmation)
/load                 Load the current server model (confirmation)
/unload               Unload the current server model (confirmation)
/quit                 Leave; the Maya server keeps running
Ctrl+C cancels a response or clears the prompt; Ctrl+D/Z exits.
No messages are saved to disk. /reset does not change server state.
Live source names are caller-reported; peer IPs are observed by Maya.
Live reasoning is only the reasoning content published by the model.
"""


def number(value, suffix="", digits=1):
    if not isinstance(value, (float, int)) or isinstance(value, bool):
        return "unknown"
    return f"{value:.{digits}f}{suffix}"


def set_parameter(settings: Settings, command: str, value: str):
    if command == "/model":
        if not value.strip():
            raise ValueError("Provide a model ID")
        settings.model = value.strip()
    elif command == "/temperature":
        temperature = None if value == "auto" else float(value)
        if temperature is not None and not 0 <= temperature <= 2:
            raise ValueError("Temperature must be 0..2 or auto")
        settings.temperature = temperature
    elif command in ("/max-tokens", "/max-output"):
        tokens = None if value == "auto" else int(value)
        if tokens is not None and tokens < 1:
            raise ValueError("Output token cap must be positive or auto")
        settings.max_tokens = tokens
    elif command == "/think":
        levels = ("none", "minimal", "low", "medium", "high", "xhigh")
        thinking = (
            None if value == "auto" else value if value in levels else float(value)
        )
        if isinstance(thinking, float) and not 0 <= thinking <= 0.99:
            raise ValueError("Numeric thinking effort must be 0..0.99")
        settings.thinking = thinking
    else:
        raise ValueError("Unknown command; use /help")


class Repl:
    def __init__(
        self, client: Client, terminal: Terminal, settings: Settings, watch=None
    ):
        self.client, self.terminal, self.settings = client, terminal, settings
        self.messages: list[dict] = []
        self.metadata: dict = {}
        self.status = "connecting"
        self.received_model = "not yet reported"
        self.last_refresh = 0.0
        self.stop = threading.Event()
        self.refresh_lock = threading.Lock()
        self.worker = None
        self.context_target = None
        self.watch_requested = watch
        self.observer = None
        host = urllib.parse.urlsplit(client.url).hostname
        try:
            self.ips = ", ".join(
                dict.fromkeys(x[4][0] for x in socket.getaddrinfo(host, None))
            )
        except OSError:
            self.ips = "unresolved"

    def lines(self):
        health = self.metadata.get("health") or {}
        context = self.metadata.get("context") or {}
        machine = self.metadata.get("machine") or {}
        gpu, ram = machine.get("gpu") or {}, machine.get("ram") or {}
        server = self.server_state()
        if self.observer and self.observer.active and server == "ready":
            server = "generating (shared)"
        reload = context.get("reload") or {}
        ctx = context.get("context") or health.get("max_context") or "unknown"
        defaults = self.metadata.get("defaults") or {}

        def value(item, key):
            return f"auto:{defaults.get(key, '?')}" if item is None else str(item)

        age = (
            f"{max(0, int(time.monotonic() - self.last_refresh))}s ago"
            if self.last_refresh
            else "never"
        )
        lines = [
            f"Inkling REPL | {health.get('model_label') or health.get('model') or 'model unknown'} | Watch: {self.observer.state if self.observer else 'off'}",
            f"Endpoint: {self.client.url} | IPs: {self.ips}",
            f"Client: {self.status} | Server: {server} | Context: {ctx} tokens",
            f"Your settings: temp={value(self.settings.temperature, 'temperature')} | think={value(self.settings.thinking, 'reasoning_effort')} | output={value(self.settings.max_tokens, 'max_tokens')}",
            f"Requested model: {self.settings.model or 'server default'} | Received: {self.received_model}",
            f"GPU: {gpu.get('name') or 'unknown'} | load {number(gpu.get('util_pct'), '%')} | {number(gpu.get('temp_c'), 'C')} {number(gpu.get('power_w'), 'W')}",
            f"VRAM {number(gpu.get('used_mib'), '', 0)}/{number(gpu.get('total_mib'), ' MiB', 0)} | System RAM {number(ram.get('used_gib'))}/{number(ram.get('total_gib'), ' GiB')} | sampled {age}",
            (
                ("Reload error: " + str(reload["error"]))
                if reload.get("error")
                else "/help /reset /refresh /temperature /think /max-tokens /context /load /unload /quit"
            ),
        ]
        if self.metadata.get("hosted"):
            lines[2] = f"Client: {self.status} | Server: {server}"
            lines[5:] = [
                f"API check: {age} | /refresh checks access again",
                "Hosted inference | Hardware readings and model controls require Maya",
                "/help /reset /refresh /temperature /think /max-tokens /model /quit",
            ]
        return lines

    def render(self, announce=False, force=False):
        self.terminal.header(self.lines(), announce=announce, force=force)

    def watching(self):
        return self.observer is not None and self.observer.state in (
            "connecting",
            "on",
            "disconnected",
        )

    def poll_live(self):
        if self.observer and self.terminal.pinned:
            before = self.observer.state, len(self.observer.active)
            self.observer.drain()
            if before != (self.observer.state, len(self.observer.active)):
                self.render()

    def set_watch(self, enabled):
        if self.observer:
            self.observer.stop()
            self.observer = None
        if enabled:
            if not is_loopback(self.client.url):
                self.terminal.write(
                    "Live watch is restricted to a loopback Maya server.\n"
                )
                return
            if not self.terminal.pinned:
                self.terminal.write(
                    "Live watch needs an interactive VT terminal at least 70 columns by 16 rows.\n"
                )
                return
            self.observer = Observer(self.client, self.terminal.write)
            self.observer.start()
        else:
            self.terminal.write("Live watch off.\n")
        self.render()

    def server_state(self):
        if self.metadata.get("error"):
            return "unavailable"
        if self.metadata.get("hosted"):
            return "API reachable"
        health = self.metadata.get("health") or {}
        reload = (self.metadata.get("context") or {}).get("reload") or {}
        if reload.get("state") in ("waiting", "running"):
            return f"reloading -> {reload.get('to', '?')} ({reload['state']})"
        if reload.get("state") == "failed":
            return "context reload failed"
        if health.get("status") in ("reloading", "updating"):
            return health["status"]
        state = self.metadata.get("model_state", "unknown")
        return "ready" if state == "loaded" else state

    def idle_status(self):
        if self.server_state() in ("ready", "API reachable"):
            return "ready"
        return "waiting for server"

    def refresh(self):
        with self.refresh_lock:
            self.metadata = self.client.metadata()
            self.last_refresh = time.monotonic()
            context = self.metadata.get("context") or {}
            reload = context.get("reload") or {}
            if self.context_target and reload.get("to") == self.context_target:
                if reload.get("state") in ("done", "failed"):
                    self.status = (
                        self.idle_status()
                        if reload["state"] == "done"
                        and context.get("context") == self.context_target
                        else "context change failed"
                    )
                    self.context_target = None
            elif self.status in {"ready", "waiting for server", "model unloaded"}:
                self.status = self.idle_status()

    def select_server_model(self):
        """Use the reported model; leave auto sampling settings absent from requests."""
        health = self.metadata.get("health") or {}
        if self.settings.model is None:
            self.settings.model = health.get("model")

    def server_command(self, command: str, value: str):
        """Explicit confirmation is limited to changes shared with every server client."""
        if self.client.is_tinker:
            self.terminal.write(f"{command} requires a Maya server.\n")
            return
        self.refresh()
        context = self.metadata.get("context") or {}
        target = None
        if command == "/context":
            if not value:
                self.terminal.write(
                    f"Actual context: {context.get('context', 'unknown')}; allowed {context.get('min', '?')}..{context.get('max', '?')} tokens.\n"
                )
                return
            try:
                target = int(value.replace(",", ""))
            except ValueError as exc:
                raise ValueError("Use /context followed by a token count") from exc
            if (
                target < 1
                or target < context.get("min", 1)
                or target > context.get("max", float("inf"))
            ):
                raise ValueError(
                    "Context is outside the server's reported allowed range"
                )
            action = (
                f"Reload the shared model with {target} context tokens (saved by Maya)"
            )
            path, body = "/api/context", {"max_context": target}
        else:
            if value:
                raise ValueError(
                    f"{command} acts on the current server model and takes no argument"
                )
            model = (self.metadata.get("health") or {}).get("model")
            if not model:
                raise ValueError(
                    "Server model is unknown; refresh after Maya is available"
                )
            action = f"{command[1:].capitalize()} shared model {model}"
            path, body = f"/models/{command[1:]}", {"model": model}
        self.terminal.write(
            f"{action} at {self.client.url}. This affects every connected client, including Float.\n"
        )
        try:
            answer = (
                self.terminal.readline(
                    "Continue? [y/N] ", poll=self.poll_live, live=self.watching()
                )
                .strip()
                .lower()
            )
        except (EOFError, KeyboardInterrupt):
            answer = ""
        self.render(force=True)
        if answer not in ("y", "yes"):
            self.terminal.write("No server change requested.\n")
            return
        self.status = "reloading" if target else command[1:] + "ing"
        self.render(announce=not self.terminal.pinned)
        try:
            result = self.client.get_json(path, body, timeout=300)
            if "error" in result:
                raise ClientError(str(result["error"]))
            if target:
                self.context_target = target
                self.terminal.write(
                    f"Context reload requested: {target}. The header shows progress and the actual resulting size.\n"
                )
            else:
                self.terminal.write(f"Server acknowledged {command[1:]}.\n")
            self.refresh()
            if not target:
                self.status = self.idle_status()
            self.render(announce=True)
        except KeyboardInterrupt:
            self.status = "operation status unknown"
            self.terminal.write(
                "Stopped waiting. The server operation may continue; /refresh checks its result.\n"
            )
        except ClientError:
            self.status = "error"
            self.render()
            raise

    def monitor(self):
        while not self.stop.wait(2):
            try:
                self.refresh()
                if not self.stop.is_set():
                    self.render()
            except Exception:
                # A telemetry failure cannot terminate chat or erase the last sample.
                pass

    def generate(self, user: str):
        if not self.settings.model:
            self.terminal.write(
                "Set /model ID first; the server did not report a model.\n"
            )
            return
        events: queue.Queue = queue.Queue()
        cancelled = threading.Event()
        response_holder = []
        requested = Settings(**vars(self.settings))
        history = [*self.messages, {"role": "user", "content": user}]

        def close_response():
            if response_holder:
                try:
                    response_holder[0].close()
                except OSError:
                    pass

        def opened(response):
            response_holder.append(response)
            if cancelled.is_set():
                close_response()

        def stream():
            try:
                for event in self.client.stream(history, requested, opened, cancelled):
                    events.put(event)
            except Exception as exc:
                events.put({"error": str(exc)})
            finally:
                events.put(None)

        threading.Thread(target=stream, name="inkling-response", daemon=True).start()
        self.status = "generating"
        self.render()
        self.terminal.write("\n")
        answer, mode, failure, finish = [], None, None, None
        try:
            while True:
                try:
                    event = events.get(timeout=0.1)
                except queue.Empty:
                    continue
                if event is None:
                    break
                if "model" in event:
                    self.received_model = event["model"]
                if "error" in event:
                    failure = event["error"]
                if "finish" in event:
                    finish = event["finish"]
                for key, label in (("reasoning", "thinking> "), ("text", "inkling> ")):
                    if key in event:
                        style = "reasoning" if key == "reasoning" else "answer"
                        if mode != key:
                            self.terminal.write(
                                ("\n\n" if mode else "") + label, style=style
                            )
                            mode = key
                        self.terminal.write(event[key], style=style)
                        if key == "text":
                            answer.append(event[key])
        except KeyboardInterrupt:
            cancelled.set()
            # Closing a response can block; keep the prompt responsive on Windows too.
            threading.Thread(target=close_response, daemon=True).start()
            failure = "Cancelled; client disconnected. The server may take time to stop its current work."
        self.terminal.write("\n")
        if failure:
            self.status = "cancelled" if cancelled.is_set() else "error"
            self.terminal.write(
                f"{failure}\nPartial output was not added to this conversation; resend your message to retry.\n"
            )
        elif not "".join(answer).strip():
            self.status = "error"
            self.terminal.write(
                "The server completed without a visible answer; this turn was not added to the conversation.\n"
            )
        else:
            self.messages = [
                *history,
                {"role": "assistant", "content": "".join(answer)},
            ]
            self.status = "ready"
            if finish and finish != "stop":
                self.terminal.write(f"[Server finish reason: {finish}]\n")
        self.render(announce=not self.terminal.pinned)

    def run(self):
        self.refresh()
        self.select_server_model()
        self.status = self.idle_status()
        self.render(announce=True)
        if self.client.is_tinker:
            self.terminal.write(
                "Hosted Tinker chat. /help lists commands; /quit exits.\n"
            )
        else:
            self.terminal.write(
                "Standalone chat. /help lists commands; /quit leaves Maya running.\n"
            )
        if self.metadata.get("error"):
            self.terminal.write(self.metadata["error"] + "\n")
            if not self.client.is_tinker:
                self.terminal.write("Start Maya separately, then use /refresh.\n")
        if not self.client.is_tinker:
            self.worker = threading.Thread(
                target=self.monitor, name="inkling-status", daemon=True
            )
            self.worker.start()
        if self.watch_requested is True or (
            self.watch_requested is None
            and self.terminal.pinned
            and is_loopback(self.client.url)
        ):
            self.set_watch(True)
        try:
            while True:
                try:
                    self.poll_live()
                    user = self.terminal.readline(
                        "you> " if self.watching() else "\nyou> ",
                        poll=self.poll_live,
                        live=self.watching(),
                    ).strip()
                except EOFError:
                    return 0
                except KeyboardInterrupt:
                    self.terminal.write("\nPrompt cleared. /quit exits.\n")
                    self.render(force=True)
                    continue
                # Windows cooked input can scroll the whole console on Enter,
                # including rows outside the VT output scrolling region.
                self.render(force=True)
                if not user:
                    continue
                if user in ("/quit", "/exit"):
                    return 0
                if user == "/help":
                    self.terminal.write(HELP)
                elif user == "/reset":
                    self.messages.clear()
                    self.status = self.idle_status()
                    self.terminal.write("Local conversation cleared.\n")
                elif user == "/refresh":
                    self.refresh()
                    health = self.metadata.get("health") or {}
                    if not self.settings.model:
                        self.settings.model = health.get("model")
                    self.status = self.idle_status()
                    self.render(announce=True)
                    if self.metadata.get("error"):
                        self.terminal.write(self.metadata["error"] + "\n")
                elif user.startswith("/"):
                    command, _, value = user.partition(" ")
                    try:
                        if command == "/watch":
                            if value.strip() not in ("on", "off"):
                                raise ValueError("Use /watch on or /watch off")
                            self.set_watch(value.strip() == "on")
                            continue
                        if command in ("/load", "/unload", "/context"):
                            self.server_command(command, value.strip())
                            continue
                        set_parameter(self.settings, command, value.strip())
                        self.terminal.write(
                            "Requested setting updated for the next turn.\n"
                        )
                        self.render(announce=not self.terminal.pinned)
                    except (ValueError, ClientError) as exc:
                        self.terminal.write(f"{exc}\n")
                else:
                    self.generate(user)
        finally:
            self.stop.set()
            if self.observer:
                self.observer.stop()


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(
        description="Chat with Inkling on Maya or Tinker from the terminal"
    )
    endpoint = parser.add_mutually_exclusive_group()
    endpoint.add_argument(
        "--url", default=os.environ.get("INKLING_URL", "http://127.0.0.1:18000")
    )
    endpoint.add_argument(
        "--tinker", action="store_true", help="Use hosted Inkling with TINKER_API_KEY"
    )
    parser.add_argument("--model")
    parser.add_argument("--temperature", type=float)
    parser.add_argument("--think")
    parser.add_argument("--max-tokens", "--max-output", type=int)
    parser.add_argument(
        "--watch",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Observe new local Maya requests; auto in compatible interactive terminals",
    )
    parser.add_argument(
        "--plain", action="store_true", help="Disable the fixed VT status header"
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Print health/parameters/resources and exit without generating",
    )
    args = parser.parse_args(argv)
    settings = Settings(model=args.model)
    try:
        for command, value in (
            ("/temperature", args.temperature),
            ("/think", args.think),
            ("/max-tokens", args.max_tokens),
        ):
            if value is not None:
                set_parameter(settings, command, str(value))
        if args.tinker:
            key = os.environ.get("TINKER_API_KEY")
            if not key:
                parser.error("--tinker requires TINKER_API_KEY")
            client = Client(TINKER_URL, api_key=key)
        else:
            client = Client(args.url, api_key=os.environ.get("INKLING_API_KEY"))
        if client.is_tinker and not settings.model:
            settings.model = "thinkingmachines/Inkling-2-Mini"
    except ValueError as exc:
        parser.error(str(exc))
    with Terminal(plain=args.plain or args.check) as terminal:
        repl = Repl(client, terminal, settings, watch=args.watch)
        if args.check:
            repl.refresh()
            repl.select_server_model()
            repl.status = repl.idle_status()
            repl.render(announce=True)
            if repl.metadata.get("error"):
                terminal.write(repl.metadata["error"] + "\n")
            return 0 if repl.status == "ready" else 1
        try:
            return repl.run()
        except (KeyboardInterrupt, ClientError) as exc:
            terminal.write(f"\n{exc or 'Interrupted'}\n")
            return 1
