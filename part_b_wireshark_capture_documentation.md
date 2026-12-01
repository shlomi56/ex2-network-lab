# Part B: Wireshark Traffic Analysis & Scenario Documentation

## Overview
We captured live loopback network traffic (`Loopback: lo0`) in Wireshark across three distinct operating topologies using the display filter `tcp.port == 5554 or tcp.port == 5555`, saving each trace as a `.pcapng` file alongside packet-list screenshots and **Follow TCP Stream** ASCII exports. Together, these three captures verify our transport-layer TCP lifecycle (`SYN` handshake, persistent stream reuse, `FIN` teardown, and `RST` error handling) as well as our application-layer NDJSON framing and multi-tier caching.

---

## Scenario 1: Server-Only (`scenario1_server_only.pcapng`)
* **Setup & Actions:** The client connected directly to `server.py` on port `5555` in interactive mode, sent `"1+2*3"` twice, sent a boolean comparison `"1 < 2 and 3 >= 4"`, and exited cleanly (`q`).
* **What Wireshark Showed (`tcp.stream eq 1`):**
  * **Connection Reuse (Persistent TCP Socket):** A single 3-way handshake (`SYN`, `SYN-ACK`, `ACK` in frames `115–117`) opened port `59151` $\rightarrow$ `5555`, and all three request/response pairs ran over that exact same socket without reconnecting.
  * **Server-Side LRU Cache Hit:** In the **Follow TCP Stream** export, the first `"1+2*3"` returned `"result": 7.0` with `"from_cache": false, "served_by": "server"`, while the identical second `"1+2*3"` returned `"from_cache": true, "served_by": "server"`.
  * **Native JSON Boolean Typing:** `"1 < 2 and 3 >= 4"` returned native JSON `"result": false` rather than a float or string.
  * **Clean Termination:** Quitting sent `[FIN, ACK]` followed by `[FIN, ACK]` and `[ACK]` (frames `215–218`).

---

## Scenario 2: Server + Proxy (`scenario2_server_proxy.pcapng`)
* **Setup & Actions:** The client connected to `proxy.py` on port `5554` (which forwarded misses to `server.py` on port `5555`), sent `"sqrt(16) + 2**10 % 7"` twice, sent a new expression `"sin(max(2, 3*4, 5) / 7) * 3"`, and quit (`q`).
* **What Wireshark Showed (`tcp.port == 5554 or tcp.port == 5555`):**
  * **1st Request (Proxy Cache Miss, $t \approx 39.71\text{ s}$):** The client sent the request on `59429` $\rightarrow$ `5554` (frame `633`). Because it was not cached, the proxy opened an upstream connection (`59432` $\rightarrow$ `5555`, frames `635–646`) to fetch the result from the server and relayed it back (`"served_by": "server"`).
  * **2nd Request (Proxy Cache Hit, $t \approx 58.54\text{ s}$):** The client sent the identical request (frame `651`), and the proxy answered directly in ~0.4 ms (frame `653`, `"from_cache": true, "served_by": "proxy"`) with **zero packets on port `5555`**—proving the proxy intercepted the hit without contacting the server.
  * **3rd Request (Proxy Cache Miss, $t \approx 66.77\text{ s}$):** Sending a different expression (frame `655`) triggered a second upstream connection to port `5555` (`59434` $\rightarrow$ `5555`, frames `657–668`).

---

## Scenario 3: Server Down / Graceful Degradation (`scenario3_server_down.pcapng`)
* **Setup & Actions:** With both server and proxy running, the client requested `"sqrt(81)"` via port `5554` to warm the proxy cache. We then terminated `server.py` (`Ctrl+C`), resent `"sqrt(81)"`, and finally sent an uncached expression `"10 + 20"` over the same open client session.
* **What Wireshark Showed (`tcp.port == 5554 or tcp.port == 5555`):**
  * **Warm-Up Miss ($t \approx 62.74\text{ s}$):** The first `"sqrt(81)"` (frame `18`) forwarded to `5555` (frames `20–31`) and cached the result `9.0`.
  * **Resilient Cache Hit While Server Is Dead ($t \approx 123.37\text{ s}$):** Resending `"sqrt(81)"` (frame `115`) succeeded immediately from the proxy cache (frame `117`, `"from_cache": true, "served_by": "proxy"`) with no traffic to port `5555`.
  * **TCP `RST` & Graceful Error on Uncached Miss ($t \approx 148.15\text{ s}$):** Sending `"10 + 20"` (frame `121`) caused the proxy to attempt a `SYN` to port `5555` (frame `123`), which the OS rejected with `5555 -> 59484 [RST, ACK]` (frame `124`). Rather than crashing or dropping the client, the proxy caught the refused connection and returned `{"ok": false, "error": "Upstream server unavailable"}` (frame `125`) over the same open client socket.

---

## Summary Comparison

| Scenario | Client Target | Requests Sent | Upstream (`5555`) Connections | Key Takeaway Proven |
| :--- | :--- | :--- | :--- | :--- |
| **1. Server Only** | `5555` (Server) | 2 identical + 1 boolean | 1 persistent stream | Single TCP socket reuse, server LRU cache hit, clean `FIN` teardown |
| **2. Server + Proxy** | `5554` (Proxy) | 2 identical + 1 new | 2 short-lived streams | Proxy cache hit bypasses port `5555` completely (`served_by: "proxy"`) |
| **3. Server Down** | `5554` (Proxy) | 1 warm-up $\rightarrow$ kill server $\rightarrow$ 1 cached + 1 uncached | 1 success + 1 `[RST, ACK]` | Cached items survive server outage; misses fail gracefully without dropping client |