# EX2 - Application Layer Lab (Python 3.9+)

A tiny client / proxy / server system over raw TCP sockets, using a JSON
application-layer protocol **that you define** (`protocol.md`). Everything
below the socket is a byte stream; message structure, framing, error format
and caching semantics are your responsibility.

This directory is the starting skeleton. You may change its structure or
rewrite parts, as long as the assignment requirements are met. Every file
marks what is **given** and what is a **TODO**.

## Download & Setup Guide

### 1. Prerequisites

* **Python 3.9+** (`python3 --version`)
* **git**
* *Optional:* **Wireshark**, to open the `.pcapng` files in `captures/`

### 2. Clone / Download

```bash
git clone https://github.com/shlomi56/ex2-network-lab.git
cd ex2-network-lab
```

Alternatively, on the GitHub page click **Code → Download ZIP**, extract it,
and `cd` into the extracted folder.

### 3. Virtual Environment & Dependencies

```bash
python3 -m venv .venv

# macOS / Linux
source .venv/bin/activate

# Windows (PowerShell / cmd)
.venv\Scripts\activate

pip install -r requirements.txt
```

> **No API key needed.** `gpt` mode is answered by the built-in offline stub
> `call_gpt()` in `server.py`, so no `.env` file or API key is required to run
> or test the project.

Once the venv is active, `python` refers to the venv's interpreter on every OS,
so the commands below use `python`.

### 4. Quick Start - Running the System

**CLI reference (defaults from the code)**

| Script | Flag | Default |
|--------|------|---------|
| `server.py` | `--host` / `--port` / `--cache-size` | `127.0.0.1` / `5555` / `128` |
| `proxy.py` | `--listen-host` / `--listen-port` | `127.0.0.1` / `5554` |
| `proxy.py` | `--server-host` / `--server-port` / `--cache-size` | `127.0.0.1` / `5555` / `64` |
| `client.py` | `--host` / `--port` | `127.0.0.1` / `5555` |
| `client.py` | `--mode {calc,gpt}` | none (omit for the interactive menu) |
| `client.py` | `--expr` (calc) / `--prompt` (gpt) / `--no-cache` | - / - / off (sends `options.cache=false`) |

#### Direct mode (2 terminals): client → server

```bash
# terminal 1 - server
python server.py --host 127.0.0.1 --port 5555 --cache-size 128
```

```bash
# terminal 2 - client: interactive menu (many requests over ONE connection)
python client.py --host 127.0.0.1 --port 5555

# ...or one-shot requests
python client.py --host 127.0.0.1 --port 5555 --mode calc --expr "1+2*3"
python client.py --host 127.0.0.1 --port 5555 --mode calc --expr "not (3 > 4)"
python client.py --host 127.0.0.1 --port 5555 --mode gpt  --prompt "count to 10"
python client.py --host 127.0.0.1 --port 5555 --mode calc --expr "1+2*3" --no-cache
```

#### Proxy mode (3 terminals): client → proxy (5554) → server (5555)

```bash
# terminal 1 - server
python server.py --host 127.0.0.1 --port 5555 --cache-size 128
```

```bash
# terminal 2 - proxy, listening on 5554 and forwarding to 5555
python proxy.py --listen-host 127.0.0.1 --listen-port 5554 \
                --server-host 127.0.0.1 --server-port 5555 --cache-size 64
```

```bash
# terminal 3 - client, pointed at the proxy
python client.py --host 127.0.0.1 --port 5554
python client.py --host 127.0.0.1 --port 5554 --mode calc --expr "sqrt(16)"
```

> On Windows `cmd`, put the proxy command on one line (or replace `\` with `^`;
> in PowerShell use a backtick `` ` ``).

Stop any process with `Ctrl+C`.

### 5. Running Tests

```bash
python3 -m pytest -v      # Windows: python -m pytest -v
```

The smoke tests start their own server and proxy on ports `5599` / `5598`, so
nothing needs to be running beforehand.

## Files

| File | Given | You complete |
|------|-------|--------------|
| `server.py` | LRU cache, safe arithmetic evaluator (`ast`, no `eval`), GPT stub, request dispatch, accept loop | framing (`recv_line`), persistent connection + error handling, comparisons and `and/or/not` in the evaluator, how booleans are returned, optional real GPT call |
| `client.py` | request builders, preset expressions, menu text, CLI parsing | framing, `Connection.request()` / `close()`, interactive loop over one connection |
| `proxy.py` | CLI parsing, listening socket, thread per client, shape of the per-client loop | framing, cache key, cache + eviction policy, forwarding to the server, hit / miss / server-down logic |
| `tests/test_smoke.py` | smoke tests for server and proxy | adjust if you rename things or change the boolean representation |
| `requirements.txt` | optional deps (real GPT calls, pytest) | - |
| `.example.env` | example of the API-key variable | copy to `.env` only if you use a real API; never submit `.env` |
| `protocol.md` | **does not exist yet** | you write it (see below) |

Search for `TODO` in the code - each one has a short explanation of what is
expected and which questions to answer in `protocol.md`.

## Quick start

```bash
pip install -r requirements.txt          # optional (GPT API / pytest)

# terminal 1 - server
python server.py --host 127.0.0.1 --port 5555 --cache-size 128

# terminal 2 - one-shot client, directly against the server
python client.py --host 127.0.0.1 --port 5555 --mode calc --expr "1+2*3"
python client.py --host 127.0.0.1 --port 5555 --mode gpt  --prompt "count to 10"

# interactive client (menu, many requests over ONE connection)
python client.py --host 127.0.0.1 --port 5555
```

### With the proxy

```bash
# terminal 3 - proxy in front of the server
python proxy.py --listen-port 5554 --server-port 5555 --cache-size 64

# the client only changes the port
python client.py --host 127.0.0.1 --port 5554 --mode calc --expr "sqrt(16)"
python client.py --host 127.0.0.1 --port 5554
```

If your command-line interface ends up slightly different, update this README.

## Tests

```bash
python -m pytest tests/        # or: python tests/test_smoke.py
```

The tests fail until the TODOs are done. They are a checklist, not a proof:
the assignment asks for more than they check (e.g. scenario 3, where the
server is shut down and the proxy keeps answering from its cache, must be
done by hand and captured with Wireshark).

## protocol.md - what it must contain

* The message types (`calc`, `gpt`) and every field: name, type, meaning,
  required / optional.
* **Framing**: what marks the end of a message and why one `send()` is not one
  `recv()`. The skeleton suggests one JSON object per line terminated by `\n`;
  if you choose something else, change `send_json` / `recv_line` everywhere.
* The exact shape of a success response and of an error response.
* How a **boolean** calc result is returned (`1 < 2`, `not (3 > 4)` ...).
* The proxy **cache key**: what makes two requests "the same", whether
  `options` are part of it, what `options.cache = false` means.
* The **eviction policy** of the proxy cache and how it works.
* What the client receives when the proxy has a cache miss and the server is
  down.
* Any extra fields you added and why they are needed.

## Deliverables (see the assignment PDF for the full list)

* All code (client, server, proxy), including every change to the skeleton.
* `protocol.md`.
* This README, updated to match your implementation.
* At least three `.pcapng` captures (server only / server + proxy / server shut down).
* Your Dashboard project from assignment 1, extended to version 2.
* A PDF with screenshots **and explanations**, cache hit / miss diagrams,
  capture analysis, and the main AI prompts you used.
* Never include `.env`, API keys, passwords or personal data in the ZIP.
