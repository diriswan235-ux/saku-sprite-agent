#!/usr/bin/env python3
"""Saku — a personal agent that lives on a Fly.io Sprite.

Stdlib-only. The OpenRouter key never enters the Sprite: model calls go
through the Sprites connector gateway (discovered via sprite-env), which
attaches the BYOK credential outside the Sprite. A direct OPENROUTER_API_KEY
is only honoured for local development outside a Sprite.
"""
import hashlib, hmac, json, os, re, secrets, sqlite3, subprocess, sys, time
import urllib.error, urllib.request
from datetime import datetime, timedelta, timezone
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent
DATA = Path(os.environ.get("SAKU_DATA", ROOT / "data"))
DATA.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA / "saku.db"
MODEL = os.environ.get("SAKU_MODEL", "openrouter/free")
PORT = int(os.environ.get("PORT", "8080"))
MAX_LLM_PER_DAY = int(os.environ.get("SAKU_MAX_LLM_PER_DAY", "40"))
MAX_LLM_PER_WORKSPACE = int(os.environ.get("SAKU_MAX_LLM_PER_WORKSPACE", "12"))
TZ = timezone(timedelta(hours=7))  # Asia/Jakarta, the owner's timezone

# ---------------------------------------------------------------- storage
def db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    return con

def init_db():
    with db() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS items(
          id INTEGER PRIMARY KEY, ws TEXT, kind TEXT, text TEXT,
          amount REAL, due TEXT, done INTEGER DEFAULT 0, created REAL);
        CREATE TABLE IF NOT EXISTS chat(
          id INTEGER PRIMARY KEY, ws TEXT, role TEXT, text TEXT, created REAL);
        CREATE TABLE IF NOT EXISTS llm_calls(day TEXT, ws TEXT, n INTEGER,
          PRIMARY KEY(day, ws));
        CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
        """)

def ws_id(handler):
    c = cookies.SimpleCookie(handler.headers.get("Cookie", ""))
    raw = c["saku_ws"].value if "saku_ws" in c else ""
    if not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", raw or ""):
        raw = secrets.token_urlsafe(24)
        handler._set_cookie = raw
    return hashlib.sha256(raw.encode()).hexdigest()[:32]

def add_item(ws, kind, text, amount=None, due=None):
    with db() as con:
        cur = con.execute(
            "INSERT INTO items(ws,kind,text,amount,due,created) VALUES(?,?,?,?,?,?)",
            (ws, kind, text[:500], amount, due, time.time()))
        return cur.lastrowid

def items(ws, kind=None, open_only=False):
    q = "SELECT * FROM items WHERE ws=?"
    args = [ws]
    if kind: q += " AND kind=?"; args.append(kind)
    if open_only: q += " AND done=0"
    q += " ORDER BY done, COALESCE(due,'9999'), id DESC LIMIT 100"
    with db() as con:
        return [dict(r) for r in con.execute(q, args)]

def state(ws):
    today = datetime.now(TZ).strftime("%Y-%m-%d")
    exps = items(ws, "expense")
    spent_today = sum(e["amount"] or 0 for e in exps
                      if datetime.fromtimestamp(e["created"], TZ).strftime("%Y-%m-%d") == today)
    with db() as con:
        hist = [dict(r) for r in con.execute(
            "SELECT role,text FROM chat WHERE ws=? ORDER BY id DESC LIMIT 30", (ws,))][::-1]
    return {"tasks": items(ws, "task"), "notes": items(ws, "note")[:20],
            "expenses": exps[:20], "spent_today": spent_today,
            "chat": hist, "today": today}

# ------------------------------------------------------- connector gateway
_gateway = {"base": None, "match": "unknown", "checked": 0}

def _find_gateway_url(obj):
    if isinstance(obj, dict):
        for k in ("gateway_base_url", "gateway_url", "gatewayBaseUrl"):
            if isinstance(obj.get(k), str) and obj[k].startswith("http"):
                return obj[k].rstrip("/")
        for v in obj.values():
            r = _find_gateway_url(v)
            if r: return r
    if isinstance(obj, list):
        for v in obj:
            r = _find_gateway_url(v)
            if r: return r
    return None

def discover_gateway(force=False):
    """Find the OpenRouter connector gateway. No key is read or stored."""
    now = time.time()
    if not force and now - _gateway["checked"] < 300:
        return _gateway
    _gateway["checked"] = now
    env = os.environ.get("OPENROUTER_GATEWAY_BASE_URL", "").strip()
    if env:
        _gateway.update(base=env.rstrip("/"), match="connected")
        return _gateway
    for cmd in (["sprite-env", "connectors", "find", "openrouter", "--json"],
                ["/.sprite/bin/sprite-env", "connectors", "find", "openrouter", "--json"]):
        try:
            out = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
            data = json.loads(out.stdout or "{}")
            base = _find_gateway_url(data)
            match = data.get("match") or (data.get("connector") or {}).get("match")
            if base:
                _gateway.update(base=base, match=match or "connected")
                return _gateway
            if match:
                _gateway.update(base=None, match=match)
                return _gateway
        except Exception:
            continue
    for url in ("http://sprite.internal/v1/gateway/list?provider=openrouter",
                "https://api.sprites.dev/v1/gateway/list?provider=openrouter"):
        try:
            with urllib.request.urlopen(url, timeout=5) as r:
                data = json.loads(r.read().decode())
            base = _find_gateway_url(data)
            if base:
                _gateway.update(base=base, match="connected")
                return _gateway
        except Exception:
            continue
    if os.environ.get("OPENROUTER_API_KEY"):  # local dev only, never on Sprite
        _gateway.update(base="https://openrouter.ai/api/v1", match="local-dev")
    else:
        _gateway.update(base=None, match="available")
    return _gateway

def llm_budget_ok(ws):
    day = datetime.now(TZ).strftime("%Y-%m-%d")
    with db() as con:
        total = con.execute("SELECT COALESCE(SUM(n),0) s FROM llm_calls WHERE day=?",
                            (day,)).fetchone()["s"]
        mine = con.execute("SELECT COALESCE(n,0) n FROM llm_calls WHERE day=? AND ws=?",
                           (day, ws)).fetchone()
        mine = mine["n"] if mine else 0
        if total >= MAX_LLM_PER_DAY or mine >= MAX_LLM_PER_WORKSPACE:
            return False
        con.execute("INSERT INTO llm_calls(day,ws,n) VALUES(?,?,1) "
                    "ON CONFLICT(day,ws) DO UPDATE SET n=n+1", (day, ws))
    return True

def call_model(ws, messages):
    gw = discover_gateway()
    if not gw["base"]:
        return None, f"connector {gw['match']}"
    if not llm_budget_ok(ws):
        return None, "daily free-model budget reached"
    base = gw["base"]
    with db() as con:
        row = con.execute("SELECT v FROM meta WHERE k='chat_path'").fetchone()
    cached = row["v"] if row else None
    if base.endswith("/api/v1"):
        paths = ["/chat/completions"]
    elif cached:
        paths = [cached]
    else:
        paths = ["/v1/chat/completions", "/api/v1/chat/completions", "/chat/completions"]
    payload = json.dumps({"model": MODEL, "messages": messages,
                          "max_tokens": 700, "temperature": 0.6}).encode()
    last = "no path worked"
    for path in paths:
        req = urllib.request.Request(base + path, data=payload, method="POST",
                                     headers={"Content-Type": "application/json",
                                              "Accept-Encoding": "identity"})
        if gw["match"] == "local-dev":
            req.add_header("Authorization", "Bearer " + os.environ["OPENROUTER_API_KEY"])
        # On a Sprite: deliberately NO Authorization header. The connector
        # gateway identifies the Sprite and attaches the BYOK key outside it.
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                try:
                    raw = r.read()
                except Exception as e:  # chunked proxy may truncate the tail
                    raw = getattr(e, "partial", b"") or b""
                    if not raw:
                        raise
                data = json.loads(raw.decode())
            msg = data["choices"][0]["message"]
            text = (msg.get("content") or msg.get("reasoning") or "").strip()
            if not text:
                raise ValueError("empty model reply")
            with db() as con:
                con.execute("INSERT INTO meta(k,v) VALUES('chat_path',?) "
                            "ON CONFLICT(k) DO UPDATE SET v=excluded.v", (path,))
            return text, data.get("model", MODEL)
        except urllib.error.HTTPError as e:
            last = f"HTTP {e.code} on {path}"
            if e.code not in (404, 405):
                break
        except Exception as e:  # network, parse, shape
            last = f"{type(e).__name__}: {e}"
            break
    return None, last

# ------------------------------------------------------------------- agent
AMOUNT = re.compile(r"(?:rp\.?\s*)?(\d+(?:[.,]\d+)?)\s*(rb|ribu|k|jt|juta)?\b", re.I)

def parse_amount(text):
    m = AMOUNT.search(text.replace(".", "").replace(",", ".") if False else text)
    if not m: return None
    val = float(m.group(1).replace(",", "."))
    unit = (m.group(2) or "").lower()
    if unit in ("rb", "ribu", "k"): val *= 1_000
    if unit in ("jt", "juta"): val *= 1_000_000
    return val

def fmt_rp(v):
    return "Rp" + f"{v:,.0f}".replace(",", ".")

def brief(ws):
    st = state(ws)
    open_tasks = [t for t in st["tasks"] if not t["done"]]
    lines = [f"Brief {st['today']} (WIB): {len(open_tasks)} tugas terbuka, "
             f"pengeluaran hari ini {fmt_rp(st['spent_today'])}."]
    for t in open_tasks[:5]:
        lines.append(f"• #{t['id']} {t['text']}" + (f" (due {t['due']})" if t["due"] else ""))
    if st["notes"]:
        lines.append("Catatan terakhir: " + st["notes"][0]["text"])
    return "\n".join(lines)

def local_intent(ws, text):
    """Deterministic personal-agent actions; returns reply or None for LLM."""
    low = text.strip().lower()
    m = re.match(r"(?:tambah(?:kan)?\s+)?(?:tugas|todo|task)[:\s]+(.+)", low)
    if m or low.startswith(("ingatkan ", "remind ")):
        body = (m.group(1) if m else re.sub(r"^(ingatkan|remind)\s+", "", low)).strip()
        due = None
        dm = re.search(r"\b(besok|tomorrow)\b", body)
        if dm:
            due = (datetime.now(TZ) + timedelta(days=1)).strftime("%Y-%m-%d")
            body = re.sub(r"\b(besok|tomorrow)\b", "", body).strip(" ,")
        dm = re.search(r"\b(\d{4}-\d{2}-\d{2})\b", body)
        if dm: due, body = dm.group(1), body.replace(dm.group(1), "").strip(" ,")
        i = add_item(ws, "task", body, due=due)
        return f"Siap, tugas #{i} disimpan di Sprite: “{body}”" + (f" — due {due}." if due else ".")
    m = re.match(r"(?:selesai|done|beres)\s+#?(\d+)", low)
    if m:
        with db() as con:
            cur = con.execute("UPDATE items SET done=1 WHERE ws=? AND id=? AND kind='task'",
                              (ws, int(m.group(1))))
        return f"Tugas #{m.group(1)} ditandai selesai. 🎉" if cur.rowcount else "Tugas itu ga ketemu di saku ini."
    m = re.match(r"(?:catat|catatan|note|ingat)[:\s]+(.+)", low)
    if m:
        i = add_item(ws, "note", m.group(1).strip())
        return f"Dicatat sebagai catatan #{i}. Ga bakal lupa, disk Sprite persisten."
    m = re.match(r"(?:pengeluaran|keluar|beli|bayar|spent)[:\s]+(.+)", low)
    if m:
        body = m.group(1).strip()
        amount = parse_amount(body)
        if amount:
            i = add_item(ws, "expense", body, amount=amount)
            return f"Pengeluaran #{i} {fmt_rp(amount)} dicatat. Total hari ini {fmt_rp(state(ws)['spent_today'])}."
        return "Nominalnya berapa? Contoh: `pengeluaran kopi 25rb`."
    if low in ("brief", "ringkasan", "hari ini", "summary", "status"):
        return brief(ws)
    if low in ("help", "bantuan", "?"):
        return ("Coba: `tugas beli tiket besok` • `selesai 3` • `catat ide …` • "
                "`pengeluaran kopi 25rb` • `brief` — atau ngobrol bebas, otakku lewat "
                "OpenRouter connector (key-nya ga pernah masuk Sprite).")
    return None

def agent_reply(ws, text):
    reply = local_intent(ws, text)
    if reply:
        return reply, "local"
    st = state(ws)
    context = {
        "today_wib": st["today"],
        "open_tasks": [t["text"] for t in st["tasks"] if not t["done"]][:10],
        "recent_notes": [n["text"] for n in st["notes"][:5]],
        "spent_today_idr": st["spent_today"],
    }
    messages = [
        {"role": "system", "content":
         "You are Saku, a warm, concise personal agent living on a Fly.io Sprite. "
         "Reply in the user's language (default informal Indonesian). Use the "
         "personal context when relevant; never invent stored facts. Suggest a "
         "concrete next step. Context JSON: " + json.dumps(context, ensure_ascii=False)},
    ] + [{"role": h["role"], "content": h["text"]} for h in st["chat"][-8:]] + \
        [{"role": "user", "content": text}]
    answer, info = call_model(ws, messages)
    if answer:
        return answer, info
    return ("Otakku lagi ga nyambung (" + info + "), tapi memori lokal tetap jalan. "
            "Coba `brief` atau `help`.\n\n" + brief(ws)), "fallback"

# -------------------------------------------------------------------- http
class Handler(BaseHTTPRequestHandler):
    _set_cookie = None
    def log_message(self, *a):  # keep service logs clean, no user text
        sys.stderr.write("%s %s\n" % (self.command, urlparse(self.path).path))
    def _send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        if self._set_cookie:
            self.send_header("Set-Cookie",
                f"saku_ws={self._set_cookie}; Path=/; HttpOnly; SameSite=Lax; Max-Age=31536000")
            self._set_cookie = None
        self.end_headers()
        self.wfile.write(data)
    def do_GET(self):
        path = urlparse(self.path).path
        ws = ws_id(self)
        if path == "/":
            return self._send(200, (ROOT / "index.html").read_bytes(), "text/html")
        if path == "/api/state":
            return self._send(200, state(ws))
        if path == "/api/status":
            gw = discover_gateway()
            return self._send(200, {"agent": "Saku", "model": MODEL,
                "connector": "openrouter", "connector_match": gw["match"],
                "key_on_sprite": False, "storage": "sqlite on Sprite disk"})
        if path == "/healthz":
            return self._send(200, {"ok": True})
        return self._send(404, {"error": "not found"})
    def do_POST(self):
        path = urlparse(self.path).path
        ws = ws_id(self)
        try:
            length = min(int(self.headers.get("Content-Length", 0)), 20000)
            body = json.loads(self.rfile.read(length) or b"{}")
        except Exception:
            return self._send(400, {"error": "bad json"})
        if path == "/api/chat":
            text = str(body.get("message", "")).strip()[:2000]
            if not text:
                return self._send(400, {"error": "empty message"})
            with db() as con:
                con.execute("INSERT INTO chat(ws,role,text,created) VALUES(?,?,?,?)",
                            (ws, "user", text, time.time()))
            reply, via = agent_reply(ws, text)
            with db() as con:
                con.execute("INSERT INTO chat(ws,role,text,created) VALUES(?,?,?,?)",
                            (ws, "assistant", reply, time.time()))
            return self._send(200, {"reply": reply, "via": via, "state": state(ws)})
        if path == "/api/wipe":
            with db() as con:
                con.execute("DELETE FROM items WHERE ws=?", (ws,))
                con.execute("DELETE FROM chat WHERE ws=?", (ws,))
            return self._send(200, {"ok": True, "state": state(ws)})
        return self._send(404, {"error": "not found"})

if __name__ == "__main__":
    init_db()
    print(f"Saku listening on :{PORT}, data={DATA}, model={MODEL}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
