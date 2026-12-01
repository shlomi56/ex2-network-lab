# Implementation Guide: `proxy.py` (Task 6)

## Overview
Complete the caching TCP proxy in `proxy.py` so that it strictly follows `protocol.md`, sits transparently between `client.py` and `server.py`, caches successful responses using an LRU policy, and continues serving cached responses even when the upstream server is shut down.

**Constraints:**
* Keep the existing CLI interface (`--listen-host`, `--listen-port`, `--server-host`, `--server-port`, `--cache-size`), `ProxyCache`, `cache_key()`, `forward_to_server()`, `handle_client()`, and `serve()` signatures intact so `tests/test_smoke.py` remains compatible.
* Never assume one `send()` equals one `recv()`—use NDJSON framing (`\n`) on both the client-facing and server-facing sockets.

---

## Required Changes

### 1. Framing — `recv_line(sock, buf)` (TODO 1)
* Implement the exact same NDJSON framing contract as `server.py` and `client.py`:
  1. Loop: if `b"\n"` is already in `buf`, split on the first `b"\n"` and return `(line, leftover)` without the trailing `b"\n"`.
  2. Otherwise, call `sock.recv(4096)`.
  3. If `recv()` returns `b""` (peer closed the connection), return `(None, buf)`.
  4. Append the received chunk to `buf` and repeat.

### 2. Cache Key — `cache_key(request)` (TODO 2)
* Compute a canonical key from `mode` and `data` only (excluding `options`, as defined in `protocol.md` Section 4.1):
  ```python
  return json.dumps(
      {"mode": request.get("mode"), "data": request.get("data")},
      sort_keys=True,
      ensure_ascii=False,
  )
  ```
* **Why `sort_keys=True`:** Ensures unordered JSON objects (e.g., `{"a": 1, "b": 2}` vs. `{"b": 2, "a": 1}`) produce the exact same cache key.
* **Bypassing cache (`options.cache == false`):** Handle this in `handle_client()`—when `bool((req.get("options") or {}).get("cache", True))` is `False`, do **not** read from or write to `ProxyCache`; forward directly to the server.

### 3. Thread-Safe LRU Cache — `ProxyCache` (TODO 3)
* Back `ProxyCache` with `collections.OrderedDict` and protect all reads, writes, and hit/miss counter increments with `self._lock` (`threading.Lock`).
* **`get(key)`:**
  * Acquire `self._lock`.
  * If `key` is not in the `OrderedDict` (or `self.capacity <= 0`), increment `self.misses` and return `None`.
  * Move `key` to the most-recently-used end (`move_to_end(key)`), increment `self.hits`, and return a shallow copy (or deep copy of `meta`) of the stored response dict so mutating `meta` on a hit never corrupts the cached entry.
* **`put(key, response)`:**
  * Only cache successful responses (`response.get("ok") is True`). Never store error responses (`ok == False`).
  * If `self.capacity <= 0`, return immediately.
  * Acquire `self._lock`, insert/update `key`, call `move_to_end(key)`, and if `len(self._d) > self.capacity`, evict the least-recently-used item with `popitem(last=False)`.

### 4. Upstream Forwarding — `forward_to_server(server_host, server_port, request)` (TODO 4)
* Open a fresh TCP connection to `(server_host, server_port)` with a reasonable timeout (e.g., `timeout=10.0`) using `with socket.create_connection((server_host, server_port), timeout=10.0) as upstream:`.
  * *(Why per-request connection: clean isolation, zero stale upstream socket bugs, and makes Scenario 2 in Wireshark unmistakably clear—on a Cache Hit, zero TCP packets go to `server_port`.)*
* Send the framed request via `send_json(upstream, request)`, then read one complete response line using `recv_line(upstream, b"")`.
* Decode UTF-8 and parse with `json.loads(...)`.
* **Graceful failure handling (Scenario 3):** Wrap the entire upstream exchange in `try/except (ConnectionRefusedError, socket.timeout, OSError, UnicodeDecodeError, json.JSONDecodeError)` and return `None` on any failure. Never let an exception crash the client handler thread.

### 5. Per-Client Loop — `handle_client(conn, addr, cache, server_host, server_port)` (TODO 5)
* Serve multiple requests over the same persistent client socket until `recv_line()` returns `line is None`.
* Wrap `recv_line()` and `send_json()` in `try/except (ConnectionResetError, BrokenPipeError, OSError)` so abrupt client disconnects exit cleanly.
* For each complete `line`:
  1. **Parse JSON:** Decode UTF-8 and run `json.loads()`. If malformed, reply directly with `{"ok": False, "error": f"Malformed JSON: {e}"}` (without contacting the server) and `continue` keeping the client connection open. Validate that `req` is a `dict`.
  2. **Check `use_cache`:** Extract `use_cache = bool((req.get("options") or {}).get("cache", True))` (handling non-dict `options` safely).
  3. **Cache Lookup (if `use_cache` is `True`):**
     * Compute `key = cache_key(req)` and call `cached = cache.get(key)`.
     * **On Cache HIT (`cached is not None`):**
       * Measure lookup duration (`took_ms`), update `cached["meta"]` so `"from_cache": True`, `"served_by": "proxy"`, and `"took_ms": took_ms`, send the response to the client, and `continue` (do **not** contact the server—required for Scenarios 2 & 3).
  4. **On Cache MISS (or `use_cache` is `False`):**
     * Call `resp = forward_to_server(server_host, server_port, req)`.
     * **If `resp is None` (Server Down — Scenario 3):** Send `{"ok": False, "error": "Upstream server unavailable"}` to the client and `continue` (do not crash, keep the client connection alive).
     * **If `resp` succeeded (`resp.get("ok") is True`) and `use_cache` is `True`:** Store a clean copy in `cache.put(key, resp)`.
     * Send `resp` to the client.

---

## Verification
After implementing `proxy.py`, verify:
1. Run `python -m pytest tests/` (or `python tests/test_smoke.py`) — all 7 tests pass (`PASS` + `OK`).
2. **Manual Scenario 2 check:** Start `server.py` (port 5555) and `proxy.py` (port 5554), send the same `calc` request twice through port 5554, and confirm the second response shows `"from_cache": true` and `"served_by": "proxy"`.
3. **Manual Scenario 3 check:** Stop `server.py` (`Ctrl+C`), resend the cached request through port 5554 (succeeds from proxy cache), then send a brand-new uncached request through port 5554 (returns `{"ok": false, "error": "Upstream server unavailable"}` without crashing the proxy).
4. Provide a brief summary of what was kept from the skeleton vs. what was added/modified (for the assignment PDF).