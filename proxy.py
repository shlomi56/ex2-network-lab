# proxy.py
"""
EX2 - Caching proxy (student skeleton)

        client  <--TCP-->  proxy  <--TCP-->  server

Run:
    python proxy.py --listen-port 5554 --server-port 5555 --cache-size 64
    python client.py --host 127.0.0.1 --port 5554 --mode calc --expr "sqrt(16)"

The proxy speaks the SAME application protocol as the server (protocol.md),
so the client cannot tell them apart. Note that simply copying bytes in
both directions would not be enough: the proxy would then have no idea
where one request ends and the next begins, so it could never answer from
a cache. The proxy must therefore:
    1. read ONE complete request from the client (framing),
    2. look it up in its cache,
    3. on a HIT  answer the client itself - the server is never contacted,
    4. on a MISS forward the request to the server, store the answer, reply,
    5. keep working (for cached requests!) when the server is down.

What is GIVEN:
    argument parsing, the listening socket, one thread per client connection,
    the overall shape of handle_client().

What YOU must complete (search for "TODO"):
    TODO 1  recv_line()          framing - same contract as in server.py
    TODO 2  cache_key()          what makes two requests "the same request"?
    TODO 3  ProxyCache           storage + eviction policy (LRU or another, explain it)
    TODO 4  forward_to_server()  one request to the real server, one response back
    TODO 5  handle_client()      hit / miss / server-down logic, many requests per connection
"""
import argparse
import collections
import copy
import json
import socket
import threading
import time
from typing import Any, Dict, Optional, Tuple


# ======================================================================
# Framing (TODO 1)
# ======================================================================
def recv_line(sock: socket.socket, buf: bytes) -> Tuple[Optional[bytes], bytes]:
    """
    Same contract as server.recv_line(): return (one message without the
    trailing b"\\n", leftover bytes), or (None, buf) if the peer closed first.
    Used on BOTH sides of the proxy (client-facing and server-facing).
    """
    while True:
        if b"\n" in buf:
            line, leftover = buf.split(b"\n", 1)
            return line, leftover
        chunk = sock.recv(4096)
        if not chunk:  # b"" -> the peer closed the connection
            return None, buf
        buf += chunk


def send_json(sock: socket.socket, obj: Dict[str, Any]) -> None:
    sock.sendall((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))


# ======================================================================
# Cache (TODO 2, TODO 3)
# ======================================================================
def cache_key(request: Dict[str, Any]) -> str:
    """
    Return a string that identifies "the same request" for caching purposes
    (protocol.md, section 4.1):
        * only `mode` + `data` - `options` controls caching, not the result;
        * sort_keys=True, so {"a":1,"b":2} and {"b":2,"a":1} give the same key;
        * expressions are used as sent ("1+2" and "1 + 2" are different keys).
    The options.cache == false bypass is decided in handle_client().
    """
    return json.dumps(
        {"mode": request.get("mode"), "data": request.get("data")},
        sort_keys=True,
        ensure_ascii=False,
    )


class ProxyCache:
    """
    Thread-safe LRU cache of full response dicts, keyed by cache_key().

    An OrderedDict keeps entries in recency order: the front is the least
    recently used, the back the most recently used. A hit moves the entry to
    the back; when the cache overflows, the front entry is evicted.

    Several client threads share one instance, so every read, write AND
    counter update happens under self._lock (OrderedDict is not thread-safe,
    and `self.hits += 1` is not atomic either).
    """

    def __init__(self, capacity: int):
        self.capacity = capacity
        self.hits = 0
        self.misses = 0
        self._lock = threading.Lock()
        self._d: "collections.OrderedDict[str, Dict[str, Any]]" = collections.OrderedDict()

    def get(self, key: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            if self.capacity <= 0 or key not in self._d:
                self.misses += 1
                return None
            self._d.move_to_end(key)  # now the most recently used
            self.hits += 1
            # Return a copy: the caller rewrites meta on a hit and must not
            # change the stored entry.
            return copy.deepcopy(self._d[key])

    def put(self, key: str, response: Dict[str, Any]) -> None:
        # Error responses are never cached (protocol.md 4.2).
        if response.get("ok") is not True or self.capacity <= 0:
            return
        with self._lock:
            self._d[key] = copy.deepcopy(response)
            self._d.move_to_end(key)
            if len(self._d) > self.capacity:
                self._d.popitem(last=False)  # evict the least recently used

    def __len__(self) -> int:
        with self._lock:
            return len(self._d)


# ======================================================================
# Upstream (TODO 4)
# ======================================================================
def forward_to_server(server_host: str, server_port: int,
                      request: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """
    Send ONE request to the real server and return its ONE response dict.
    Return None if the server cannot be reached or disconnects before answering.

    Design choice: a FRESH TCP connection per forwarded request. It keeps the
    proxy simple (no stale upstream socket to detect / repair after a server
    restart) and makes Wireshark scenario 2 unmistakable: on a cache hit there
    is no traffic at all to the server port.
    """
    try:
        with socket.create_connection((server_host, server_port), timeout=10.0) as upstream:
            send_json(upstream, request)
            line, _ = recv_line(upstream, b"")
        if line is None:  # server closed before sending a full response
            return None
        response = json.loads(line.decode("utf-8"))
        return response if isinstance(response, dict) else None
    except (ConnectionRefusedError, socket.timeout, OSError,
            UnicodeDecodeError, json.JSONDecodeError) as e:
        # Server down / unreachable / garbage answer: the caller turns this
        # into "Upstream server unavailable" - the client thread keeps running.
        print(f"[proxy] ! upstream {server_host}:{server_port} failed: {e!r}")
        return None


# ======================================================================
# Per-client loop (TODO 5)
# ======================================================================
def handle_client(conn: socket.socket, addr, cache: ProxyCache,
                  server_host: str, server_port: int) -> None:
    """
    Serve ONE client connection: many requests, one response each.

    * Malformed JSON is answered by the proxy itself (the server is not
      contacted) and the connection stays open.
    * HIT  -> answered from the cache with meta.from_cache=true and
              meta.served_by="proxy"; the server is NOT contacted, so this
              works even when the server is down (scenarios 2 and 3).
    * MISS -> forwarded to the server; successful answers are cached.
    * Server down on a MISS -> {"ok": false, "error": "Upstream server
              unavailable"}, and the client connection stays alive.
    * options.cache == false -> the cache is neither read nor written.
    """
    print(f"[proxy] + connection from {addr}")
    buf = b""
    with conn:
        try:
            while True:
                line, buf = recv_line(conn, buf)
                if line is None:
                    if buf:
                        print(f"[proxy] ! {addr} disconnected mid-message, "
                              f"discarding {len(buf)} byte(s)")
                    break

                try:
                    req = json.loads(line.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError) as e:
                    send_json(conn, {"ok": False, "error": f"Malformed JSON: {e}"})
                    continue
                if not isinstance(req, dict):
                    send_json(conn, {"ok": False, "error": "Bad request: expected a JSON object"})
                    continue

                # A non-dict `options` is left for the server to reject; here
                # it simply means "use the default" (cache on).
                options = req.get("options")
                use_cache = bool(options.get("cache", True)) if isinstance(options, dict) else True
                key = cache_key(req)

                if use_cache:
                    started = time.perf_counter()
                    cached = cache.get(key)
                    if cached is not None:
                        meta = cached.get("meta") if isinstance(cached.get("meta"), dict) else {}
                        meta.update({
                            "from_cache": True,
                            "served_by": "proxy",
                            "took_ms": int((time.perf_counter() - started) * 1000),
                        })
                        cached["meta"] = meta
                        print(f"[proxy] HIT  {key}")
                        send_json(conn, cached)
                        continue  # the server is never contacted on a hit

                print(f"[proxy] {'MISS' if use_cache else 'BYPASS'} {key} -> forwarding")
                resp = forward_to_server(server_host, server_port, req)
                if resp is None:
                    send_json(conn, {"ok": False, "error": "Upstream server unavailable"})
                    continue

                if use_cache:
                    cache.put(key, resp)  # put() itself ignores ok=false responses
                send_json(conn, resp)
        except (ConnectionResetError, BrokenPipeError, OSError) as e:
            print(f"[proxy] ! connection error with {addr}: {e}")
    print(f"[proxy] - connection from {addr} closed  (hits={cache.hits}, misses={cache.misses})")


# ======================================================================
# Accept loop (GIVEN)
# ======================================================================
def serve(listen_host: str, listen_port: int, server_host: str, server_port: int,
          cache_size: int) -> None:
    cache = ProxyCache(cache_size)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as srv:
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind((listen_host, listen_port))
        srv.listen(16)
        print(f"[proxy] {listen_host}:{listen_port} -> {server_host}:{server_port} (cache size={cache_size})")
        try:
            while True:
                conn, addr = srv.accept()
                threading.Thread(target=handle_client,
                                 args=(conn, addr, cache, server_host, server_port),
                                 daemon=True).start()
        except KeyboardInterrupt:
            print(f"\n[proxy] shutting down (hits={cache.hits}, misses={cache.misses})")


def main() -> None:
    ap = argparse.ArgumentParser(description="EX2 caching proxy")
    ap.add_argument("--listen-host", default="127.0.0.1")
    ap.add_argument("--listen-port", type=int, default=5554)
    ap.add_argument("--server-host", default="127.0.0.1")
    ap.add_argument("--server-port", type=int, default=5555)
    ap.add_argument("--cache-size", type=int, default=64)
    args = ap.parse_args()
    serve(args.listen_host, args.listen_port, args.server_host, args.server_port, args.cache_size)


if __name__ == "__main__":
    main()
