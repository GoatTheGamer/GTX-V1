"""Miracle VM1 - the web panel.

A small aiohttp application that runs inside the bot process and gives every
machine a browser control room:

* **Dashboard** - the whole fleet for staff, your own machines for a member.
* **Machines** - one card per machine: spec, state, expiry and power buttons.
* **Console** - a real xterm.js terminal wired to a live shell *inside* the
  guest (over SSH), so it is the actual machine, not the container around it.
* **Help** - how to sign in and what everything does.

Sign-in is a username and a password, nothing else:

* username ``root`` (or the machine name / hostname) with that machine's root
  password opens exactly that machine;
* the staff account from ``PANEL_USERNAME`` / ``PANEL_PASSWORD`` opens the
  whole fleet.

The panel is only started when ``PANEL_PASSWORD`` is set, and every request is
checked against an in-memory session token held in an HttpOnly cookie.
"""

from __future__ import annotations

import asyncio
import contextlib
import html
import json
import logging
import secrets
import socket
import time
from dataclasses import dataclass
from datetime import timedelta
from string import Template
from typing import TYPE_CHECKING, Optional

from aiohttp import WSMsgType, web

from core.docker_manager import VPSRuntimeError
from core.store import VPS
from core.utils import human_delta, utcnow

if TYPE_CHECKING:  # pragma: no cover
    from bot import MiracleVM

log = logging.getLogger("miracle.panel")

COOKIE_NAME = "miracle_panel"
SESSION_SECONDS = 12 * 3600


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------
def _esc(value: object) -> str:
    return html.escape(str(value), quote=True)


def _ram(mb: int) -> str:
    return f"{mb / 1024:g} GB" if mb >= 1024 else f"{mb} MB"


def _ago(when) -> str:
    if when is None:
        return "unknown"
    return human_delta(utcnow() - when) + " ago"


def _state(vps: VPS, status: str) -> tuple[str, str]:
    """(css class, human label) for a machine."""
    if vps.is_suspended or status == "paused":
        return "warn", "SUSPENDED"
    if status == "running":
        return "ok", "RUNNING"
    if status in {"restarting", "created"}:
        return "busy", "BOOTING"
    return "off", "OFFLINE"


CSS = """
:root{
  --bg:#070a13;--bg2:#0c1220;--card:rgba(255,255,255,.045);
  --line:rgba(255,255,255,.09);--text:#e9eefb;--dim:#8d9ab7;
  --cyan:#38e8ff;--violet:#8b7bff;--gold:#ffd166;--green:#3ddc97;--red:#ff5c7a;
}
*{box-sizing:border-box}
html,body{margin:0;min-height:100%}
body{
  font-family:ui-sans-serif,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;
  color:var(--text);background:
    radial-gradient(1100px 600px at 12% -10%,rgba(56,232,255,.16),transparent 60%),
    radial-gradient(900px 520px at 92% 0%,rgba(139,123,255,.18),transparent 55%),
    radial-gradient(700px 500px at 50% 120%,rgba(61,220,151,.10),transparent 60%),
    linear-gradient(180deg,var(--bg) 0%,var(--bg2) 100%);
  background-attachment:fixed;
}
a{color:var(--cyan);text-decoration:none}
a:hover{text-decoration:underline}
.wrap{max-width:1180px;margin:0 auto;padding:24px 20px 64px}
.top{display:flex;align-items:center;justify-content:space-between;gap:16px;
  padding:14px 18px;border:1px solid var(--line);border-radius:18px;
  background:linear-gradient(120deg,rgba(255,255,255,.06),rgba(255,255,255,.02));
  backdrop-filter:blur(14px);position:sticky;top:14px;z-index:20}
.brand{display:flex;align-items:center;gap:12px;font-weight:800;letter-spacing:.14em;font-size:13px}
.brand .dot{width:10px;height:10px;border-radius:50%;background:var(--green);
  box-shadow:0 0 0 0 rgba(61,220,151,.6);animation:pulse 2.4s infinite}
@keyframes pulse{0%{box-shadow:0 0 0 0 rgba(61,220,151,.5)}70%{box-shadow:0 0 0 12px rgba(61,220,151,0)}100%{box-shadow:0 0 0 0 rgba(61,220,151,0)}}
.nav{display:flex;gap:6px;flex-wrap:wrap}
.nav a{padding:9px 14px;border-radius:12px;font-size:13px;color:var(--dim);
  border:1px solid transparent;transition:.18s}
.nav a:hover{color:var(--text);background:rgba(255,255,255,.05);text-decoration:none}
.nav a.active{color:#04121a;background:linear-gradient(120deg,var(--cyan),var(--violet));
  font-weight:700;border-color:transparent}
.who{font-size:12px;color:var(--dim);text-align:right;line-height:1.5}
h1{font-size:28px;margin:26px 0 6px;letter-spacing:-.02em}
h2{font-size:15px;letter-spacing:.16em;text-transform:uppercase;color:var(--dim);margin:34px 0 12px}
p.lead{color:var(--dim);margin:0 0 18px;font-size:14px}
.grid{display:grid;gap:16px;grid-template-columns:repeat(auto-fill,minmax(320px,1fr))}
.card{border:1px solid var(--line);border-radius:20px;padding:20px;
  background:linear-gradient(150deg,rgba(255,255,255,.07),rgba(255,255,255,.02));
  position:relative;overflow:hidden;transition:.2s}
.card:hover{transform:translateY(-2px);border-color:rgba(56,232,255,.35)}
.card:before{content:"";position:absolute;inset:0 auto auto 0;height:2px;width:100%;
  background:linear-gradient(90deg,var(--cyan),var(--violet),transparent);opacity:.7}
.card h3{margin:0 0 4px;font-size:18px;letter-spacing:-.01em}
.card .sub{color:var(--dim);font-size:12px;margin-bottom:14px}
.pill{display:inline-flex;align-items:center;gap:7px;font-size:11px;font-weight:800;
  letter-spacing:.12em;padding:5px 11px;border-radius:999px;border:1px solid var(--line)}
.pill.ok{color:var(--green);background:rgba(61,220,151,.10);border-color:rgba(61,220,151,.35)}
.pill.warn{color:var(--gold);background:rgba(255,209,102,.10);border-color:rgba(255,209,102,.35)}
.pill.off{color:var(--red);background:rgba(255,92,122,.10);border-color:rgba(255,92,122,.35)}
.pill.busy{color:var(--cyan);background:rgba(56,232,255,.10);border-color:rgba(56,232,255,.35)}
.kv{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px;margin:14px 0}
.kv div{font-size:12px;color:var(--dim)}
.kv b{display:block;color:var(--text);font-size:14px;font-weight:600;margin-top:3px}
.bar{height:7px;border-radius:99px;background:rgba(255,255,255,.07);overflow:hidden;margin:7px 0 2px}
.bar span{display:block;height:100%;border-radius:99px;
  background:linear-gradient(90deg,var(--cyan),var(--violet));animation:grow 1.1s ease}
@keyframes grow{from{width:0}}
.actions{display:flex;gap:8px;flex-wrap:wrap;margin-top:16px}
.btn{appearance:none;border:1px solid var(--line);background:rgba(255,255,255,.05);
  color:var(--text);padding:10px 14px;border-radius:12px;font-size:12px;font-weight:700;
  letter-spacing:.06em;cursor:pointer;transition:.18s;text-decoration:none;display:inline-block}
.btn:hover{background:rgba(255,255,255,.11);text-decoration:none;transform:translateY(-1px)}
.btn.primary{background:linear-gradient(120deg,var(--cyan),var(--violet));color:#04121a;border:0}
.btn.danger{color:var(--red);border-color:rgba(255,92,122,.4)}
.btn.ghost{color:var(--dim)}
table{width:100%;border-collapse:collapse;font-size:14px}
th{text-align:left;font-size:11px;letter-spacing:.14em;text-transform:uppercase;
  color:var(--dim);padding:10px 12px;border-bottom:1px solid var(--line)}
td{padding:12px;border-bottom:1px solid rgba(255,255,255,.05)}
tr:hover td{background:rgba(255,255,255,.03)}
.mono{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}
.muted{color:var(--dim)}
.login{min-height:100vh;display:flex;align-items:center;justify-content:center;padding:24px}
.login-card{width:100%;max-width:420px;border:1px solid var(--line);border-radius:24px;
  padding:34px;background:linear-gradient(160deg,rgba(255,255,255,.08),rgba(255,255,255,.02));
  box-shadow:0 30px 80px rgba(0,0,0,.45);position:relative;overflow:hidden}
.login-card:before{content:"";position:absolute;inset:-40% 40% 60% -20%;
  background:radial-gradient(circle,rgba(56,232,255,.22),transparent 60%)}
.login-card h1{font-size:22px;margin:0 0 4px}
.login-card p.lead{margin-bottom:22px}
label{display:block;font-size:11px;letter-spacing:.16em;text-transform:uppercase;
  color:var(--dim);margin:16px 0 7px}
input{width:100%;padding:13px 14px;border-radius:12px;border:1px solid var(--line);
  background:rgba(0,0,0,.35);color:var(--text);font-size:14px;outline:none}
input:focus{border-color:rgba(56,232,255,.6);box-shadow:0 0 0 3px rgba(56,232,255,.12)}
button.submit{width:100%;margin-top:22px;padding:14px;border:0;border-radius:12px;
  background:linear-gradient(120deg,var(--cyan),var(--violet));color:#04121a;
  font-weight:800;letter-spacing:.08em;cursor:pointer;font-size:13px}
.error{border:1px solid rgba(255,92,122,.4);background:rgba(255,92,122,.12);
  color:#ffb3c1;padding:11px 13px;border-radius:12px;font-size:13px;margin-bottom:6px}
.term-shell{border:1px solid var(--line);border-radius:18px;overflow:hidden;
  background:#05070d;box-shadow:0 24px 70px rgba(0,0,0,.5)}
.term-bar{display:flex;align-items:center;gap:10px;padding:10px 14px;
  border-bottom:1px solid var(--line);background:rgba(255,255,255,.03);font-size:12px;color:var(--dim)}
.term-bar .lights{display:flex;gap:6px}
.term-bar .lights i{width:10px;height:10px;border-radius:50%;display:block}
#terminal{height:64vh;min-height:420px;padding:10px 12px}
.hint{font-size:12px;color:var(--dim);margin-top:12px;line-height:1.7}
.tag{font-size:11px;letter-spacing:.1em;text-transform:uppercase;color:var(--dim)}
.spec{display:flex;gap:10px;flex-wrap:wrap;margin:10px 0 4px}
.spec span{padding:7px 11px;border-radius:10px;background:rgba(255,255,255,.05);
  border:1px solid var(--line);font-size:12px;color:var(--text)}
footer{margin-top:48px;color:var(--dim);font-size:12px;text-align:center;line-height:1.8}
"""

PAGE = Template(
    """<!doctype html>
<html lang="en"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>$title · Miracle VM1</title>
<style>$css</style>
$head
</head><body>
<div class="wrap">
  <header class="top">
    <div class="brand"><span class="dot"></span> MIRACLE VM1</div>
    <nav class="nav">$nav</nav>
    <div class="who">$who</div>
  </header>
  $body
  <footer>Miracle VM1 · premium KVM machines · console is a real shell inside the guest<br>
  <span class="muted">sessions expire after 12 hours · sign out when you are done</span></footer>
</div>
$scripts
</body></html>"""
)

LOGIN = Template(
    """<!doctype html>
<html lang="en"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Sign in · Miracle VM1</title>
<style>$css</style>
</head><body>
<div class="login">
  <div class="login-card">
    <div class="tag">Miracle VM1</div>
    <h1>Control room</h1>
    <p class="lead">Sign in with <span class="mono">root</span> and your machine's
    password, or with the staff account.</p>
    $error
    <form method="post" action="/login">
      <label for="u">Username</label>
      <input id="u" name="username" autocomplete="username" autofocus required>
      <label for="p">Password</label>
      <input id="p" name="password" type="password" autocomplete="current-password" required>
      <button class="submit" type="submit">ENTER THE CONSOLE</button>
    </form>
    <p class="hint">Credentials are the ones from Discord - run <span class="mono">password</span>
    in the server to have them sent to your DMs.</p>
  </div>
</div>
</body></html>"""
)

CONSOLE_JS = Template(
    """<script src="https://cdn.jsdelivr.net/npm/@xterm/xterm@5.5.0/lib/xterm.min.js"></script>
<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/@xterm/xterm@5.5.0/css/xterm.min.css">
<script src="https://cdn.jsdelivr.net/npm/@xterm/addon-fit@0.10.0/lib/addon-fit.min.js"></script>
<script>
(function(){
  var mount = document.getElementById('terminal');
  if(!window.Terminal){
    mount.innerHTML = '<p style="color:#ff9db0;padding:20px">The terminal library could not load. '
      + 'Check that this server can reach cdn.jsdelivr.net.</p>';
    return;
  }
  var term = new Terminal({
    cursorBlink:true,
    fontSize:14,
    fontFamily:'ui-monospace,SFMono-Regular,Menlo,Consolas,monospace',
    theme:{background:'#05070d',foreground:'#e9eefb',cursor:'#38e8ff',
      selectionBackground:'rgba(56,232,255,.28)',black:'#0b1018',brightBlack:'#5b6a86',
      red:'#ff5c7a',green:'#3ddc97',yellow:'#ffd166',blue:'#6ea8ff',
      magenta:'#8b7bff',cyan:'#38e8ff',white:'#e9eefb'}
  });
  var fit = new FitAddon.FitAddon();
  term.loadAddon(fit);
  term.open(mount);
  fit.fit();
  term.focus();

  var proto = location.protocol === 'https:' ? 'wss://' : 'ws://';
  var name = $name_json;
  var ws = new WebSocket(proto + location.host + '/ws/' + encodeURIComponent(name));

  function send(obj){ if(ws.readyState === 1){ ws.send(JSON.stringify(obj)); } }

  ws.onopen = function(){
    fit.fit();
    send({type:'resize', cols:term.cols, rows:term.rows});
    setStatus('connected', '#3ddc97');
  };
  ws.onmessage = function(event){
    var payload = event.data;
    try{
      var parsed = JSON.parse(payload);
      if(parsed && parsed.type === 'error'){ term.write('\\r\\n\\x1b[31m' + parsed.data + '\\x1b[0m\\r\\n'); return; }
      if(parsed && parsed.type === 'output'){ term.write(parsed.data); return; }
    }catch(e){}
    term.write(payload);
  };
  ws.onclose = function(){
    setStatus('disconnected', '#ff5c7a');
    term.write('\\r\\n\\x1b[33m[ connection closed - reload the page to reconnect ]\\x1b[0m\\r\\n');
  };
  ws.onerror = function(){ setStatus('error', '#ff5c7a'); };

  function setStatus(text, colour){
    var el = document.getElementById('term-status');
    if(el){ el.textContent = text; el.style.color = colour; }
  }

  term.onData(function(data){ send({type:'input', data:data}); });
  window.addEventListener('resize', function(){
    fit.fit();
    send({type:'resize', cols:term.cols, rows:term.rows});
  });
  mount.addEventListener('click', function(){ term.focus(); });
})();
</script>"""
)


@dataclass
class PanelSession:
    token: str
    kind: str  # "admin" | "vps"
    vps: str = ""
    label: str = ""
    created: float = 0.0

    @property
    def expired(self) -> bool:
        return (time.time() - self.created) > SESSION_SECONDS


class PanelServer:
    """The aiohttp application behind the web panel."""

    def __init__(self, bot: "MiracleVM") -> None:
        self.bot = bot
        self.runner: Optional[web.AppRunner] = None
        self.site: Optional[web.TCPSite] = None
        self.sessions: dict[str, PanelSession] = {}
        self.bound_port = 0

    # ------------------------------------------------------------- lifecycle
    @property
    def running(self) -> bool:
        return self.site is not None

    @property
    def address(self) -> str:
        settings = self.bot.settings
        return f"http://{settings.panel_host}:{self.bound_port or settings.panel_port}"

    def build_app(self) -> web.Application:
        """The aiohttp application (also used by the offline tests)."""
        app = web.Application()
        app.add_routes(
            [
                web.get("/", self.handle_root),
                web.get("/login", self.handle_login_page),
                web.post("/login", self.handle_login_post),
                web.get("/logout", self.handle_logout),
                web.get("/dashboard", self.handle_dashboard),
                web.get("/machines", self.handle_machines),
                web.get("/machine/{name}", self.handle_machine),
                web.post("/machine/{name}/action", self.handle_action),
                web.get("/console", self.handle_console_index),
                web.get("/console/{name}", self.handle_console),
                web.get("/api/machine/{name}", self.handle_api_machine),
                web.get("/ws/{name}", self.handle_ws),
                web.get("/help", self.handle_help),
            ]
        )
        return app

    async def start(self) -> None:
        settings = self.bot.settings
        if not settings.panel_enabled:
            log.info("Web panel disabled (PANEL_ENABLED=false)")
            return
        if not settings.panel_password:
            log.warning(
                "Web panel not started: set PANEL_PASSWORD in .env to switch it on"
            )
            return

        app = self.build_app()
        self.runner = web.AppRunner(app, access_log=None)
        await self.runner.setup()
        try:
            self.site = web.TCPSite(self.runner, settings.panel_host, settings.panel_port)
            await self.site.start()
        except OSError as exc:
            log.error("Web panel could not bind %s:%s - %s", settings.panel_host, settings.panel_port, exc)
            self.site = None
            await self.runner.cleanup()
            self.runner = None
            return
        self.bound_port = settings.panel_port
        log.info("Web panel listening on %s", self.address)

    async def stop(self) -> None:
        if self.runner is not None:
            await self.runner.cleanup()
        self.runner = None
        self.site = None
        self.sessions.clear()

    # ------------------------------------------------------------------ auth
    def _lookup(self, username: str, password: str) -> Optional[PanelSession]:
        settings = self.bot.settings
        user = (username or "").strip()
        if not user or not password:
            return None

        if secrets.compare_digest(user, settings.panel_user) and secrets.compare_digest(
            password, settings.panel_password
        ):
            return PanelSession(
                token=secrets.token_urlsafe(32),
                kind="admin",
                label=settings.panel_user,
                created=time.time(),
            )

        wanted = user.lower()
        for vps in self.bot.store.all():
            if not vps.root_pass:
                continue
            names = {"root", vps.name.lower(), (vps.hostname or "").lower()}
            if wanted not in names:
                continue
            if secrets.compare_digest(password, vps.root_pass):
                return PanelSession(
                    token=secrets.token_urlsafe(32),
                    kind="vps",
                    vps=vps.name,
                    label=vps.name,
                    created=time.time(),
                )
        return None

    def _session(self, request: web.Request) -> Optional[PanelSession]:
        token = request.cookies.get(COOKIE_NAME) or ""
        session = self.sessions.get(token)
        if session is None:
            return None
        if session.expired:
            self.sessions.pop(token, None)
            return None
        return session

    def _visible(self, session: PanelSession) -> list[VPS]:
        if session.kind == "admin":
            return sorted(self.bot.store.all(), key=lambda item: item.created_at or "")
        vps = self.bot.store.get(session.vps)
        return [vps] if vps is not None else []

    def _can(self, session: PanelSession, vps: VPS) -> bool:
        return session.kind == "admin" or session.vps == vps.name

    # --------------------------------------------------------------- pages
    def _page(
        self,
        session: PanelSession,
        *,
        title: str,
        body: str,
        active: str = "",
        head: str = "",
        scripts: str = "",
    ) -> web.Response:
        items = [
            ("/dashboard", "Dashboard"),
            ("/machines", "Machines"),
            ("/console", "Console"),
            ("/help", "Help"),
        ]
        nav = "".join(
            f'<a class="{"active" if href == active else ""}" href="{href}">{label}</a>'
            for href, label in items
        )
        who = (
            f'<span class="tag">{_esc(session.label)}</span><br>'
            f'<a href="/logout">sign out</a>'
        )
        return web.Response(
            text=PAGE.substitute(
                title=_esc(title),
                css=CSS,
                head=head,
                nav=nav,
                who=who,
                body=body,
                scripts=scripts,
            ),
            content_type="text/html",
        )

    async def handle_root(self, request: web.Request) -> web.Response:
        session = self._session(request)
        raise web.HTTPFound("/dashboard" if session else "/login")

    async def handle_login_page(self, request: web.Request) -> web.Response:
        if self._session(request):
            raise web.HTTPFound("/dashboard")
        return web.Response(
            text=LOGIN.substitute(css=CSS, error=""), content_type="text/html"
        )

    async def handle_login_post(self, request: web.Request) -> web.Response:
        form = await request.post()
        username = str(form.get("username") or "")
        password = str(form.get("password") or "")
        session = self._lookup(username, password)
        if session is None:
            await asyncio.sleep(0.6)  # slow down guessing
            return web.Response(
                text=LOGIN.substitute(
                    css=CSS,
                    error='<div class="error">Wrong username or password.</div>',
                ),
                content_type="text/html",
                status=401,
            )
        self.sessions[session.token] = session
        response = web.HTTPFound("/dashboard")
        response.set_cookie(
            COOKIE_NAME,
            session.token,
            httponly=True,
            samesite="Lax",
            max_age=SESSION_SECONDS,
        )
        return response

    async def handle_logout(self, request: web.Request) -> web.Response:
        token = request.cookies.get(COOKIE_NAME) or ""
        self.sessions.pop(token, None)
        response = web.HTTPFound("/login")
        response.del_cookie(COOKIE_NAME)
        return response

    def _machine_card(self, vps: VPS, status: str) -> str:
        css, label = _state(vps, status)
        safe = _esc(vps.name)
        expiry = "auto-renew" if vps.renew else (
            f"ends {_esc(vps.expires_at or '?')[:10]}" if vps.expires_at else "no expiry"
        )
        console = (
            f'<a class="btn primary" href="/console/{safe}">OPEN CONSOLE</a>'
            if status == "running" and not vps.is_suspended
            else '<span class="btn ghost">console locked</span>'
        )
        return f"""
        <article class="card" data-machine="{safe}">
          <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:12px">
            <div><h3 class="mono">{safe}</h3>
              <div class="sub">{_esc(vps.hostname or vps.name.lower())} ·
              {_esc(vps.guest_os or vps.distro)}</div></div>
            <span class="pill {css}">{label}</span>
          </div>
          <div class="spec">
            <span>{_ram(vps.ram)} RAM</span><span>{vps.cores} vCPU</span>
            <span>{vps.disk} GB SSD</span>
          </div>
          <div class="kv">
            <div>CPU<b data-k="cpu">-</b></div>
            <div>Memory<b data-k="ram">-</b></div>
            <div>Disk<b data-k="disk">-</b></div>
            <div>Uptime<b data-k="uptime">-</b></div>
          </div>
          <div class="bar"><span data-k="rambar" style="width:4%"></span></div>
          <div class="hint">owner <span class="mono">{vps.owner_id}</span> ·
            created {_ago(vps.created_dt())} · {_esc(expiry)}</div>
          <div class="actions">
            {console}
            <a class="btn" href="/machine/{safe}">DETAILS</a>
            <form method="post" action="/machine/{safe}/action" style="display:inline">
              <input type="hidden" name="action" value="{"resume" if vps.is_suspended else "suspend"}">
              <button class="btn" type="submit">{"RESUME" if vps.is_suspended else "SUSPEND"}</button>
            </form>
            <form method="post" action="/machine/{safe}/action" style="display:inline">
              <input type="hidden" name="action" value="restart">
              <button class="btn danger" type="submit">RESTART</button>
            </form>
          </div>
        </article>"""

    async def handle_dashboard(self, request: web.Request) -> web.Response:
        session = self._session(request)
        if session is None:
            raise web.HTTPFound("/login")
        machines = self._visible(session)
        cards = []
        running = 0
        for vps in machines:
            state = await self.bot.docker.probe(vps)
            if state.status == "running":
                running += 1
            cards.append(self._machine_card(vps, state.status))
        if not machines:
            body = (
                '<h1>Dashboard</h1><p class="lead">No machines yet.</p>'
                '<div class="card"><h3>Nothing to show</h3>'
                '<div class="sub">Ask staff to deploy one with '
                '<span class="mono">create @you</span> in Discord.</div></div>'
            )
        else:
            body = f"""
            <h1>Dashboard</h1>
            <p class="lead">{len(machines)} machine(s) · <b>{running}</b> running · live numbers
            refresh themselves every few seconds.</p>
            <div class="grid">{''.join(cards)}</div>"""
        return self._page(
            session, title="Dashboard", body=body, active="/dashboard", scripts=_LIVE_JS
        )

    async def handle_machines(self, request: web.Request) -> web.Response:
        session = self._session(request)
        if session is None:
            raise web.HTTPFound("/login")
        rows = []
        for vps in self._visible(session):
            state = await self.bot.docker.probe(vps)
            css, label = _state(vps, state.status)
            safe = _esc(vps.name)
            rows.append(
                f"<tr><td class='mono'><a href='/machine/{safe}'>{safe}</a></td>"
                f"<td><span class='pill {css}'>{label}</span></td>"
                f"<td>{_ram(vps.ram)} / {vps.cores} vCPU / {vps.disk} GB</td>"
                f"<td class='mono'>{vps.ssh_port}</td>"
                f"<td class='muted'>{_esc(vps.guest_os or vps.distro)}</td>"
                f"<td class='mono'>{_esc(vps.expires_at or 'auto')[:10]}</td></tr>"
            )
        table = (
            "<div class='card' style='padding:8px 12px'><table><thead><tr>"
            "<th>Machine</th><th>State</th><th>Spec</th><th>Door</th><th>OS</th><th>Expiry</th>"
            "</tr></thead><tbody>" + "".join(rows) + "</tbody></table></div>"
            if rows
            else "<div class='card'><h3>No machines</h3></div>"
        )
        body = f"<h1>Machines</h1><p class='lead'>Every machine this account can control.</p>{table}"
        return self._page(session, title="Machines", body=body, active="/machines")

    async def handle_machine(self, request: web.Request) -> web.Response:
        session = self._session(request)
        if session is None:
            raise web.HTTPFound("/login")
        name = request.match_info["name"]
        vps = self.bot.store.get(name)
        if vps is None or not self._can(session, vps):
            raise web.HTTPForbidden(text="This machine is not on your account.")
        state = await self.bot.docker.probe(vps)
        css, label = _state(vps, state.status)
        safe = _esc(vps.name)
        console = (
            f'<a class="btn primary" href="/console/{safe}">OPEN CONSOLE</a>'
            if state.status == "running" and not vps.is_suspended
            else '<span class="btn ghost">console locked while offline</span>'
        )
        body = f"""
        <h1 class="mono">{safe}</h1>
        <p class="lead">hostname <span class="mono">{_esc(vps.hostname or vps.name.lower())}</span>
          · <span class="pill {css}">{label}</span></p>
        <div class="grid">
          <article class="card">
            <h3>Specification</h3>
            <div class="sub">fixed at build time · change it with <span class="mono">spec</span></div>
            <div class="spec"><span>{_ram(vps.ram)} RAM</span><span>{vps.cores} vCPU</span>
              <span>{vps.disk} GB SSD</span></div>
            <div class="kv">
              <div>CPU<b data-k="cpu">-</b></div>
              <div>Memory<b data-k="ram">-</b></div>
              <div>Disk<b data-k="disk">-</b></div>
              <div>Uptime<b data-k="uptime">-</b></div>
            </div>
            <div class="bar"><span data-k="rambar" style="width:4%"></span></div>
          </article>
          <article class="card">
            <h3>Access</h3>
            <div class="sub">username <span class="mono">root</span> · password from Discord</div>
            <div class="kv">
              <div>Operating system<b>{_esc(vps.guest_os or vps.distro)}</b></div>
              <div>Kernel<b data-k="kernel">-</b></div>
              <div>Node<b>{_esc(vps.node)}</b></div>
              <div>Created<b>{_ago(vps.created_dt())}</b></div>
            </div>
            <div class="actions">{console}</div>
          </article>
        </div>
        <h2>Power</h2>
        <div class="card">
          <div class="actions" style="margin-top:0">
            <form method="post" action="/machine/{safe}/action">
              <input type="hidden" name="action" value="restart">
              <button class="btn" type="submit">RESTART</button></form>
            <form method="post" action="/machine/{safe}/action">
              <input type="hidden" name="action" value="{"resume" if vps.is_suspended else "suspend"}">
              <button class="btn" type="submit">{"RESUME" if vps.is_suspended else "SUSPEND"}</button></form>
            <form method="post" action="/machine/{safe}/action">
              <input type="hidden" name="action" value="stop">
              <button class="btn danger" type="submit">POWER OFF</button></form>
          </div>
          <p class="hint">Suspending freezes the machine in place - memory, disk and every
          open file stay exactly as they are. Powering off keeps the disk.</p>
        </div>"""
        return self._page(
            session,
            title=vps.name,
            body=body,
            active="/machines",
            scripts=_LIVE_JS,
        )

    async def handle_console_index(self, request: web.Request) -> web.Response:
        session = self._session(request)
        if session is None:
            raise web.HTTPFound("/login")
        cards = []
        for vps in self._visible(session):
            state = await self.bot.docker.probe(vps)
            css, label = _state(vps, state.status)
            safe = _esc(vps.name)
            link = (
                f'<a class="btn primary" href="/console/{safe}">OPEN</a>'
                if state.status == "running" and not vps.is_suspended
                else '<span class="btn ghost">offline</span>'
            )
            cards.append(
                f'<article class="card"><h3 class="mono">{safe}</h3>'
                f'<div class="sub"><span class="pill {css}">{label}</span></div>'
                f'<p class="hint">A live shell inside the guest over SSH, with the '
                f'Miracle banner on login.</p><div class="actions">{link}</div></article>'
            )
        body = (
            "<h1>Console</h1><p class='lead'>Pick a machine to open a real terminal "
            "in your browser.</p><div class='grid'>"
            + ("".join(cards) or "<article class='card'><h3>No machines yet</h3></article>")
            + "</div>"
        )
        return self._page(session, title="Console", body=body, active="/console")

    async def handle_console(self, request: web.Request) -> web.Response:
        session = self._session(request)
        if session is None:
            raise web.HTTPFound("/login")
        name = request.match_info["name"]
        vps = self.bot.store.get(name)
        if vps is None or not self._can(session, vps):
            raise web.HTTPForbidden(text="This machine is not on your account.")
        safe = _esc(vps.name)
        body = f"""
        <h1 class="mono">{safe}</h1>
        <p class="lead">Live shell inside the guest · session <span class="mono">{_esc(vps.hostname or vps.name.lower())}</span>
          · <span id="term-status" style="color:#3ddc97">connecting</span></p>
        <div class="term-shell">
          <div class="term-bar">
            <div class="lights">
              <i style="background:#ff5c7a"></i><i style="background:#ffd166"></i>
              <i style="background:#3ddc97"></i>
            </div>
            <span class="mono">root@{_esc(vps.hostname or vps.name.lower())}</span>
            <span style="margin-left:auto">Miracle console</span>
          </div>
          <div id="terminal"></div>
        </div>
        <p class="hint">Type <span class="mono">clear</span> to redraw the banner ·
        this is the real machine, so everything you type here happens inside it.</p>"""
        scripts = CONSOLE_JS.substitute(name_json=json.dumps(vps.name))
        return self._page(
            session, title=f"Console · {vps.name}", body=body, active="/console", scripts=scripts
        )

    async def handle_help(self, request: web.Request) -> web.Response:
        session = self._session(request)
        if session is None:
            raise web.HTTPFound("/login")
        body = """
        <h1>How the panel works</h1>
        <p class="lead">Four pages, one control room.</p>
        <div class="grid">
          <article class="card"><h3>Dashboard</h3>
            <p class="hint">Every machine you can control, live CPU, memory, disk and uptime.
            Numbers refresh by themselves.</p></article>
          <article class="card"><h3>Machines</h3>
            <p class="hint">The full list with specs, state, door and expiry, plus one page per
            machine with its power controls.</p></article>
          <article class="card"><h3>Console</h3>
            <p class="hint">A real terminal: an SSH shell inside the guest, rendered with xterm.
            The Miracle banner appears on login and on every <span class="mono">clear</span>.</p></article>
          <article class="card"><h3>Sign-in</h3>
            <p class="hint">Username <span class="mono">root</span> (or the machine name) and that
            machine's password. Staff accounts see the whole fleet.</p></article>
        </div>
        <h2>Good to know</h2>
        <div class="card"><p class="hint">
          · Suspending freezes the machine with <span class="mono">docker pause</span> - nothing
          is lost.<br>
          · A power-off from inside the guest is caught by the exit detector and turned into a
          suspend.<br>
          · Passwords are generated randomly; <span class="mono">password</span> in Discord sends
          them to your DMs.<br>
          · Sessions expire after 12 hours; sign out from the top-right corner.
        </p></div>"""
        return self._page(session, title="Help", body=body, active="/help")

    # -------------------------------------------------------------- actions
    async def handle_action(self, request: web.Request) -> web.Response:
        session = self._session(request)
        if session is None:
            raise web.HTTPFound("/login")
        name = request.match_info["name"]
        vps = self.bot.store.get(name)
        if vps is None or not self._can(session, vps):
            raise web.HTTPForbidden(text="This machine is not on your account.")
        form = await request.post()
        action = str(form.get("action") or "").lower()
        try:
            if action == "suspend":
                await self.bot.docker.suspend(vps)
                await self.bot.store.update(
                    vps.name,
                    state="suspended",
                    suspend_reason=f"suspended from the panel by {session.label}",
                    suspended_at=utcnow().isoformat(),
                )
            elif action == "resume":
                await self.bot.docker.resume(vps)
                await self.bot.store.update(
                    vps.name, state="running", suspend_reason="", suspended_at=None
                )
                self.bot.schedule_recovery(vps.name)
            elif action == "restart":
                await self.bot.docker.restart(vps)
                await self.bot.store.update(
                    vps.name, state="running", suspend_reason="", suspended_at=None
                )
                self.bot.schedule_recovery(vps.name)
            elif action == "stop":
                await self.bot.docker.stop(vps)
                await self.bot.store.update(vps.name, state="off", last_state="stopped")
        except VPSRuntimeError as exc:
            log.warning("Panel action %s on %s failed: %s", action, vps.name, exc)
            raise web.HTTPFound(f"/machine/{vps.name}") from exc
        raise web.HTTPFound(f"/machine/{vps.name}")

    async def handle_api_machine(self, request: web.Request) -> web.Response:
        session = self._session(request)
        if session is None:
            return web.json_response({"error": "unauthorised"}, status=401)
        name = request.match_info["name"]
        vps = self.bot.store.get(name)
        if vps is None or not self._can(session, vps):
            return web.json_response({"error": "forbidden"}, status=403)

        state = await self.bot.docker.probe(vps)
        payload: dict[str, object] = {
            "name": vps.name,
            "status": state.status,
            "suspended": vps.is_suspended,
            "cpu": None,
            "ram": None,
            "ram_percent": None,
            "disk": None,
            "uptime": None,
            "kernel": None,
        }
        if state.status == "running" and not vps.is_suspended:
            try:
                stats = await asyncio.wait_for(self.bot.docker.guest_stats(vps), timeout=25)
            except (VPSRuntimeError, asyncio.TimeoutError):
                stats = None
            if stats:
                total = float(stats.get("ram_total") or vps.ram)
                used = float(stats.get("ram_used") or 0)
                payload.update(
                    cpu=f"{float(stats.get('cpu') or 0):.0f}%",
                    ram=f"{used / 1024:.1f} / {total / 1024:.1f} GB",
                    ram_percent=max(2, min(100, round(used / max(total, 1) * 100))),
                    disk=(
                        f"{float(stats.get('disk_used') or 0):.0f} / "
                        f"{float(stats.get('disk_total') or vps.disk):.0f} GB"
                    ),
                    uptime=human_delta(
                        timedelta(seconds=int(max(float(stats.get("uptime") or 0), 0)))
                    ),
                    kernel=str(stats.get("kernel") or ""),
                )
        return web.json_response(payload)

    # ------------------------------------------------------------- websocket
    async def handle_ws(self, request: web.Request) -> web.WebSocketResponse:
        session = self._session(request)
        ws = web.WebSocketResponse(heartbeat=30, max_msg_size=1024 * 1024)
        await ws.prepare(request)
        if session is None:
            await ws.send_str(json.dumps({"type": "error", "data": "Session expired - sign in again."}))
            await ws.close()
            return ws

        vps = self.bot.store.get(request.match_info["name"])
        if vps is None or not self._can(session, vps):
            await ws.send_str(json.dumps({"type": "error", "data": "This machine is not yours."}))
            await ws.close()
            return ws
        if vps.is_suspended:
            await ws.send_str(
                json.dumps({"type": "error", "data": "The machine is suspended - resume it first."})
            )
            await ws.close()
            return ws

        loop = asyncio.get_running_loop()
        try:
            client, channel = await asyncio.wait_for(
                self.bot.docker.open_shell_async(vps), timeout=60
            )
        except (VPSRuntimeError, asyncio.TimeoutError) as exc:
            await ws.send_str(
                json.dumps({"type": "error", "data": f"Could not reach the guest: {exc}"})
            )
            await ws.close()
            return ws

        closed = asyncio.Event()

        def pump() -> None:
            """Blocking reader thread: guest -> browser."""
            try:
                while not closed.is_set():
                    try:
                        if channel.recv_ready():
                            chunk = channel.recv(8192)
                            if not chunk:
                                break
                            asyncio.run_coroutine_threadsafe(
                                ws.send_str(
                                    json.dumps(
                                        {"type": "output", "data": chunk.decode("utf-8", "replace")}
                                    )
                                ),
                                loop,
                            )
                            continue
                        if channel.exit_status_ready():
                            break
                    except socket.timeout:
                        continue
                    except Exception:  # noqa: BLE001 - channel closed mid-read
                        break
                    time.sleep(0.02)
            finally:
                asyncio.run_coroutine_threadsafe(ws.close(), loop)

        reader = loop.run_in_executor(None, pump)
        try:
            async for message in ws:
                if message.type == WSMsgType.TEXT:
                    try:
                        payload = json.loads(message.data)
                    except json.JSONDecodeError:
                        continue
                    if payload.get("type") == "input":
                        data = str(payload.get("data") or "")
                        if data:
                            await loop.run_in_executor(None, channel.send, data)
                    elif payload.get("type") == "resize":
                        try:
                            cols = max(20, min(400, int(payload.get("cols") or 120)))
                            rows = max(10, min(200, int(payload.get("rows") or 32)))
                            await loop.run_in_executor(
                                None, channel.resize_pty, cols, rows
                            )
                        except (ValueError, TypeError, OSError):
                            pass
                elif message.type == WSMsgType.ERROR:
                    break
        finally:
            closed.set()
            try:
                channel.close()
            except Exception:  # noqa: BLE001 - already gone
                pass
            try:
                client.close()
            except Exception:  # noqa: BLE001
                pass
            with contextlib.suppress(Exception):
                await asyncio.wait_for(reader, timeout=3)
        return ws


# Dashboard live numbers: fetch each machine's API every few seconds.
_LIVE_JS = """<script>
(function(){
  function paint(card, data){
    var map = {cpu:data.cpu, ram:data.ram, disk:data.disk,
               uptime:data.uptime, kernel:data.kernel};
    Object.keys(map).forEach(function(key){
      var el = card.querySelector('[data-k="' + key + '"]');
      if(el && map[key] !== null && map[key] !== undefined){ el.textContent = map[key]; }
    });
    var bar = card.querySelector('[data-k="rambar"]');
    if(bar && data.ram_percent){ bar.style.width = data.ram_percent + '%'; }
  }
  function refresh(){
    document.querySelectorAll('[data-machine]').forEach(function(card){
      var name = card.getAttribute('data-machine');
      fetch('/api/machine/' + encodeURIComponent(name), {credentials:'same-origin'})
        .then(function(r){ return r.ok ? r.json() : null; })
        .then(function(data){ if(data && !data.error){ paint(card, data); } })
        .catch(function(){});
    });
  }
  refresh();
  setInterval(refresh, 8000);
})();
</script>"""


__all__ = ["PanelServer", "PanelSession"]
