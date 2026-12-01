# server.py
"""
EX2 - Application-layer lab: JSON-over-TCP server (student skeleton)

Run:
    python server.py --host 127.0.0.1 --port 5555 --cache-size 128

The server accepts TCP connections, reads application-layer messages
(the skeleton suggests ONE JSON object per line, terminated by "\\n"),
and answers each one with a single JSON response. Two request types must
be supported: mode="calc" and mode="gpt" (see your protocol.md).

What is GIVEN (you may keep, change or rewrite it - just keep the requirements):
    LRUCache        - small LRU cache based on OrderedDict (server-side cache).
    safe_eval_expr  - safe ARITHMETIC evaluation using the `ast` module. No eval()!
    call_gpt        - stub that answers without any API key.
    handle_request  - validates a parsed request dict and dispatches to calc / gpt.
    send_json       - serialises a response dict and writes it to the socket.
    serve           - accept loop, one thread per client connection.

What YOU must complete (search the file for "TODO"):
    TODO 1  recv_line()      framing: read ONE complete message from the byte stream.
    TODO 2  handle_client()  persistent connection + error handling.
    TODO 3  _eval_node()     comparisons (< <= == != > >=) and and / or / not.
    TODO 4  safe_eval_expr() decide how a boolean result is returned (document it!).
    TODO 5  (optional) call_gpt() - talk to a real model. Key goes in .env, NEVER in git/ZIP.

Enabling real GPT calls (optional):
    1. pip install -r requirements.txt
    2. copy .example.env to .env and put your key there
    3. implement the real call inside call_gpt()
"""
import argparse
import ast
import collections
import json
import math
import operator
import socket
import threading
import time
from typing import Any, Dict, Optional, Tuple

# ======================================================================
# LRU cache (GIVEN)
# ======================================================================
class LRUCache:
    """
    Minimal LRU cache built on OrderedDict.

    * get() moves the key to the "most recently used" end.
    * set() inserts/updates and evicts the LEAST recently used entry
      (the one at the front) when capacity is exceeded.

    You will need a cache in proxy.py as well. You may reuse this class, but
    think carefully about what the KEY should be there (see proxy.py).
    """

    def __init__(self, capacity: int = 128):
        self.capacity = capacity
        self._d: "collections.OrderedDict[str, Any]" = collections.OrderedDict()
        self._lock = threading.Lock()  # several client threads share one cache

    def get(self, key: str) -> Optional[Any]:
        with self._lock:
            if key not in self._d:
                return None
            self._d.move_to_end(key)
            return self._d[key]

    def set(self, key: str, value: Any) -> None:
        with self._lock:
            self._d[key] = value
            self._d.move_to_end(key)
            if len(self._d) > self.capacity:
                self._d.popitem(last=False)

    def __len__(self) -> int:
        return len(self._d)


# ======================================================================
# Safe expression evaluation (GIVEN for arithmetic, TODO for booleans)
# ======================================================================
# We never call eval(). The expression is parsed into an AST and only the
# node types / operators / functions listed below are allowed. Anything
# else raises ValueError, which handle_request turns into an error response.

_ALLOWED_FUNCS = {
    "sin": math.sin, "cos": math.cos, "tan": math.tan, "sqrt": math.sqrt,
    "log": math.log, "exp": math.exp, "max": max, "min": min, "abs": abs,
}
_ALLOWED_CONSTS = {"pi": math.pi, "e": math.e}

# Arithmetic operators: binary (BinOp) and unary (UnaryOp).
_ALLOWED_OPS = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
    ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod,
    ast.Pow: operator.pow, ast.USub: operator.neg, ast.UAdd: operator.pos,
    # `not x` is a UnaryOp too (ast.Not); operator.not_ always returns a bool.
    ast.Not: operator.not_,
}

# Comparison operators allowed inside ast.Compare. Anything not listed here
# (`in`, `not in`, `is`, `is not`) is rejected with ValueError.
_ALLOWED_CMP_OPS: Dict[type, Any] = {
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
}

# Safety limits (see safe_eval_expr / the ast.Pow guard below).
MAX_EXPR_LEN = 1000       # characters
MAX_POW_EXPONENT = 1000   # |exponent| above this is refused: 9**9**9 would freeze the CPU


def _eval_node(node: ast.AST) -> Any:
    """Recursively evaluate a restricted AST node."""
    # --- numbers --------------------------------------------------------
    if isinstance(node, ast.Constant):
        # bool is a subclass of int, so the literals True / False are accepted
        # on purpose: they are useful in logical expressions (`True and 1 < 2`).
        # Strings, bytes, None, complex numbers ... are rejected.
        if isinstance(node.value, (int, float)):
            return node.value
        raise ValueError("illegal constant type")

    # --- named constants (pi, e) ---------------------------------------
    if isinstance(node, ast.Name):
        if node.id in _ALLOWED_CONSTS:
            return _ALLOWED_CONSTS[node.id]
        raise ValueError(f"unknown symbol {node.id!r}")

    # --- unary / binary arithmetic -------------------------------------
    if isinstance(node, ast.UnaryOp) and type(node.op) in _ALLOWED_OPS:
        return _ALLOWED_OPS[type(node.op)](_eval_node(node.operand))

    if isinstance(node, ast.BinOp) and type(node.op) in _ALLOWED_OPS:
        left = _eval_node(node.left)
        right = _eval_node(node.right)
        # Safety guard: Python ints are unbounded, so `9**9**9` would try to
        # build a number with ~370 million digits and hang this thread. Refuse
        # huge exponents before computing anything.
        if isinstance(node.op, ast.Pow) and abs(right) > MAX_POW_EXPONENT:
            raise ValueError(f"exponent too large (|exponent| > {MAX_POW_EXPONENT})")
        return _ALLOWED_OPS[type(node.op)](left, right)

    # --- function calls -------------------------------------------------
    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name) or node.func.id not in _ALLOWED_FUNCS:
            raise ValueError("illegal function call")
        if node.keywords:  # e.g. max(1, key=...) - keyword arguments are not part of the language
            raise ValueError("keyword arguments are not allowed")
        args = [_eval_node(a) for a in node.args]
        return _ALLOWED_FUNCS[node.func.id](*args)

    # --- comparisons (including chained ones) --------------------------
    # `1 < 2 < 3` is ONE Compare node: left=1, ops=[Lt, Lt], comparators=[2, 3],
    # meaning (1 < 2) and (2 < 3). Like Python, each middle operand is
    # evaluated once and evaluation stops at the first False link.
    if isinstance(node, ast.Compare):
        # Validate every operator up front so `1 < 2 in x` is refused even
        # though the first link alone would already decide the result.
        for op in node.ops:
            if type(op) not in _ALLOWED_CMP_OPS:
                raise ValueError(f"illegal comparison operator {type(op).__name__}")
        left = _eval_node(node.left)
        for op, comparator in zip(node.ops, node.comparators):
            right = _eval_node(comparator)
            if not _ALLOWED_CMP_OPS[type(op)](left, right):
                return False
            left = right
        return True

    # --- and / or ---------------------------------------------------------
    # `a and b and c` is ONE BoolOp(op=And, values=[a, b, c]). We short-circuit
    # exactly like Python, but always return a real bool (so `1 and 2` gives
    # True, not 2) to keep the result type predictable - see protocol.md 3.3.
    if isinstance(node, ast.BoolOp):
        if isinstance(node.op, ast.And):
            for value in node.values:
                if not _eval_node(value):
                    return False
            return True
        if isinstance(node.op, ast.Or):
            for value in node.values:
                if _eval_node(value):
                    return True
            return False
        raise ValueError("illegal boolean operator")

    raise ValueError("illegal expression")


def safe_eval_expr(expr: str):
    """
    Parse `expr` and evaluate it safely (no eval()).

    Raises SyntaxError (cannot parse) or ValueError (parsed, but not allowed)
    - both are turned into an error response by handle_request().

    Result type (protocol.md, section 3.3):
        * comparison / logical expressions -> Python bool  -> JSON true / false
        * arithmetic expressions           -> Python float -> JSON number

    Edge cases: empty and over-long expressions are refused here, huge
    exponents in _eval_node(); division by zero (ZeroDivisionError),
    sqrt(-1) (ValueError) and inf/nan results (OverflowError) all become
    error responses in handle_request().
    """
    if not expr.strip():
        raise ValueError("empty expression")
    if len(expr) > MAX_EXPR_LEN:
        raise ValueError(f"expression too long (max {MAX_EXPR_LEN} characters)")

    tree = ast.parse(expr, mode="eval")
    result = _eval_node(tree.body)

    # bool must be checked BEFORE the float conversion: bool is a subclass of
    # int, so float(True) would silently turn a logical result into 1.0.
    if isinstance(result, bool):
        return result

    num = float(result)
    # inf / nan are not valid JSON numbers - report them as an error instead.
    if not math.isfinite(num):
        raise OverflowError("result is not a finite number")
    return num


# ======================================================================
# GPT component (GIVEN stub, optional real implementation)
# ======================================================================
def call_gpt(prompt: str) -> str:
    """
    Default fallback so the whole system runs WITHOUT an API key.

    TODO 5 (optional): replace the body with a real call to a model of your
    choice. Load the key from .env (python-dotenv) - never hard-code it and
    never put .env in the ZIP. Keep the stub as a fallback when no key is set,
    and never send personal data to an external service.
    """
    return f"[GPT-STUB] Received a prompt of {len(prompt)} characters."


# ======================================================================
# Request handling (GIVEN - adjust if you change the protocol)
# ======================================================================
def make_error(message: str) -> Dict[str, Any]:
    """Build an error response. Keep the shape consistent with protocol.md."""
    return {"ok": False, "error": message}


def handle_request(msg: Dict[str, Any], cache: LRUCache) -> Dict[str, Any]:
    """
    Take ONE parsed request dict and return ONE response dict.
    Pure application logic: no sockets here, which makes it easy to test.
    """
    if not isinstance(msg, dict):
        return make_error("Bad request: expected a JSON object")

    mode = msg.get("mode")
    data = msg.get("data")
    options = msg.get("options")
    if options is None:
        options = {}  # protocol.md: omitted options == {"cache": true}
    if not isinstance(data, dict):
        return make_error("Bad request: 'data' is required (JSON object)")
    if not isinstance(options, dict):
        return make_error("Bad request: 'options' must be a JSON object")
    use_cache = bool(options.get("cache", True))

    started = time.perf_counter()
    # Canonical key: only mode + data (what is computed), never options (how
    # caching behaves). sort_keys makes {"a":1,"b":2} == {"b":2,"a":1}.
    cache_key = json.dumps({"mode": mode, "data": data}, sort_keys=True, ensure_ascii=False)

    if use_cache:
        hit = cache.get(cache_key)
        # Compare with None, not truthiness: a cached result may be False or 0.0.
        if hit is not None:
            took = int((time.perf_counter() - started) * 1000)
            return {"ok": True, "result": hit,
                    "meta": {"from_cache": True, "took_ms": took, "served_by": "server"}}

    try:
        if mode == "calc":
            expr = data.get("expr")
            if not expr or not isinstance(expr, str):
                return make_error("Bad request: 'expr' is required (string)")
            result = safe_eval_expr(expr)
        elif mode == "gpt":
            prompt = data.get("prompt")
            if not prompt or not isinstance(prompt, str):
                return make_error("Bad request: 'prompt' is required (string)")
            result = call_gpt(prompt)
        else:
            return make_error(f"Bad request: unknown mode {mode!r}")
    except (SyntaxError, ValueError, ZeroDivisionError, OverflowError, TypeError) as e:
        return make_error(f"Bad expression: {e}")
    except RecursionError:
        # e.g. "-" * 900 + "1": thousands of nested UnaryOp nodes.
        return make_error("Bad expression: expression is nested too deeply")

    took = int((time.perf_counter() - started) * 1000)
    # Only successful results reach this point, so errors are never cached.
    if use_cache:
        cache.set(cache_key, result)
    return {"ok": True, "result": result,
            "meta": {"from_cache": False, "took_ms": took, "served_by": "server"}}


# ======================================================================
# Framing (TODO 1) and per-connection loop (TODO 2)
# ======================================================================
def send_json(conn: socket.socket, obj: Dict[str, Any]) -> None:
    """
    Serialise `obj` and write it as ONE message.
    The skeleton frames messages with a trailing "\\n" (json.dumps never emits a
    raw newline, so the delimiter cannot appear inside a message). If you choose a
    different framing (e.g. a length prefix) change send_json() AND recv_line()
    consistently in server.py, client.py and proxy.py.
    """
    conn.sendall((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))


def recv_line(conn: socket.socket, buf: bytes) -> Tuple[Optional[bytes], bytes]:
    """
    Framing helper. Return (line, leftover):
        line     - ONE complete message WITHOUT the trailing b"\\n",
                   or None if the peer closed the connection before a full
                   message arrived.
        leftover - bytes already received that belong to the NEXT message(s).
                   The caller must pass them back in as `buf` on the next call.

    Why: TCP is a byte stream. One recv() may return half a message, exactly
    one message, or one-and-a-half messages (try sending two requests quickly
    and look at the capture). Never assume one send() == one recv().

    If the peer closes while `buf` still holds an incomplete message, we
    return (None, buf); the caller logs it and discards the fragment.
    """
    while True:
        # A complete message may already be sitting in the buffer (e.g. two
        # requests arrived in one recv()) - serve it before reading more.
        if b"\n" in buf:
            line, leftover = buf.split(b"\n", 1)
            return line, leftover
        chunk = conn.recv(4096)
        if not chunk:  # b"" -> the peer sent FIN
            return None, buf
        buf += chunk


def handle_client(conn: socket.socket, addr, cache: LRUCache) -> None:
    """
    Serve ONE client for the whole lifetime of its connection.

    * Persistent: keeps answering requests on the same socket until the
      client closes it (recv_line returns None).
    * Malformed JSON / invalid UTF-8: answered with an error response and the
      connection stays OPEN, so the client can go on with valid requests.
    * Every complete request line gets exactly one response.
    * Socket errors (reset, broken pipe) end this connection only - they
      never crash the server or other client threads.
    """
    print(f"[server] + connection from {addr}")
    buf = b""
    with conn:
        try:
            while True:
                line, buf = recv_line(conn, buf)
                if line is None:
                    if buf:
                        # Peer closed in the middle of a message: there is no
                        # complete request to answer, so drop the fragment.
                        print(f"[server] ! {addr} disconnected mid-message, "
                              f"discarding {len(buf)} byte(s)")
                    break

                try:
                    msg = json.loads(line.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError) as e:
                    send_json(conn, make_error(f"Malformed JSON: {e}"))
                    continue

                try:
                    resp = handle_request(msg, cache)
                except Exception as e:  # last resort: still keep the 1-to-1 guarantee
                    print(f"[server] ! unexpected error for {addr}: {e!r}")
                    resp = make_error("Internal server error")
                send_json(conn, resp)
        except (ConnectionResetError, BrokenPipeError, OSError) as e:
            print(f"[server] ! connection error with {addr}: {e}")
    print(f"[server] - connection from {addr} closed")


# ======================================================================
# Accept loop (GIVEN)
# ======================================================================
def serve(host: str, port: int, cache_size: int) -> None:
    cache = LRUCache(cache_size)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as srv:
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind((host, port))
        srv.listen(16)
        print(f"[server] listening on {host}:{port} (cache size={cache_size})")
        try:
            while True:
                conn, addr = srv.accept()
                threading.Thread(target=handle_client, args=(conn, addr, cache), daemon=True).start()
        except KeyboardInterrupt:
            # Scenario 3 in the assignment asks you to shut the server down
            # while the proxy keeps running - Ctrl+C here is enough.
            print("\n[server] shutting down")


def main() -> None:
    ap = argparse.ArgumentParser(description="EX2 JSON-over-TCP server (calc / gpt)")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=5555)
    ap.add_argument("--cache-size", type=int, default=128)
    args = ap.parse_args()
    serve(args.host, args.port, args.cache_size)


if __name__ == "__main__":
    main()
