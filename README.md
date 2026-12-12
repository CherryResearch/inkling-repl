# Inkling REPL

Chat with [Thinking Machines Lab’s Inkling](https://huggingface.co/thinkingmachines/Inkling-2-Mini)
in the terminal using a running [Project Maya](https://github.com/mw00/project-maya)
server. The client streams replies and keeps model settings and memory readings
above the conversation. It uses Python 3.10+ with no third-party runtime
dependencies and leaves the shared model running when you quit.

This is an independent client developed alongside [Float](https://github.com/CherryResearch/float). Hardware testing used
the [Maya build for Inkling 2 Mini](https://github.com/alesha-pro/maya-inkling-mini).
The client distribution contains no model weights or inference engine.

![Inkling REPL showing pink reasoning, a streamed answer, and model and memory status](docs/assets/inkling-terminal.png)

## Quick start

Start [Maya with Inkling 2 Mini](https://github.com/alesha-pro/maya-inkling-mini/blob/main/docs/INKLING2-MINI.md) on port 18000. If Float already uses that server, leave it running.

With Python 3.10 or newer, install the [release wheel](https://github.com/CherryResearch/inkling-repl/releases/latest) and check the server, then open the prompt.

```sh
python -m pip install https://github.com/CherryResearch/inkling-repl/releases/download/v0.1.1/inkling_repl-0.1.1-py3-none-any.whl
python -m inkling_repl --check
python -m inkling_repl --no-watch
```

Try `/temperature 0.3`, ask a question, then type `/quit`. Float can keep using the same loaded model with its own conversation and settings. [Use Inkling REPL with Float](docs/using-with-float.md)

For another computer or port, pass the server address to each command.

```text
python -m inkling_repl --url http://127.0.0.1:18001 --check
python -m inkling_repl --url http://127.0.0.1:18001 --no-watch
```

The installed `inkling` command also opens the REPL. From a source checkout,
you can run `python -m inkling_repl --no-watch` directly.
`INKLING_URL` supplies the default URL. `INKLING_API_KEY` supplies an optional
bearer token without exposing it in command-line arguments. URLs with a `/v1`
suffix are accepted. Use HTTPS when sending credentials over a network.

## Hosted Inkling with Tinker

If you have `TINKER_API_KEY` in your environment, you can use the hosted
model without starting Maya. These requests use your Tinker account.

```sh
python -m inkling_repl --tinker --check
python -m inkling_repl --tinker
```

`--tinker` connects to Tinker and selects `thinkingmachines/Inkling-2-Mini`.
The check reads the model inventory to verify API access. Chat sends a
generation request when you enter a message. Use `/refresh` to check access
again. Hardware readings, live observation and server controls require Maya.

## Terminal layout

With Maya, eight fixed rows show the server model name, endpoint and resolved IP addresses,
client/server status, context capacity, requested generation settings, the model
reported by the response, and server GPU/VRAM/RAM telemetry. Chat scrolls below.
Metadata refreshes about every two seconds when the server responds promptly;
unreported values say `unknown`. GPU and RAM figures are machine-level server
readings, not this client's memory consumption or exact model-only allocation.

The client reads only `/health`, `/api/context`, `/v1/status`, `/settings`, and
`/v1/models` for metadata. `/settings` supplies current shared generation defaults;
the model inventory supplies explicit loaded/unloaded state. A healthy HTTP server
alone does not establish that the model is loaded. Missing lifecycle metadata is
shown as `unknown`, and an empty Maya inventory is shown as `not loaded`.
It does not read server logs, request histories, or saved conversations. Other
OpenAI-compatible servers may implement chat without Maya's metadata routes.
If `/health` is missing, `--check` can report unavailable even when chat works.
Select a model with `--model ID` or `/model ID` if needed.

The fixed header needs a VT-capable terminal at least 70 columns by 16 rows.
Windows Terminal is supported; the client enables and restores Windows console
VT output. Narrow terminals, redirected input/output, `TERM=dumb`, and
`--plain` use ordinary text output. Terminal resize is checked on header refresh.
Bright header colors distinguish status, settings, VRAM, and System RAM. Set
`NO_COLOR` to disable color while keeping the fixed layout. Plain or redirected
output contains no terminal escape sequences.
Reasoning uses pale pink on dark backgrounds, IDs pale green, input labels a warm
accent, and answers a brighter weight; completion lines stay quieter. Set
`INKLING_THEME=dark` or `INKLING_THEME=light` to choose the background palette.
Otherwise, known black/white `COLORFGBG` backgrounds are detected; unknown themes
inherit the terminal foreground. Windows Terminal/truecolor and 256-color
terminals get their corresponding palettes, with native text emphasis as the
fallback. Labels remain visible without color. Streamed text is sanitized before
client-owned styles are applied, and each fragment resets its style.
Scrollback behavior inside a VT scrolling region depends on the terminal host;
`--plain` provides normal full scrollback. The terminal's scroll region and mode
are restored on normal exit and handled interruptions.

## Live shared requests

Stock Maya supports ordinary chat. Watching other clients is experimental and
requires a separate local server extension that provides `/api/live/events`.
This repository ships the client side only. On a build containing that extension,
set `MAYA_LIVE_OBSERVER=1` when starting Maya to enable the feed.

Watching starts automatically in supported interactive loopback terminals.
`--watch` or `/watch on` explicitly requests it. If the endpoint is missing,
the REPL reports that once and ordinary chat remains available.
Observation requires a direct loopback connection. Use `--no-watch` or
`/watch off` to disable it.

The live feed has no history replay. It shows only newly attached requests' latest
user text, published reasoning chunks when emitted by the model, answer chunks,
and completion/cancellation/error. The caller reports its label, and Maya reads
the peer address from the socket. The client displays the wire label `Float`
as `float`. Own requests
are filtered with a per-client identifier. Nothing observed is added to the local
chat conversation or saved to disk. Disconnects, slow-observer gaps, and reconnects
are reported once per transition; missed activity is not replayed.

While watching, a separate bottom prompt row preserves the draft during incoming
activity. It supports Left/Right, Home/End, Delete/Backspace, Up/Down history,
Ctrl+A/E/U/W, and Ctrl+C to clear. Long drafts scroll horizontally. Watch-off and
plain modes retain conventional terminal input. Resize refreshes the layout;
use a terminal at least 70 columns by 16 rows for watching. External activity
received during this client's own answer is displayed when its prompt returns,
so two answers do not interleave. Shared-server changes still require confirmation.
Header generation settings apply to this client's next turn; another client's
observed request can use different settings.

## Chat and settings

Type one message per line. Reasoning and the final answer stream separately.

| Command | Effect |
| --- | --- |
| `/help` | Show commands |
| `/reset` | Clear this client's in-memory conversation |
| `/refresh` | Refresh health, context and resource readings |
| `/watch on` / `/watch off` | Observe new shared requests / stop observing |
| `/temperature 0.8` | Request temperature 0..2; `auto` omits the override |
| `/think high` | Request a named reasoning level or 0..0.99; `auto` omits it |
| `/max-tokens 4096` | Set an output cap; `auto` leaves the server default |
| `/model inkling-2-mini` | Select the model ID for the next request |
| `/context 32768` | Confirm a shared-server context reload; `/context` alone shows bounds |
| `/load` | Confirm loading the current server model |
| `/unload` | Confirm unloading the current server model to release its resources |
| `/quit` | Exit the client while Maya keeps running |

Temperature, thinking, and the output cap stay in auto mode unless set explicitly.
Auto values are omitted from inference requests, so changed server defaults take
effect on the next turn. The header shows, for example, `auto:0.7` (`auto:?` when
unknown): current shared settings override the run defaults reported by health. If shared settings
cannot be read, the effective default is shown as unknown. The header reports
your requested settings; the server may reject or transform an option.
Context shows server capacity, not an estimated
token count for this conversation. `/context`, `/load`, and `/unload` affect every
client connected to Maya, including float, and require an explicit `y`/`yes` at a
default-no prompt. Maya saves a successful context change in its run configuration.
Larger context sizes may not fit available memory. Reload progress, the resulting
actual context, and any failure/reversion appear in the header; `/refresh` updates
them immediately. A failed request is reported without retrying the mutation.

Ctrl+C cancels a response and returns to the prompt. It closes this client's HTTP
connection; the server may need time to notice the disconnect or finish current
work. Interrupted/failed/empty responses remain visible but are not silently
added as completed conversation turns. Resend your message to retry. Tool calls
are reported as unsupported and never executed. Closing the prompt does not stop
Maya. Messages live in memory only; there is no automatic disk persistence, but
the server receives each turn and may have its own storage policy.

## Development

```text
python -m unittest discover -s tests -v
```

The tests use a synthetic local HTTP server. `--check` reads metadata from the
configured server without starting inference. The client runs independently of Float.

## License

Inkling REPL is licensed under the [GNU Affero General Public License, version 3 only](LICENSE) (`AGPL-3.0-only`), the same license as [Float](https://github.com/CherryResearch/float#license).
