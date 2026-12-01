# Implementation Guide: `server.py` (Task 3)

## Overview
Complete the TCP JSON server in `server.py` so that it strictly follows `protocol.md` and passes all server tests in `tests/test_smoke.py`.

**Constraints:**
* Keep the existing CLI interface (`--host`, `--port`, `--cache-size`), `LRUCache` class, `serve()`, and `handle_request()` signatures intact so `tests/test_smoke.py` remains compatible.
* Never use `eval()` or `exec()`—all expression evaluation must remain AST-based.
* Do not hard-code API keys or secrets.

---

## Required Changes

### 1. Framing — `recv_line(conn, buf)` (TODO 1)
* Implement newline-delimited JSON (NDJSON) framing using `b"\n"` as the message delimiter.
* Loop:
  1. If `b"\n"` is already in `buf`, split on the first `b"\n"` and return `(line, leftover)` where `line` does **not** include the trailing `b"\n"`.
  2. Otherwise, call `conn.recv(4096)`.
  3. If `recv()` returns `b""` (peer closed the connection), return `(None, buf)`.
  4. Append the received chunk to `buf` and repeat.

### 2. Persistent Connection & Error Handling — `handle_client(conn, addr, cache)` (TODO 2)
* Maintain a **persistent connection**: keep reading and answering requests in a loop on the same socket until `recv_line()` returns `line is None`.
* **Mid-message disconnect:** If `line is None` and `buf` is non-empty, log that the client disconnected mid-message, discard the leftover bytes, and exit cleanly.
* **Malformed input:** Wrap UTF-8 decoding and `json.loads()` in a `try/except (UnicodeDecodeError, json.JSONDecodeError)` block. On failure, send `make_error(...)` and **keep the connection open** so the client can continue sending valid requests.
* **Socket errors:** Wrap `recv_line()` and `send_json()` in `try/except (ConnectionResetError, BrokenPipeError, OSError)` so an abrupt client disconnect never crashes the server thread.
* **1-to-1 guarantee:** Every complete request line received must produce exactly one JSON response.

### 3. Comparisons & Logical Operators — `_eval_node(node)` (TODO 3)
* **Unary `not`:** Add `ast.Not: operator.not_` to `_ALLOWED_OPS`.
* **Comparison operators:** Populate `_ALLOWED_CMP_OPS` with:
  * `ast.Lt: operator.lt`
  * `ast.LtE: operator.le`
  * `ast.Eq: operator.eq`
  * `ast.NotEq: operator.ne`
  * `ast.Gt: operator.gt`
  * `ast.GtE: operator.ge`
* **`ast.Compare`:**
  * Validate **all** operators in `node.ops` against `_ALLOWED_CMP_OPS` (reject disallowed ops like `in`, `is`, `not in` with `ValueError`).
  * Support chained comparisons (e.g., `1 < 2 < 3` evaluates `(1 < 2) and (2 < 3)`) with short-circuiting, returning a Python `bool`.
* **`ast.BoolOp` (`and` / `or`):**
  * Support `ast.And` and `ast.Or` with standard Python short-circuit evaluation.
  * Return an explicit Python `bool` (`True` or `False`).
* **Edge-case safety guards:**
  * Guard `ast.Pow` against huge exponents (e.g., `abs(right) > 1000` raises `ValueError`) so expressions like `9**9**9` cannot freeze the server.
  * Reject empty/whitespace-only expressions and overly long expressions (e.g., `> 1000` chars) with `ValueError`.

### 4. Boolean Return Format — `safe_eval_expr(expr)` (TODO 4)
* Check `isinstance(result, bool)` **before** converting to `float` (since `bool` is a subclass of `int` in Python).
* Return native `bool` (`True` / `False`, serialized as JSON `true` / `false`) for logical and comparison expressions.
* Return `float` for arithmetic expressions, verifying `math.isfinite(num)` (raising `OverflowError` if `inf` or `nan`).

### 5. Protocol Alignment — `handle_request(msg, cache)`
* Validate that `data` and `options` (when present) are JSON objects (`dict`); otherwise return `make_error(...)`.
* **Cache key:** Compute the server cache key from `mode` and `data` only (excluding `options`), using `json.dumps({"mode": mode, "data": data}, sort_keys=True, ensure_ascii=False)`.
* **Custom `meta` field:** Include `"served_by": "server"` in the `meta` dictionary of every success response (both cache hits and misses), matching `protocol.md`:
  ```json
  {"ok": true, "result": "...", "meta": {"from_cache": false, "took_ms": 2, "served_by": "server"}}
  ```

### 6. GPT Component — `call_gpt(prompt)` (TODO 5)
* Keep the default stub fallback working out-of-the-box without requiring an API key:
  ```python
  return f"[GPT-STUB] Received a prompt of {len(prompt)} characters."
  ```
* *(Optional)* If a real API call is added later, load the key from `.env` via `python-dotenv` and always fall back to the stub if no key is configured.

---

## Verification
After implementing `server.py`, verify:
1. `python server.py --host 127.0.0.1 --port 5555 --cache-size 128` starts cleanly.
2. All server-side tests in `tests/test_smoke.py` pass once `client.py` is implemented.
3. Provide a brief summary of what was kept from the skeleton vs. what was added/modified (needed for the assignment PDF).