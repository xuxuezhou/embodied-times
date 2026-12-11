#!/usr/bin/env python3
"""The site and its API, on this Mac: the page, the data, and everything the page asks Claude or writes.

    .venv/bin/python scripts/server.py            # http://127.0.0.1:8791
    tailscale serve --bg 8791                     # https://<mac>.<tailnet>.ts.net, your devices only

scripts/setup.sh runs both under launchd. Who may call it: a request from this Mac, or one that came through Tailscale
Serve (it carries the tailnet user's login). Anything sent from a browser must come from this site itself (Origin),
and the Host must be this Mac's own name, so no other web page can use it, not even through DNS rebinding.

GET  /api/health                 {"ok": true, "vapid": public key}
GET  /api/tags                   {"papers": {...}, "sha": ...}: docs/data/tags.json and its version
PUT  /api/tags {papers, sha}     write it if sha is still the current version, else 409
POST /api/add {link}             202; adds the paper in the background and pushes it (or why it failed)
POST /api/subscribe {sub}        this device gets the notifications; POST /api/unsubscribe {endpoint} stops them
POST /api/chat {model, effort, paper, messages}   text/event-stream of {"text"}, {"tool"}, {"done"} or {"error"}
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import sys
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from digest import chat, notify  # noqa: E402
from run import add_paper, load_config  # noqa: E402

DOCS = ROOT / "docs"
TAGS = DOCS / "data" / "tags.json"
MAX_BODY = 400_000
TAG_STATES = ("unread", "read", "deep")
# The page's model menu and effort levels; anything else gets config.yaml's chat.model and chat.effort.
MODELS = ("claude-fable-5-2", "claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5", "claude-opus-5", "claude-sonnet-5", "claude-opus-4-8")
EFFORTS = ("low", "medium", "high", "xhigh", "max")

log = logging.getLogger("server")
tags_lock = threading.Lock()
add_lock = threading.Lock()  # one paper at a time: each is a Claude call that writes library.json


def own_host(host: str) -> bool:
    name = (urlparse("//" + host).hostname or "").lower()
    return name in ("localhost", "127.0.0.1", "::1") or name.endswith(".ts.net")


def tags_file(papers: dict) -> bytes:
    """The file as the page writes it: sorted keys, one space indent, a final newline."""
    return (json.dumps({"v": 1, "papers": {k: papers[k] for k in sorted(papers)}}, ensure_ascii=False, indent=1) + "\n").encode()


def clean_tags(papers) -> dict | None:
    if not isinstance(papers, dict):
        return None
    out = {}
    for k, e in papers.items():
        if not (isinstance(k, str) and len(k) < 300 and isinstance(e, dict) and e.get("state") in TAG_STATES
                and isinstance(e.get("fav"), bool) and isinstance(e.get("t"), str) and len(e["t"]) < 40):
            return None
        out[k] = {"state": e["state"], "fav": e["fav"], "t": e["t"]}
    return out


def read_tags() -> tuple[dict, str | None]:
    if not TAGS.exists():
        return {}, None
    raw = TAGS.read_bytes()
    return json.loads(raw).get("papers", {}), hashlib.sha256(raw).hexdigest()


def add_in_background(link: str, cfg: dict) -> None:
    def work() -> None:
        with add_lock:
            try:
                add_paper(link, cfg)
            except Exception as e:  # already logged and pushed by add_paper, or a push that failed
                log.warning("add %r: %s", link, e)
    threading.Thread(target=work, daemon=True).start()


class Handler(SimpleHTTPRequestHandler):
    server_version = "embodied-times"

    # ------------------------------------------------------------ who may call

    def trusted(self) -> bool:
        if not own_host(self.headers.get("Host", "")):
            return self.fail(403, "host")
        if self.headers.get("X-Forwarded-For") and not self.headers.get("Tailscale-User-Login"):
            return self.fail(403, "tailnet")  # proxied, but not by Tailscale Serve for a tailnet user (e.g. Funnel)
        return True

    def same_origin(self) -> bool:
        origin = self.headers.get("Origin")
        proto = self.headers.get("X-Forwarded-Proto", "http")
        if origin and origin != f"{proto}://{self.headers.get('Host')}":
            return self.fail(403, "origin")
        return True

    # ------------------------------------------------------------ replies

    def fail(self, code: int, error: str) -> bool:
        self.reply(code, {"error": error})
        return False

    def reply(self, code: int, body: dict) -> None:
        data = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def body(self) -> dict | None:
        n = int(self.headers.get("Content-Length") or 0)
        if not 0 < n <= MAX_BODY:
            self.fail(413, "size")
            return None
        try:
            b = json.loads(self.rfile.read(n))
        except ValueError:
            b = None
        if not isinstance(b, dict):
            self.fail(400, "json")
            return None
        return b

    def end_headers(self) -> None:
        self.send_header("Cache-Control", "no-cache")  # the service worker revalidates; data changes in place
        super().end_headers()

    def list_directory(self, path):
        self.send_error(404)
        return None

    def log_message(self, fmt: str, *args) -> None:
        log.info(fmt, *args)

    # ------------------------------------------------------------ routes

    def do_GET(self) -> None:
        if not self.trusted():
            return
        if self.path == "/api/health":
            return self.reply(200, {"ok": True, "vapid": notify.public_key() if self.server.cfg["push"]["enabled"] else None})
        if self.path == "/api/tags":
            with tags_lock:
                papers, sha = read_tags()
            return self.reply(200, {"papers": papers, "sha": sha})
        if self.path.startswith("/api/"):
            return self.reply(404, {"error": "not found"})
        super().do_GET()

    def do_HEAD(self) -> None:
        if self.trusted():
            super().do_HEAD()

    def do_PUT(self) -> None:
        if not (self.trusted() and self.same_origin()):
            return
        if self.path != "/api/tags":
            return self.reply(404, {"error": "not found"})
        b = self.body()
        if b is None:
            return
        papers = clean_tags(b.get("papers"))
        if papers is None:
            return self.reply(400, {"error": "tags"})
        with tags_lock:
            _, sha = read_tags()
            if b.get("sha") != sha:
                return self.reply(409, {"error": "changed", "sha": sha})
            TAGS.parent.mkdir(parents=True, exist_ok=True)
            tmp = TAGS.with_suffix(".tmp")
            tmp.write_bytes(tags_file(papers))
            os.replace(tmp, TAGS)
            _, sha = read_tags()
        self.reply(200, {"sha": sha})

    def do_POST(self) -> None:
        if not (self.trusted() and self.same_origin()):
            return
        route = {"/api/add": self.add, "/api/subscribe": self.subscribe, "/api/unsubscribe": self.unsubscribe,
                 "/api/chat": self.chat}.get(self.path)
        if not route:
            return self.reply(404, {"error": "not found"})
        b = self.body()
        if b is not None:
            route(b)

    def add(self, b: dict) -> None:
        link = str(b.get("link") or "").strip()
        if not link or len(link) > 2000:
            return self.reply(400, {"error": "link"})
        add_in_background(link, self.server.cfg)
        self.reply(202, {"ok": True})

    def subscribe(self, b: dict) -> None:
        sub = b.get("sub")
        keys = sub.get("keys") if isinstance(sub, dict) else None
        if not (isinstance(keys, dict) and str(sub.get("endpoint", "")).startswith("https://")
                and isinstance(keys.get("p256dh"), str) and isinstance(keys.get("auth"), str)):
            return self.reply(400, {"error": "subscription"})
        notify.subscribe({"endpoint": sub["endpoint"], "keys": {"p256dh": keys["p256dh"], "auth": keys["auth"]}})
        self.reply(200, {"ok": True})

    def unsubscribe(self, b: dict) -> None:
        notify.unsubscribe(str(b.get("endpoint", "")))
        self.reply(200, {"ok": True})

    def chat(self, b: dict) -> None:
        try:
            turns = [("user" if m["role"] == "user" else "assistant", str(m["text"])) for m in b["messages"]]
            paper = str(b.get("paper", ""))
            chat.prompt(paper, turns)
        except (KeyError, TypeError, chat.ChatError) as e:
            return self.reply(400, {"error": str(e)[:200]})
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        c = self.server.cfg.get("chat") or {}
        model = b["model"] if b.get("model") in MODELS else c.get("model", "opus")
        effort = b["effort"] if b.get("effort") in EFFORTS else c.get("effort", "low")
        try:
            try:
                for ev in chat.stream(paper, turns, self.server.cfg["interests"], model, effort):
                    self.wfile.write(f"data: {json.dumps(ev, ensure_ascii=False)}\n\n".encode())
                    self.wfile.flush()
            except chat.ChatError as e:
                self.wfile.write(f"data: {json.dumps({'error': str(e)})}\n\n".encode())
        except (BrokenPipeError, ConnectionResetError):
            pass  # the page went away; leaving stream() kills claude


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=8791)
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    cfg = load_config()
    if cfg["push"]["enabled"]:
        notify.ensure_key()
    srv = ThreadingHTTPServer(("127.0.0.1", args.port), partial(Handler, directory=str(DOCS)))
    srv.cfg = cfg
    log.info("serving %s on http://127.0.0.1:%d", DOCS, args.port)
    srv.serve_forever()


if __name__ == "__main__":
    main()
