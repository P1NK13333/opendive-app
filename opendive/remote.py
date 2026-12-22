"""iPad / phone remote: a tiny token-protected web app served on your local network.

Open the URL (or scan the QR code) in Safari on the iPad, then talk to it (use the keyboard's
dictation mic) or type. Your computer does the work, and the iPad shows its screen live.
Tap the live screen to click there directly.
"""
from __future__ import annotations

import hmac
import io
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable
from urllib.parse import parse_qs, urlparse

PAGE = """<!doctype html>
<html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<title>OpenDive</title>
<style>
  :root { color-scheme: dark; }
  body { margin:0; background:#111214; color:#f2f2f2; font:16px -apple-system, system-ui, sans-serif;
         display:flex; flex-direction:column; height:100vh; height:100dvh; }
  header { display:flex; align-items:center; gap:10px; padding:12px 16px calc(8px) 16px;
           padding-top:max(12px, env(safe-area-inset-top)); }
  #dot { width:10px; height:10px; border-radius:50%; background:#6ee7a8; flex:none; }
  #status { font-weight:600; flex:1; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
  button { font:inherit; color:inherit; border:0; border-radius:12px; padding:10px 16px; background:#2a2b30; }
  #stop { background:#5a2328; display:none; }
  #screenWrap { flex:1; min-height:0; display:flex; align-items:center; justify-content:center; padding:0 12px; position:relative; }
  #screen { max-width:100%; max-height:100%; border-radius:12px; box-shadow:0 4px 30px #0008; touch-action:manipulation; }
  #msg { padding:8px 16px; color:#d0d0d0; min-height:1.4em; }
  #ask { display:none; padding:8px 16px; gap:10px; align-items:center; }
  #ask span { flex:1; }
  #yes { background:#3b82f6; font-weight:600; }
  form { display:flex; gap:8px; padding:8px 12px; padding-bottom:max(12px, env(safe-area-inset-bottom)); }
  input { flex:1; font:inherit; color:inherit; background:#1e1f23; border:1px solid #33343a; border-radius:14px; padding:12px 14px; }
  .hint { font-size:12px; color:#888; padding:0 16px 4px; }
  .tap { position:absolute; width:30px; height:30px; margin:-15px 0 0 -15px; border:3px solid #5b7cfa; border-radius:50%; pointer-events:none; animation:fade .8s forwards; }
  @keyframes fade { to { transform:scale(2); opacity:0 } }
</style></head>
<body>
<header><div id="dot"></div><div id="status">Connecting…</div>
  <button id="stop">■ Stop</button><button id="new" title="New conversation">↺</button></header>
<div id="screenWrap"><img id="screen" alt="Your computer's screen"></div>
<div id="msg"></div>
<div id="ask"><span id="q"></span><button id="no">No</button><button id="yes">Yes, go ahead</button></div>
<div class="hint">Tap the 🎤 on the keyboard to talk · tap the screen to click there</div>
<form id="f"><input id="t" placeholder="Ask, or tell me what to do…" autocomplete="off" enterkeyhint="send"><button>Send</button></form>
<script>
const T = new URLSearchParams(location.search).get("t") || "";
const api = (p, body) => fetch(p + (p.includes("?") ? "&" : "?") + "t=" + encodeURIComponent(T),
  body === undefined ? {} : {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(body)});
const $ = id => document.getElementById(id);
let busy = false;
function refreshScreen() {
  const img = new Image();
  img.onload = () => { $("screen").src = img.src; setTimeout(refreshScreen, busy ? 350 : 900); };
  img.onerror = () => setTimeout(refreshScreen, 2000);
  img.src = "/screen.jpg?t=" + encodeURIComponent(T) + "&_=" + Date.now();
}
async function poll() {
  try {
    const s = await (await api("/state")).json();
    busy = s.working;
    $("status").textContent = s.status || "Ready";
    $("msg").textContent = s.message || "";
    $("stop").style.display = s.working ? "block" : "none";
    $("dot").style.background = s.working ? "#60a5fa" : "#6ee7a8";
    $("ask").style.display = s.question ? "flex" : "none";
    $("q").textContent = s.question || "";
  } catch (e) { $("status").textContent = "Can't reach your computer"; }
  setTimeout(poll, 600);
}
$("f").onsubmit = e => { e.preventDefault(); const v = $("t").value.trim(); if (v) { api("/say", {text:v}); $("t").value=""; $("t").blur(); } };
$("stop").onclick = () => api("/stop", {});
$("new").onclick = () => api("/new", {});
$("yes").onclick = () => api("/answer", {yes:true});
$("no").onclick = () => api("/answer", {yes:false});
$("screen").onclick = e => {
  const r = e.target.getBoundingClientRect();
  const x = (e.clientX - r.left) / r.width, y = (e.clientY - r.top) / r.height;
  api("/click", {x, y});
  const d = document.createElement("div"); d.className = "tap";
  d.style.left = (e.clientX - $("screenWrap").getBoundingClientRect().left) + "px";
  d.style.top = (e.clientY - $("screenWrap").getBoundingClientRect().top) + "px";
  $("screenWrap").appendChild(d); setTimeout(() => d.remove(), 900);
};
refreshScreen(); poll();
</script></body></html>"""


def lan_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))   # no packet is sent; picks the LAN interface
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


class RemoteServer:
    def __init__(self, token: str, port: int,
                 get_state: Callable[[], dict],
                 on_say: Callable[[str], None],
                 on_stop: Callable[[], None],
                 on_new: Callable[[], None],
                 on_answer: Callable[[bool], None],
                 on_click: Callable[[float, float], None],
                 grab_jpeg: Callable[[], bytes]):
        self.token = token
        self.port = port
        self.cb = dict(get_state=get_state, on_say=on_say, on_stop=on_stop, on_new=on_new,
                       on_answer=on_answer, on_click=on_click, grab_jpeg=grab_jpeg)
        self.httpd: ThreadingHTTPServer | None = None

    @property
    def url(self) -> str:
        return f"http://{lan_ip()}:{self.port}/?t={self.token}"

    def start(self) -> None:
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _authed(self) -> bool:
                q = parse_qs(urlparse(self.path).query)
                given = (q.get("t") or [""])[0]
                if hmac.compare_digest(given.encode(), server.token.encode()):
                    return True
                self.send_response(403)
                self.end_headers()
                self.wfile.write(b"Forbidden: open the link shown in OpenDive (it contains a secret token).")
                return False

            def _send(self, code: int, body: bytes, ctype: str):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if not self._authed():
                    return
                path = urlparse(self.path).path
                if path == "/":
                    self._send(200, PAGE.encode(), "text/html; charset=utf-8")
                elif path == "/state":
                    self._send(200, json.dumps(server.cb["get_state"]()).encode(), "application/json")
                elif path == "/screen.jpg":
                    try:
                        self._send(200, server.cb["grab_jpeg"](), "image/jpeg")
                    except Exception as e:
                        self._send(500, str(e).encode(), "text/plain")
                else:
                    self._send(404, b"", "text/plain")

            def do_POST(self):
                if not self._authed():
                    return
                n = min(int(self.headers.get("Content-Length") or 0), 64_000)
                try:
                    data = json.loads(self.rfile.read(n) or b"{}")
                except ValueError:
                    data = {}
                path = urlparse(self.path).path
                if path == "/say" and str(data.get("text", "")).strip():
                    server.cb["on_say"](str(data["text"])[:2000])
                elif path == "/stop":
                    server.cb["on_stop"]()
                elif path == "/new":
                    server.cb["on_new"]()
                elif path == "/answer":
                    server.cb["on_answer"](bool(data.get("yes")))
                elif path == "/click":
                    try:
                        x, y = float(data["x"]), float(data["y"])
                    except (KeyError, TypeError, ValueError):
                        return self._send(400, b"x,y required", "text/plain")
                    if 0 <= x <= 1 and 0 <= y <= 1:
                        server.cb["on_click"](x, y)
                else:
                    return self._send(404, b"", "text/plain")
                self._send(200, b'{"ok":true}', "application/json")

        self.httpd = ThreadingHTTPServer(("0.0.0.0", self.port), Handler)
        self.httpd.daemon_threads = True
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def stop(self) -> None:
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()
            self.httpd = None


def qr_png(text: str) -> bytes:
    import qrcode
    img = qrcode.make(text, box_size=8, border=2)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()
