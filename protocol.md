# EX2 Application-Layer Protocol Specification

## 1. Transport & Framing
Communication between the client, proxy, and server runs over **TCP** using **UTF-8 encoded, newline-delimited JSON (NDJSON)**.

* **Message Delimiter:** Every message (request or response) is a single JSON object serialized with `json.dumps(..., ensure_ascii=False)` and terminated by a single newline character (`\n`, `0x0A`).
* **Why Framing is Required:** TCP is a continuous byte stream, not a message-oriented protocol. A single `send()` on one side may arrive split across multiple `recv()` calls, or multiple small `send()` calls may be coalesced into a single `recv()`. Because `json.dumps()` escapes any literal newlines inside string values as `\\n`, a raw `\n` byte unambiguously marks the end of a message.
* **Persistent Connections:** Connections remain open across multiple request/response cycles until the client closes the connection (sending TCP `FIN`).
* **Mid-Message Disconnects:** If a peer closes the connection while the receive buffer contains incomplete bytes (no trailing `\n`), the incomplete fragment is discarded and the connection handler exits cleanly.

---

## 2. Request Format
Every request is a JSON object with the following fields:

| Field | Type | Required | Description |
| :--- | :--- | :--- | :--- |
| `mode` | `string` | Yes | Operation type: `"calc"` or `"gpt"`. |
| `data` | `object` | Yes | Payload specific to the chosen `mode`. |
| `options` | `object` | No | Optional request modifiers. Defaults to `{"cache": true}` if omitted. |
| `options.cache` | `boolean` | No | If `true` (default), caching is enabled. If `false`, both proxy and server bypass the cache (neither reading from nor writing to it). |

### 2.1 `calc` Request
Evaluates an arithmetic or logical expression safely via AST parsing.

* `data.expr` (`string`, **required**): The mathematical or boolean expression to evaluate (e.g., `"sin(2+3*4)"`, `"1 < 2 and not (3 > 4)"`).

```json
{"mode": "calc", "data": {"expr": "1 < 2 and 3 >= 4"}, "options": {"cache": true}}
```

### 2.2 `gpt` Request
Sends a text prompt to the server's GPT component (or stub fallback).

* `data.prompt` (`string`, **required**): The prompt text.

```json
{"mode": "gpt", "data": {"prompt": "Count to 10"}, "options": {"cache": true}}
```

---

## 3. Response Format
Every request receives **exactly one** JSON response.

### 3.1 Success Response
```json
{
  "ok": true,
  "result": 7.0,
  "meta": {
    "from_cache": false,
    "took_ms": 2,
    "served_by": "server"
  }
}
```

| Field | Type | Description |
| :--- | :--- | :--- |
| `ok` | `boolean` | Always `true` on success. |
| `result` | `number \| boolean \| string` | The computed output (see Section 3.3 for `calc` types). |
| `meta` | `object` | Metadata about how the response was produced. |
| `meta.from_cache` | `boolean` | `true` if served from cache (server or proxy); `false` if freshly computed. |
| `meta.took_ms` | `integer` | Processing or lookup time in milliseconds. |
| `meta.served_by` | `string` | **Custom field:** `"server"` or `"proxy"`. Added so the client and Wireshark captures can immediately distinguish a proxy cache hit from a server response. |

### 3.2 Error Response
```json
{
  "ok": false,
  "error": "Bad request: unknown mode 'banana'"
}
```

| Field | Type | Description |
| :--- | :--- | :--- |
| `ok` | `boolean` | Always `false` on error. |
| `error` | `string` | Human-readable explanation of the failure. |

**Error Handling Policy:**
* **Malformed JSON / Invalid UTF-8:** The server (or proxy) replies with an error response and keeps the connection open so the client can continue sending valid requests.
* **Unknown `mode`, missing fields, or illegal `expr`:** Returns `{"ok": false, "error": "..."}`.

### 3.3 Boolean Results in `calc`
* Arithmetic expressions return a JSON **number** (`float`), e.g., `7.0`.
* Comparison (`<`, `<=`, `==`, `!=`, `>`, `>=`, including chained comparisons like `1 < 2 < 3`) and logical (`and`, `or`, `not`) expressions return a native JSON **boolean** (`true` or `false`).
* Logical operators `and` / `or` use standard Python short-circuit evaluation, and the final result is explicitly converted to `bool` when produced by a logical/comparison operation so types remain predictable.

---

## 4. Proxy Caching Semantics

### 4.1 Cache Key
Two requests are considered identical if they have the same `mode` and `data`.
* **Construction:** `json.dumps({"mode": req.get("mode"), "data": req.get("data")}, sort_keys=True, ensure_ascii=False)`
* **Why `sort_keys=True`:** JSON objects are unordered, so `{"a": 1, "b": 2}` and `{"b": 2, "a": 1}` produce the exact same key.
* **Why `options` is excluded:** `options` controls caching behavior, not the computation itself. If `options.cache` is `false`, the proxy bypasses the cache completely (forwards directly to the server and does not store the result).
* **Whitespace:** Expressions are cached as sent (e.g., `"1+2"` and `"1 + 2"` are distinct keys) to avoid altering user input before server validation.

### 4.2 Eviction Policy (LRU)
The proxy uses a thread-safe **Least Recently Used (LRU)** cache backed by `collections.OrderedDict` and a `threading.Lock`:
* On a **cache hit** (`get`), the entry is moved to the most-recently-used end.
* On a **cache miss** (`put`), only responses with `"ok": true` are stored (errors are never cached). If the cache exceeds its configured capacity (`--cache-size`), the least-recently-used entry at the front is evicted.

### 4.3 Cache Hit vs. Cache Miss & Server-Down Behavior
* **Cache Hit:** The proxy does **not** contact the server. It returns a copy of the cached response with `meta.from_cache = true`, `meta.served_by = "proxy"`, and `meta.took_ms` updated to the proxy lookup time. This continues to work even if the server is shut down.
* **Cache Miss (Server Up):** The proxy forwards the request to the server over a TCP connection, caches the response if `ok == true` (and `options.cache` is not `false`), and returns it to the client.
* **Cache Miss (Server Down):** If the server refuses the connection, times out, or disconnects mid-response, the proxy catches the error and returns:
  ```json
  {"ok": false, "error": "Upstream server unavailable"}
  ```
  The proxy does not crash and keeps the client connection alive.