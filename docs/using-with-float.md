# Use Inkling REPL with float

Maya runs Inkling. The REPL and float can talk to the same loaded model and keep separate conversations.

## 1. Connect the terminal

If Maya is already running, leave it open. Otherwise, follow the [Inkling Mini build guide](https://github.com/alesha-pro/maya-inkling-mini#quick-start) or [Project Maya's setup instructions](https://github.com/mw00/project-maya#quick-start). The commands below assume Maya is listening on port 18000 on this computer.

With Python 3.10 or newer, run these commands from the parent directory where you want the client. If you already have the checkout, start in that directory and skip the first two lines.

```sh
git clone https://github.com/CherryResearch/inkling-repl.git
cd inkling-repl
python -m pip install .
python -m inkling_repl --url http://127.0.0.1:18000 --check
python -m inkling_repl --url http://127.0.0.1:18000 --no-watch
```

The check reads server metadata. In the interactive terminal, look for the model ID and loaded state, then type a question. The header keeps the context, sampling settings, VRAM and system RAM visible while the answer scrolls. An empty model inventory can mean the weights are unloaded. Use `/load` and confirm if you want to load them.

## 2. Connect float

1. In a float build with the runtime card, open the right-hand agent console and choose **Float Runtime → Settings**.
2. Under **Engine or endpoint**, choose **Maya (Inkling)** for the local server above. For a different address, choose **Custom server endpoint**, enter its API base (for example, `http://127.0.0.1:18000/v1`), and select **Apply endpoint**.
3. Choose **Refresh status**. Under **Request model**, select the ID Maya reports at `/v1/models`, such as `inkling-2-mini`, or leave **Server default** selected. Close the popup and send a message in float.

Here, `127.0.0.1` is relative to the REPL or the float **backend**. You can open float's browser on another device. If the backend also runs elsewhere, it needs a reachable Maya address. Use HTTPS when sending credentials over a network.

## What changes for whom?

| Action | Effect |
| --- | --- |
| Set `/temperature 0.3`, `/think low`, or `/max-tokens 512` | Applies to this REPL's next requests. Use `auto` to follow Maya's defaults. |
| Change **Next Float messages** in the popup | Changes float's requests independently. |
| Confirm a context change, load, or unload | Affects everyone using that Maya server. Larger context can need more memory. |
| Type `/quit` | Closes this client and leaves Maya running. |

**Watching float prompts is optional.** Stock Maya supports ordinary chat. To see other clients' new requests, you need a separate local server extension providing `/api/live/events` and a direct loopback connection. This repository ships only the client. Use `/watch on` with the enabled extension when it is appropriate to display other clients' prompts. See the [watch-mode details](../README.md#live-shared-requests) and [REPL command reference](../README.md#chat-and-settings).
