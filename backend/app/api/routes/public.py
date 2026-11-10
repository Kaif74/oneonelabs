"""Public web-channel runtime and embeddable widget.

The widget is a real, self-contained chat surface served from the API origin.
It creates runtime sessions and processes messages through the same guardrails,
procedures, workflow, tools, and knowledge pipeline as the authenticated
runtime. No mock responses or demo fallbacks are used: if the model or channel
is unavailable the visitor sees an explicit error.
"""

from __future__ import annotations

import json
import secrets
import threading
import time
from collections import defaultdict, deque
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request, Response, status
from fastapi.responses import HTMLResponse
from sqlmodel import Session

from app.api.deps import SessionDep
from app.limits import shared_limit
from app.models import Agent, ChannelDeployment, RuntimeSession, utcnow
from app.runtime import (
    RuntimeProviderError,
    RuntimeSessionError,
    end_session,
    process_message,
    resolve_runtime,
    start_session,
)
from app.schemas import (
    PublicChannelRead,
    PublicSessionCreate,
    PublicSessionRead,
    RuntimeMessageRequest,
    RuntimeReply,
    RuntimeSessionCreate,
)
from app.security import client_ip

router = APIRouter(tags=["public"], prefix="/public")
embed_router = APIRouter(tags=["public"])

WEB_KIND = "web"


class PublicRateLimiter:
    """Redis-backed admission with a local development fallback."""

    def __init__(self) -> None:
        self._attempts: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, key: str, *, limit: int, window_seconds: float) -> None:
        if shared_limit(f"public:{key}", limit, window_seconds):
            return
        with self._lock:
            bucket = self._attempts[key]
            cutoff = time.monotonic() - window_seconds
            while bucket and bucket[0] < cutoff:
                bucket.popleft()
            if len(bucket) >= limit:
                retry_after = max(
                    1, int(window_seconds - (time.monotonic() - bucket[0]))
                )
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail="Too many requests. Try again shortly.",
                    headers={"Retry-After": str(retry_after)},
                )
            bucket.append(time.monotonic())


public_limiter = PublicRateLimiter()


def _get_channel(session: Session, channel_id: str) -> ChannelDeployment:
    channel = session.get(ChannelDeployment, channel_id)
    if channel is None or channel.kind != WEB_KIND:
        raise HTTPException(status_code=404, detail="Channel not found")
    return channel


def _channel_agent(session: Session, channel: ChannelDeployment) -> Agent:
    if not channel.agent_id:
        raise HTTPException(
            status_code=409,
            detail="This channel has no agent assigned yet",
        )
    agent = session.get(Agent, channel.agent_id)
    if agent is None:
        raise HTTPException(
            status_code=409,
            detail="The assigned agent is no longer available",
        )
    if agent.status == "paused":
        raise HTTPException(
            status_code=409,
            detail="The assigned agent is paused",
        )
    return agent


def _normalize_host(value: str) -> str:
    value = value.strip().lower()
    if not value:
        return ""
    if "://" in value:
        return (urlsplit(value).hostname or "").lower()
    return (urlsplit(f"//{value}").hostname or "").lower()


def _origin_allowed(channel: ChannelDeployment, request: Request) -> bool:
    allowed = [
        _normalize_host(domain)
        for domain in channel.allowed_domains
        if _normalize_host(domain)
    ]
    if not allowed:
        return True

    candidates = [
        request.headers.get("x-oneone-parent-origin", ""),
        request.headers.get("origin", ""),
        request.headers.get("referer", ""),
    ]
    for candidate in candidates:
        host = _normalize_host(candidate)
        if not host:
            continue
        for domain in allowed:
            if domain.startswith("*."):
                suffix = domain[1:]
                if host == domain[2:] or host.endswith(suffix):
                    return True
            elif host == domain:
                return True
    return False


def _require_origin(channel: ChannelDeployment, request: Request) -> None:
    if not _origin_allowed(channel, request):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This channel is not enabled for the requesting origin",
        )


def _require_live(channel: ChannelDeployment) -> None:
    if channel.status != "live":
        raise HTTPException(
            status_code=409,
            detail="This channel is not live",
        )


def _public_channel(session: Session, channel: ChannelDeployment) -> PublicChannelRead:
    agent = session.get(Agent, channel.agent_id) if channel.agent_id else None
    return PublicChannelRead(
        id=channel.id,
        name=channel.name,
        greeting=channel.greeting or (agent.first_message if agent else ""),
        status=channel.status,
        agent_id=channel.agent_id or "",
        agent_name=agent.name if agent else "",
    )


@router.get("/channels/{channel_id}", response_model=PublicChannelRead)
def public_channel(channel_id: str, session: SessionDep) -> PublicChannelRead:
    channel = _get_channel(session, channel_id)
    return _public_channel(session, channel)


@router.post(
    "/channels/{channel_id}/sessions",
    response_model=PublicSessionRead,
    status_code=status.HTTP_201_CREATED,
)
def create_public_session(
    channel_id: str,
    payload: PublicSessionCreate,
    request: Request,
    session: SessionDep,
) -> PublicSessionRead:
    channel = _get_channel(session, channel_id)
    _require_live(channel)
    _require_origin(channel, request)
    public_limiter.check(
        f"session:{channel.id}:{client_ip(request)}",
        limit=30,
        window_seconds=3600,
    )

    session.workspace_id = channel.workspace_id
    agent = _channel_agent(session, channel)
    try:
        runtime, conversation = start_session(
            session,
            agent,
            RuntimeSessionCreate(
                agent_id=agent.id,
                channel="Web",
                user_name=payload.user_name.strip() or "Website visitor",
                user_email=payload.user_email.strip(),
                preview=False,
            ),
            channel_id=channel.id,
        )
    except RuntimeSessionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    channel.conversations_24h += 1
    channel.last_event_at = utcnow()
    session.add(channel)
    session.commit()

    transcript = conversation.transcript if conversation else []
    return PublicSessionRead(
        session_id=runtime.id,
        greeting=_public_channel(session, channel).greeting,
        status=runtime.status,
        transcript=transcript,
    )


def _channel_session(
    session: Session, channel: ChannelDeployment, session_id: str
) -> RuntimeSession:
    session.workspace_id = channel.workspace_id
    try:
        runtime = resolve_runtime(session, session_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if runtime.channel_id != channel.id:
        raise HTTPException(status_code=404, detail="Session not found")
    return runtime


@router.post(
    "/channels/{channel_id}/sessions/{session_id}/messages",
    response_model=RuntimeReply,
)
def public_message(
    channel_id: str,
    session_id: str,
    payload: RuntimeMessageRequest,
    request: Request,
    session: SessionDep,
) -> RuntimeReply:
    channel = _get_channel(session, channel_id)
    _require_live(channel)
    _require_origin(channel, request)
    public_limiter.check(
        f"message:{session_id}:{client_ip(request)}",
        limit=60,
        window_seconds=60,
    )

    runtime = _channel_session(session, channel, session_id)
    if runtime.status != "active":
        raise HTTPException(status_code=409, detail="This session has ended")
    session.workspace_id = runtime.workspace_id
    agent = session.get(Agent, runtime.agent_id)
    if agent is None:
        raise HTTPException(status_code=409, detail="The assigned agent is unavailable")

    first_turn = runtime.turn_count == 0
    try:
        reply = process_message(session, runtime, agent, payload.text)
    except RuntimeSessionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except RuntimeProviderError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    if first_turn:
        channel.first_response_ms = int(round(reply.took_ms))
        channel.last_event_at = utcnow()
        session.add(channel)
        session.commit()
    return reply


@router.post(
    "/channels/{channel_id}/sessions/{session_id}/end",
    response_model=dict,
)
def public_end_session(
    channel_id: str,
    session_id: str,
    request: Request,
    session: SessionDep,
):
    channel = _get_channel(session, channel_id)
    _require_origin(channel, request)
    runtime = _channel_session(session, channel, session_id)
    session.workspace_id = runtime.workspace_id
    end_session(session, runtime, outcome="Resolved")
    return {"session_id": runtime.id, "status": runtime.status}


def _frame_ancestors(channel: ChannelDeployment) -> str:
    sources = ["'self'"]
    for domain in channel.allowed_domains:
        host = _normalize_host(domain)
        if not host:
            continue
        if host.startswith("*."):
            sources.extend([f"https://{host}", f"http://{host}"])
        else:
            sources.extend([f"https://{host}", f"http://{host}"])
    if len(sources) == 1:
        return "*"
    return " ".join(dict.fromkeys(sources))


@embed_router.get("/embed/channels/{channel_id}", response_class=HTMLResponse)
def channel_embed(channel_id: str, session: SessionDep) -> HTMLResponse:
    channel = session.get(ChannelDeployment, channel_id)
    if channel is None or channel.kind != WEB_KIND:
        return HTMLResponse(
            "<!doctype html><title>Channel not found</title>"
            "<p>This channel is not available.</p>",
            status_code=404,
        )

    nonce = secrets.token_urlsafe(16)
    html = (
        _EMBED_HTML.replace("__CHANNEL_ID__", json.dumps(channel.id))
        .replace("__CHANNEL_NAME__", _escape_html(channel.name))
        .replace("__NONCE__", nonce)
    )
    headers = {
        "Content-Security-Policy": (
            f"default-src 'none'; style-src 'unsafe-inline'; "
            f"script-src 'nonce-{nonce}'; connect-src 'self'; "
            f"img-src 'self' data:; base-uri 'none'; form-action 'none'; "
            f"frame-ancestors {_frame_ancestors(channel)}"
        ),
        "Cache-Control": "no-store",
    }
    return HTMLResponse(html, headers=headers)


@embed_router.get("/widget.js")
def widget_script() -> Response:
    return Response(
        _WIDGET_JS,
        media_type="application/javascript",
        headers={"Cache-Control": "public, max-age=300"},
    )


def _escape_html(value: str) -> str:
    return (
        value.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&#39;")
    )


_EMBED_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__CHANNEL_NAME__</title>
<style nonce="__NONCE__">
  :root {
    color-scheme: light;
    --ink:#1b1b19;
    --muted:#6b6b66;
    --line:#e6e4dd;
  }
  * { box-sizing: border-box; }
  html, body { margin:0; height:100%; }
  body {
    font-family: ui-sans-serif, system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
    background:#faf9f5;
    color:var(--ink);
    display:flex;
    flex-direction:column;
  }
  header {
    display:flex;
    align-items:center;
    gap:10px;
    padding:14px 16px;
    border-bottom:1px solid var(--line);
    background:#fff;
  }
  .avatar {
    width:32px;
    height:32px;
    border-radius:9px;
    background:#1b1b19;
    color:#fff;
    display:grid;
    place-items:center;
    font-size:12px;
    font-weight:700;
  }
  .title { font-size:13px; font-weight:600; }
  .subtitle {
    font-size:10px;
    color:var(--muted);
    display:flex;
    align-items:center;
    gap:5px;
  }
  .dot { width:6px; height:6px; border-radius:50%; background:#c2410c; }
  .dot.live { background:#15803d; }
  main {
    flex:1;
    overflow-y:auto;
    padding:16px;
    display:flex;
    flex-direction:column;
    gap:10px;
  }
  .row { display:flex; gap:8px; max-width:100%; }
  .row.user { justify-content:flex-end; }
  .bubble {
    max-width:82%;
    padding:9px 11px;
    border-radius:12px;
    font-size:12px;
    line-height:1.45;
    white-space:pre-wrap;
    overflow-wrap:anywhere;
  }
  .agent .bubble {
    background:#fff;
    border:1px solid var(--line);
    border-bottom-left-radius:4px;
  }
  .user .bubble {
    background:var(--ink);
    color:#fff;
    border-bottom-right-radius:4px;
  }
  .notice {
    font-size:10px;
    color:var(--muted);
    background:#fff7ed;
    border:1px solid #fed7aa;
    border-radius:8px;
    padding:6px 8px;
  }
  .error {
    font-size:11px;
    color:#b91c1c;
    background:#fef2f2;
    border:1px solid #fecaca;
    border-radius:8px;
    padding:8px 10px;
  }
  .typing { display:flex; gap:4px; padding:10px 12px; }
  .typing span {
    width:5px;
    height:5px;
    border-radius:50%;
    background:#a8a29e;
    animation:blink 1.2s infinite;
  }
  .typing span:nth-child(2) { animation-delay:.15s; }
  .typing span:nth-child(3) { animation-delay:.3s; }
  @keyframes blink {
    0%, 80%, 100% { opacity:.25; }
    40% { opacity:1; }
  }
  form {
    display:flex;
    gap:8px;
    padding:12px;
    border-top:1px solid var(--line);
    background:#fff;
  }
  input {
    flex:1;
    min-width:0;
    border:1px solid var(--line);
    border-radius:9px;
    padding:9px 11px;
    font:inherit;
    font-size:12px;
    outline:none;
  }
  input:focus { border-color:#a8a29e; }
  button {
    border:0;
    border-radius:9px;
    background:var(--ink);
    color:#fff;
    padding:0 14px;
    font:inherit;
    font-size:12px;
    font-weight:600;
    cursor:pointer;
  }
  button:disabled { opacity:.45; cursor:not-allowed; }
  .footer {
    padding:0 16px 10px;
    font-size:9px;
    color:#a8a29e;
    text-align:center;
  }
</style>
</head>
<body>
<header>
  <div class="avatar" aria-hidden="true">OO</div>
  <div style="min-width:0">
    <div class="title" id="channel-name">__CHANNEL_NAME__</div>
    <div class="subtitle">
      <span class="dot" id="status-dot"></span>
      <span id="status-text">Connecting</span>
    </div>
  </div>
</header>
<main id="messages" aria-live="polite"></main>
<form id="composer">
  <input
    id="input"
    type="text"
    maxlength="4000"
    autocomplete="off"
    placeholder="Type a message..."
    aria-label="Message"
    disabled
  >
  <button id="send" type="submit" disabled>Send</button>
</form>
<div class="footer">Powered by OneOne</div>
<script nonce="__NONCE__">
(function () {
  "use strict";
  var CHANNEL_ID = __CHANNEL_ID__;
  var API = "/api/v1/public/channels/" + encodeURIComponent(CHANNEL_ID);
  var messages = document.getElementById("messages");
  var input = document.getElementById("input");
  var send = document.getElementById("send");
  var composer = document.getElementById("composer");
  var statusDot = document.getElementById("status-dot");
  var statusText = document.getElementById("status-text");
  var channelName = document.getElementById("channel-name");
  var sessionId = null;
  var busy = false;
  var started = false;

  function parentOrigin() {
    try {
      if (window.location.ancestorOrigins && window.location.ancestorOrigins.length) {
        return window.location.ancestorOrigins[0];
      }
    } catch (error) {}
    return document.referrer || "";
  }

  function headers() {
    var value = { "Content-Type": "application/json" };
    var origin = parentOrigin();
    if (origin) value["X-OneOne-Parent-Origin"] = origin;
    return value;
  }

  function scroll() {
    messages.scrollTop = messages.scrollHeight;
  }

  function add(role, text) {
    var row = document.createElement("div");
    row.className = "row " + (role === "user" ? "user" : "agent");
    var bubble = document.createElement("div");
    bubble.className = "bubble";
    bubble.textContent = text;
    row.appendChild(bubble);
    messages.appendChild(row);
    scroll();
  }

  function notice(text) {
    var item = document.createElement("div");
    item.className = "notice";
    item.textContent = text;
    messages.appendChild(item);
    scroll();
  }

  function fail(text) {
    var item = document.createElement("div");
    item.className = "error";
    item.textContent = text;
    messages.appendChild(item);
    scroll();
  }

  function typing(show) {
    var existing = document.getElementById("typing");
    if (!show) {
      if (existing) existing.remove();
      return;
    }
    if (existing) return;
    var row = document.createElement("div");
    row.className = "row agent";
    row.id = "typing";
    row.innerHTML = '<div class="bubble typing"><span></span><span></span><span></span></div>';
    messages.appendChild(row);
    scroll();
  }

  function setBusy(value) {
    busy = value;
    input.disabled = value;
    send.disabled = value;
  }

  async function request(path, options) {
    var response = await fetch(API + path, options);
    var payload = null;
    try { payload = await response.json(); } catch (error) {}
    if (!response.ok) {
      var detail = payload && typeof payload.detail === "string"
        ? payload.detail
        : "Request failed";
      throw new Error(detail);
    }
    return payload;
  }

  async function ensureSession() {
    if (sessionId) return;
    var payload = await request("/sessions", {
      method: "POST",
      headers: headers(),
      body: JSON.stringify({ user_name: "Website visitor" })
    });
    sessionId = payload.session_id;
    if (!started) {
      started = true;
      var greeting = payload.greeting || "";
      var transcript = Array.isArray(payload.transcript) ? payload.transcript : [];
      var alreadyShown = false;
      transcript.forEach(function (item) {
        if (item && item.role === "agent" && item.text) {
          add("agent", item.text);
          if (item.text === greeting) alreadyShown = true;
        }
      });
      if (greeting && !alreadyShown) add("agent", greeting);
    }
  }

  async function submit(event) {
    event.preventDefault();
    var text = input.value.trim();
    if (!text || busy) return;
    input.value = "";
    add("user", text);
    setBusy(true);
    typing(true);
    try {
      await ensureSession();
      var reply = await request("/sessions/" + encodeURIComponent(sessionId) + "/messages", {
        method: "POST",
        headers: headers(),
        body: JSON.stringify({ text: text })
      });
      typing(false);
      var blocked = (reply.guardrails || []).filter(function (event) {
        return event && event.action === "block";
      });
      if (reply.message && reply.message.text) add("agent", reply.message.text);
      blocked.forEach(function (event) {
        notice(event.reason || "That message was blocked by a guardrail.");
      });
      if (reply.session_status === "ended") {
        setBusy(true);
        input.placeholder = "This conversation has ended.";
        return;
      }
    } catch (error) {
      typing(false);
      fail(error && error.message ? error.message : "The agent is unavailable right now.");
    }
    setBusy(false);
    input.focus();
  }

  async function load() {
    try {
      var payload = await request("", { headers: headers() });
      channelName.textContent = payload.name || channelName.textContent;
      var live = payload.status === "live";
      statusDot.className = "dot" + (live ? " live" : "");
      statusText.textContent = live ? "Online" : "Offline";
      if (!live) {
        fail("This channel is not live yet.");
        return;
      }
      if (payload.greeting) add("agent", payload.greeting);
      input.disabled = false;
      send.disabled = false;
      input.focus();
    } catch (error) {
      statusText.textContent = "Offline";
      fail(error && error.message ? error.message : "This channel is unavailable.");
    }
  }

  composer.addEventListener("submit", submit);
  window.addEventListener("pagehide", function () {
    if (!sessionId) return;
    fetch(API + "/sessions/" + encodeURIComponent(sessionId) + "/end", {
      method: "POST",
      headers: headers(),
      keepalive: true
    }).catch(function () {});
  });
  load();
})();
</script>
</body>
</html>
"""


_WIDGET_JS = """(function () {
  "use strict";
  var script = document.currentScript;
  if (!script) return;
  var channel = script.getAttribute("data-oneone-channel");
  if (!channel) return;
  if (window.__oneoneWidgetLoaded) return;
  window.__oneoneWidgetLoaded = true;

  var base = new URL(script.src, window.location.href).origin;
  var position = script.getAttribute("data-position") === "left" ? "left" : "right";
  var label = script.getAttribute("data-label") || "Chat with us";
  var color = script.getAttribute("data-color") || "#1b1b19";
  var open = false;

  var frame = document.createElement("iframe");
  frame.title = label;
  frame.src = base + "/embed/channels/" + encodeURIComponent(channel);
  frame.setAttribute("allow", "microphone");
  frame.style.cssText = [
    "position:fixed",
    "bottom:84px",
    position + ":20px",
    "width:380px",
    "height:600px",
    "max-width:calc(100vw - 32px)",
    "max-height:calc(100vh - 120px)",
    "border:0",
    "border-radius:16px",
    "box-shadow:0 18px 50px rgba(20,20,19,0.22)",
    "background:#faf9f5",
    "z-index:2147483000",
    "display:none"
  ].join(";");

  var button = document.createElement("button");
  button.type = "button";
  button.setAttribute("aria-label", label);
  button.textContent = "Chat";
  button.style.cssText = [
    "position:fixed",
    "bottom:20px",
    position + ":20px",
    "height:48px",
    "padding:0 20px",
    "border:0",
    "border-radius:24px",
    "background:" + color,
    "color:#fff",
    "font:600 13px ui-sans-serif,system-ui,-apple-system,Segoe UI,Roboto,sans-serif",
    "box-shadow:0 10px 30px rgba(20,20,19,0.25)",
    "cursor:pointer",
    "z-index:2147483001"
  ].join(";");

  function toggle() {
    open = !open;
    frame.style.display = open ? "block" : "none";
    button.textContent = open ? "Close" : "Chat";
  }

  button.addEventListener("click", toggle);
  document.body.appendChild(frame);
  document.body.appendChild(button);
})();
"""
