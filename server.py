#!/usr/bin/env python3
"""palace-pane: read-only control pane for the mempalace hive.

One process, standard library only. It serves one HTML page and a small JSON API,
and talks to the live mempalace server ONLY through its MCP tools over HTTP.
Rules this file enforces:
  - read-only: every MCP call is checked against READ_TOOLS (no write, delete or mine tool);
  - the bearer token is read from the server's own token file and never leaves this process;
  - binds to loopback only, and refuses requests whose Host header is not loopback.

Run:   python3 server.py            (then open http://127.0.0.1:8790)
Env:   PANE_PORT (8790), PANE_MCP_URL, PANE_TOKEN_FILE
"""
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
PORT = int(os.environ.get("PANE_PORT", "8790"))

def _local_config():
    """Optional config.json next to this file (not in git): {"mcp_url": "...", "token_file": "..."}."""
    try:
        with open(os.path.join(HERE, "config.json")) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


_cfg = _local_config()
MCP_URL = os.environ.get("PANE_MCP_URL") or _cfg.get("mcp_url") or "http://127.0.0.1:8765/mcp"
TOKEN_FILE = os.path.expanduser(os.environ.get("PANE_TOKEN_FILE") or _cfg.get("token_file") or "~/.mempalace/server/token")

READ_TOOLS = frozenset(
    "mempalace_" + n
    for n in (
        "status", "get_taxonomy", "list_drawers", "get_drawer", "search",
        "kg_stats", "kg_timeline", "kg_query", "list_tunnels",
        "event_list", "artifact_get",
    )
)


class MCP:
    """Minimal MCP-over-HTTP client with one shared session."""

    def __init__(self):
        self.lock = threading.Lock()
        self.sid = None
        self.rid = 0
        with open(TOKEN_FILE) as f:
            self._token = f.read().strip()

    def _post(self, body):
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "Authorization": "Bearer " + self._token,
        }
        if self.sid:
            headers["Mcp-Session-Id"] = self.sid
        req = urllib.request.Request(MCP_URL, data=json.dumps(body).encode(), headers=headers)
        with urllib.request.urlopen(req, timeout=10) as r:
            sid = r.headers.get("Mcp-Session-Id")
            if sid:
                self.sid = sid
            raw = r.read().decode()
        if not raw.strip():
            return None
        if raw.lstrip().startswith(("event:", "data:")):
            raw = "\n".join(l[5:].strip() for l in raw.splitlines() if l.startswith("data:"))
        return json.loads(raw)

    def _init(self):
        self.sid = None
        self._post({"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {
            "protocolVersion": "2025-06-18", "capabilities": {},
            "clientInfo": {"name": "palace-pane", "version": "1"}}})
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def call(self, tool, args=None):
        if tool not in READ_TOOLS:
            raise PermissionError("tool not on the read-only allowlist: " + tool)
        args = {k: v for k, v in (args or {}).items() if v not in (None, "")}
        with self.lock:
            for attempt in (1, 2, 3):
                try:
                    if not self.sid:
                        self._init()
                    self.rid += 1
                    r = self._post({"jsonrpc": "2.0", "id": self.rid, "method": "tools/call",
                                    "params": {"name": tool, "arguments": args}})
                    break
                except (urllib.error.URLError, OSError, ValueError):
                    self.sid = None
                    if attempt == 3:
                        raise
        if r is None or "error" in r:
            raise RuntimeError((r or {}).get("error", {}).get("message", "empty MCP response"))
        text = "".join(c.get("text", "") for c in r["result"].get("content", []))
        if r["result"].get("isError"):
            raise RuntimeError(text[:300])
        return json.loads(text)


mcp = None
_cache = {}
_cache_lock = threading.Lock()


def cached(key, ttl, fn):
    now = time.time()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < ttl:
            return hit[1]
    val = fn()
    with _cache_lock:
        _cache[key] = (time.time(), val)
    return val


def day_of(meta):
    return (meta.get("filed_at") or meta.get("date") or "")[:10]


# ---------- API ----------

def api_overview(q):
    def build():
        status = mcp.call("mempalace_status")
        taxonomy = mcp.call("mempalace_get_taxonomy")["taxonomy"]
        kg = mcp.call("mempalace_kg_stats")
        today = datetime.now(timezone.utc).date()
        since = (today - timedelta(days=29)).isoformat()
        per_day, wings, diaries = {}, {}, {}
        offset = 0
        while True:
            page = mcp.call("mempalace_list_drawers", {"since": since, "limit": 100, "offset": offset})
            for d in page["drawers"]:
                m = d.get("metadata", {})
                day = day_of(m)
                if not day:
                    continue
                per_day[day] = per_day.get(day, 0) + 1
                w = wings.setdefault(d["wing"], {"recent": 0, "last": ""})
                w["recent"] += 1
                w["last"] = max(w["last"], m.get("filed_at", day))
                if d.get("room") == "diary" and m.get("agent"):
                    diaries[m["agent"]] = max(diaries.get(m["agent"], ""), m.get("filed_at", day))
            offset += 100
            if offset >= page.get("total", 0) or not page["drawers"] or offset > 20000:
                break
        days = [(today - timedelta(days=i)).isoformat() for i in range(29, -1, -1)]
        wing_rows = []
        for name, rooms in taxonomy.items():
            w = wings.get(name, {})
            wing_rows.append({"wing": name, "drawers": sum(rooms.values()), "rooms": len(rooms),
                              "recent": w.get("recent", 0), "last": w.get("last", "")})
        wing_rows.sort(key=lambda r: -r["drawers"])
        return {
            "total_drawers": status.get("total_drawers"),
            "server": {k: status.get(k) for k in ("version", "embedding_model", "embedder", "palace_path") if status.get(k)},
            "kg": {k: kg.get(k) for k in ("entities", "triples", "current_facts", "expired_facts")},
            "activity": [{"day": d, "n": per_day.get(d, 0)} for d in days],
            "wings": wing_rows,
            "taxonomy": taxonomy,
            "diaries": [{"agent": a, "last": t} for a, t in sorted(diaries.items())],
            "as_of": datetime.now().strftime("%H:%M"),
        }
    return cached("overview", 0 if q.get("fresh") else 300, build)


SEARCH_KEEP = ("drawer_id", "wing", "room", "source_file", "source_path", "similarity", "distance",
               "bm25_score", "closet_boost", "matched_via", "content_date", "filed_at")


def api_search(q):
    query = (q.get("q") or "").strip()[:250]
    if not query:
        return {"vector": [], "union": []}
    base = {"query": query, "limit": min(int(q.get("limit") or 15), 50),
            "wing": q.get("wing"), "room": q.get("room")}
    out = {"query": query}
    for strat in ("vector", "union"):
        t = time.time()
        r = mcp.call("mempalace_search", dict(base, candidate_strategy=strat))
        rows = []
        for x in r.get("results", []):
            row = {k: x.get(k) for k in SEARCH_KEEP}
            text = (x.get("text") or "").lstrip()
            if text.startswith("---"):
                text = text[3:].lstrip()
            row["text"] = text[:700]
            rows.append(row)
        out[strat] = rows
        out[strat + "_ms"] = int((time.time() - t) * 1000)
    return out


def api_drawers(q):
    return mcp.call("mempalace_list_drawers", {
        "wing": q.get("wing"), "room": q.get("room"),
        "limit": 50, "offset": int(q.get("offset") or 0)})


def api_drawer(q):
    d = mcp.call("mempalace_get_drawer", {"drawer_id": q.get("id")})
    siblings = []
    meta = d.get("metadata", {})
    if (meta.get("chunk_total") or 0) > 1 and d.get("content"):
        try:
            path = q.get("path")
            if not path:
                probe = mcp.call("mempalace_search", {"query": d["content"][:200], "wing": d.get("wing"),
                                                       "room": d.get("room"), "limit": 5})
                path = next((x.get("source_path") for x in probe.get("results", [])
                             if x.get("drawer_id") == d["drawer_id"]), None)
            if path:
                sib = mcp.call("mempalace_search", {"query": d["content"][:200], "source_file": path, "limit": 50})
                siblings = sorted(({"drawer_id": x["drawer_id"], "index": x.get("drawer_index"),
                                    "preview": (x.get("text") or "")[:140]} for x in sib.get("results", [])),
                                  key=lambda s: (s["index"] is None, s["index"]))
                d["source_path"] = path
        except Exception:
            siblings = []
    d["siblings"] = siblings
    return d


def api_facts(q):
    def build():
        rows, offset = [], 0
        while True:
            page = mcp.call("mempalace_kg_timeline", {"limit": 100, "offset": offset})
            rows += page.get("timeline", [])
            offset += 100
            if offset >= page.get("total", 0) or not page.get("timeline") or offset > 5000:
                break
        groups = {}
        for f in rows:
            groups.setdefault((f["subject"], f["predicate"]), []).append(f)
        out = []
        for (s, p), fs in groups.items():
            fs.sort(key=lambda f: (f.get("current", False), f.get("valid_from") or ""), reverse=True)
            cur = next((f for f in fs if f.get("current")), None)
            out.append({"subject": s, "predicate": p, "current": cur,
                        "history": [f for f in fs if f is not cur]})
        out.sort(key=lambda g: (g["subject"].lower(), g["predicate"]))
        return {"facts": out, "total": len(rows)}
    return cached("facts", 120, build)


def thread_state(evs):
    req = next((e for e in evs if e["type"] == "task.request"), None)
    if not req:
        return "note", False
    replies = [e for e in evs if e["type"] in ("task.reply", "patch.ready")]
    acks = [e for e in evs if e["type"] == "event.ack"]
    if req.get("status") == "superseded" and not replies:
        return "superseded", False
    if replies:
        last = replies[-1]
        after = [a for a in acks if a["seq"] > last["seq"]]
        if any(a.get("status") in ("applied", "failed") for a in after):
            return "closed" if last.get("status") == "ready" else "closed (" + str(last.get("status")) + ")", False
        return "reply " + str(last.get("status")) + ", awaiting ack", True
    if any(a.get("status") == "applied" for a in acks):
        return "closed", False
    if any(a.get("status") == "failed" for a in acks):
        return "failed", False
    if any(a.get("status") == "claimed" for a in acks):
        return "claimed, no reply yet", True
    return "not claimed", True


def api_events(q):
    def build():
        evs = mcp.call("mempalace_event_list", {"limit": 200, "order": "desc"}).get("events", [])
        evs.sort(key=lambda e: e["seq"])
        threads = {}
        for e in evs:
            key = e.get("correlation_id") or e["id"]
            threads.setdefault(key, []).append(e)
        out = []
        for key, es in threads.items():
            state, is_open = thread_state(es)
            req = next((e for e in es if e["type"] == "task.request"), es[0])
            out.append({"id": key, "topic": req.get("topic") or key, "stream": req.get("stream"),
                        "from": req.get("from_agent"), "to": req.get("to_agent"),
                        "state": state, "open": is_open, "started": es[0]["created_at"],
                        "last": es[-1]["created_at"], "events": es})
        out.sort(key=lambda t: (not t["open"], t["last"]), reverse=False)
        out.sort(key=lambda t: t["last"], reverse=True)
        out.sort(key=lambda t: not t["open"])
        return {"threads": out, "events": len(evs), "open": sum(t["open"] for t in out)}
    return cached("events", 0 if q.get("fresh") else 20, build)


def api_artifact(q):
    return mcp.call("mempalace_artifact_get", {"artifact_id": q.get("id")})


ROUTES = {"/api/overview": api_overview, "/api/search": api_search, "/api/drawers": api_drawers,
          "/api/drawer": api_drawer, "/api/facts": api_facts, "/api/events": api_events,
          "/api/artifact": api_artifact}
OK_HOSTS = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}


class Handler(BaseHTTPRequestHandler):
    server_version = "palace-pane"

    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self' 'unsafe-inline'; img-src 'self' data:")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.headers.get("Host") not in OK_HOSTS:
            return self._send(403, {"error": "host not allowed"})
        u = urlparse(self.path)
        if u.path in ("/", "/index.html"):
            with open(os.path.join(HERE, "index.html"), "rb") as f:
                return self._send(200, f.read(), "text/html")
        fn = ROUTES.get(u.path)
        if not fn:
            return self._send(404, {"error": "not found"})
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        try:
            self._send(200, fn(q))
        except Exception as e:  # report, never leak the token (it is not in any message)
            self._send(502, {"error": type(e).__name__ + ": " + str(e)[:300]})


if __name__ == "__main__":
    mcp = MCP()
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print(f"palace-pane on http://127.0.0.1:{PORT}  (read-only, MCP {MCP_URL})", flush=True)

    def warm_up():
        # The first connection of a fresh process can stall (macOS network permission check);
        # do it now so the first page load does not wait for it.
        t = time.time()
        try:
            n = mcp.call("mempalace_status").get("total_drawers")
            print(f"palace reachable after {time.time() - t:.1f}s: {n} drawers", flush=True)
        except Exception as e:
            print(f"palace NOT reachable after {time.time() - t:.1f}s: {type(e).__name__}: {e}", flush=True)

    threading.Thread(target=warm_up, daemon=True).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        sys.exit(0)
