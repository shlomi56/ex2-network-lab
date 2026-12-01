# Implementation Guide: `client.py` (Task 4)

## Overview
Complete the TCP JSON client in `client.py` so that it strictly follows `protocol.md`, supports both **one-shot CLI mode** and **interactive persistent-connection mode**, and works seamlessly against either `server.py` or `proxy.py` depending on `--host` and `--port`.

**Constraints:**
* Keep the existing CLI interface (`--host`, `--port`, `--mode`, `--expr`, `--prompt`, `--no-cache`), `PRESET_EXPRESSIONS`, `build_calc_request()`, `build_gpt_request()`, `print_response()`, `Connection`, and `request()` signatures intact so `tests/test_smoke.py` remains compatible.
* Never assume one `send()` equals one `recv()`—always use NDJSON framing with `\n`.

---

## Required Changes

### 1. Framing — `recv_line(sock, buf)` (TODO 1)
* Implement the exact same NDJSON framing contract as `server.py`:
  1. Loop: if `b"\n"` is already in `buf`, split on the first `b"\n"` and return `(line, leftover)` without the trailing `b"\n"`.
  2. Otherwise, call `sock.recv(4096)`.
  3. If `recv()` returns `b""` (peer closed the connection), return `(None, buf)`.
  4. Append the received chunk to `buf` and repeat.

### 2. Sending & Receiving — `Connection.request(payload)` (TODO 2)
* Serialize `payload` to UTF-8 NDJSON: `(json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")`.
* Send the entire framed message using `self.sock.sendall(...)`.
* Read one complete response line using `recv_line(self.sock, self.buf)` and **update `self.buf`** with the returned `leftover` bytes.
* If `line is None`, return `None` (the server/proxy closed the connection).
* Decode UTF-8 and parse with `json.loads(...)`.
* **Error handling:**
  * `socket.timeout`: catch it, print a clear message to the user (e.g., `"!! request timed out"`), and return `{"ok": False, "error": "Client timeout waiting for response"}` (or `None`—be consistent and do not crash).
  * `UnicodeDecodeError` / `json.JSONDecodeError`: catch it and return `{"ok": False, "error": "Invalid JSON received from server"}` so malformed data never crashes the client.
  * `(ConnectionResetError, BrokenPipeError, OSError)`: catch it and return `None`.

### 3. Clean Shutdown — `Connection.close()` (TODO 3)
* Track whether the connection is already closed (e.g., `self._closed = False` in `__init__`) so calling `close()` multiple times never raises an exception.
* Call `self.sock.shutdown(socket.SHUT_RDWR)` inside a `try/except OSError` block (in case the peer already closed the socket), then call `self.sock.close()`.
* **Why:** This guarantees a clean TCP `FIN` packet is sent (visible in Wireshark) and causes the server/proxy's `recv()` to return `b""` immediately.

### 4. Interactive Menu — `interactive_loop(conn)` (TODO 4)
* Maintain `use_cache = True` for the session.
* Loop until the user chooses `q` (or presses `Ctrl+C` / `Ctrl+D`):
  * Print `MENU.format(cache=use_cache)` and read the user's choice, stripping whitespace and lowercasing.
  * **Option `1` (preset calc):** Display `PRESET_EXPRESSIONS` numbered `1` through `len(PRESET_EXPRESSIONS)`. Prompt for a number, validate it is in range (handle non-integer or out-of-range input without crashing), and build the request with `build_calc_request(expr, use_cache)`.
  * **Option `2` (custom calc):** Prompt for an arithmetic or logical expression. Reject empty input gracefully; otherwise build with `build_calc_request(expr, use_cache)`.
  * **Option `3` (GPT prompt):** Prompt for a text prompt. Reject empty input gracefully; otherwise build with `build_gpt_request(prompt, use_cache)`.
  * **Option `4` (toggle cache):** Flip `use_cache = not use_cache` and print the new state.
  * **Option `q` (quit):** Break out of the loop cleanly so `main()`'s `with Connection(...)` block closes the socket.
  * **Invalid choice / empty input:** Print a helpful message and re-prompt without crashing.
* Send every request over the **same `conn`** (`resp = conn.request(payload)`), then call `print_response(resp)`.
* If `resp is None`, inform the user that the server/proxy closed the connection and exit the loop cleanly.
* Catch `KeyboardInterrupt` and `EOFError` gracefully so `Ctrl+C` / `Ctrl+D` exits without a traceback.

---

## Verification
After implementing `client.py`, verify:
1. One-shot mode works directly against the server:
   * `python client.py --host 127.0.0.1 --port 5555 --mode calc --expr "1+2*3"`
   * `python client.py --host 127.0.0.1 --port 5555 --mode calc --expr "1 < 2 and not (3 > 4)"`
   * `python client.py --host 127.0.0.1 --port 5555 --mode gpt --prompt "count to 10"`
2. Interactive mode (`python client.py --host 127.0.0.1 --port 5555`) sends multiple requests over one persistent connection and exits cleanly on `q`.
3. All server-side tests in `tests/test_smoke.py` pass (`python -m pytest tests/`).
4. Provide a brief summary of what was kept from the skeleton vs. what was added/modified (for the assignment PDF).