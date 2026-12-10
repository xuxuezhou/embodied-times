#!/usr/bin/env python3
"""The chat box's server: runs on your Mac and answers questions about a paper with `claude -p`, on your subscription.

    python3 scripts/chat_server.py              # serve on 127.0.0.1:8791
    python3 scripts/chat_server.py --show-key   # print the key the page needs

Your phone reaches it over Tailscale: `tailscale serve --bg 8791` gives it an https address on your tailnet only
(https://<mac>.<tailnet>.ts.net). Every request needs the key (kept in ~/.config/embodied-times/chat-key, made on
first run), and only the site's own origins may call it from a browser.
POST /chat {"model": "claude-opus-5-5", "effort": "low", "paper": "...", "messages": [{"role": "user"|"assistant", "text": "..."}]} -> text/event-stream of
{"text"}, {"tool"}, {"done"} or {"error"}. GET /health -> {"ok": true}.
POST /add {"link": "..."} -> {"issue": n}: opens the add-paper issue with this Mac's `gh` login; the add-paper workflow
adds the paper.
"""

from __future__ import annotations

import argparse
import hmac
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from digest import chat  # noqa: E402

KEY_FILE = Path.home() / ".config" / "embodied-times" / "chat-key"
ORIGINS = re.compile(r"^(https://xuxuezhou\.github\.io|http://(127\.0\.0\.1|localhost)(:\d+)?)$")
MAX_BODY = 400_000
# The page's model menu and effort levels; anything else gets config.yaml's chat.model and chat.effort.
REPO = "xuxuezhou/embodied-times"
MODELS = ("claude-fable-5-2", "claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5", "claude-opus-5", "claude-sonnet-5", "claude-opus-4-8")
EFFORTS = ("low", "medium", "high", "xhigh", "max")


def key() -> str:
    if not KEY_FILE.exists():
        KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
        KEY_FILE.touch(mode=0o600)
        KEY_FILE.write_text(secrets.token_urlsafe(24))
    return KEY_FILE.read_text().strip()


def settings() -> tuple[str, str, str]:
    """(interests, model, effort) from config.yaml; PyYAML if it is installed, else the two fields read directly."""
    text = (ROOT / "config.yaml").read_text()
    try:
        import yaml
        cfg = yaml.safe_load(text)
        c = cfg.get("chat") or {}
        return cfg["interests"], c.get("model", "opus"), c.get("effort", "low")
    except ImportError:
        m = re.search(r"^interests:\s*\|\s*\n((?:[ \t]+.*\n|\n)+)", text, re.M)
        interests = "\n".join(l.strip() for l in m.group(1).splitlines()) if m else ""
        c = re.search(r"^chat:\s*\n((?:[ \t]+.*\n)+)", text, re.M)
        block = c.group(1) if c else ""
        model = re.search(r"model:\s*(\S+)", block)
        effort = re.search(r"effort:\s*(\S+)", block)
        return interests, model.group(1) if model else "opus", effort.group(1) if effort else "low"


class Handler(BaseHTTPRequestHandler):
    server_version = "embodied-times-chat"

    def cors(self) -> None:
        origin = self.headers.get("Origin", "")
        if ORIGINS.match(origin):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Private-Network", "true")

    def reply(self, code: int, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(code)
        self.cors()
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def allowed(self) -> bool:
        origin = self.headers.get("Origin")
        if origin and not ORIGINS.match(origin):
            self.reply(403, {"error": "origin"})
            return False
        auth = self.headers.get("Authorization", "")
        if not hmac.compare_digest(auth.encode(), f"Bearer {self.server.key}".encode()):
            self.reply(401, {"error": "key"})
            return False
        return True

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self.cors()
        self.end_headers()

    def do_GET(self) -> None:
        if self.path != "/health":
            return self.reply(404, {"error": "not found"})
        if self.allowed():
            self.reply(200, {"ok": True})

    def add(self) -> None:
        """Opens the add-paper issue for a link, DOI or title, in the add-paper form's shape."""
        n = int(self.headers.get("Content-Length") or 0)
        try:
            link = str(json.loads(self.rfile.read(n))["link"]).strip() if 0 < n <= 10_000 else ""
        except (ValueError, KeyError, TypeError):
            link = ""
        if not link or len(link) > 2000:
            return self.reply(400, {"error": "link"})
        short = re.sub(r"^https?://(www\.)?", "", link.splitlines()[0]).strip()
        title = "Add paper: " + (short[:59] + "…" if len(short) > 60 else short)
        body = f"### Link or title\n\n{link}\n\n### My note\n\n_No response_"
        gh = shutil.which("gh")
        if not gh:
            return self.reply(500, {"error": "gh not found"})
        r = subprocess.run([gh, "issue", "create", "--repo", REPO, "--title", title, "--body", body, "--label", "add-paper"],
                           capture_output=True, text=True, timeout=60)
        m = re.search(r"/issues/(\d+)", r.stdout)
        if r.returncode or not m:
            return self.reply(502, {"error": (r.stderr or r.stdout).strip()[:200]})
        self.reply(200, {"issue": int(m.group(1))})

    def do_POST(self) -> None:
        if self.path == "/add":
            return self.add() if self.allowed() else None
        if self.path != "/chat":
            return self.reply(404, {"error": "not found"})
        if not self.allowed():
            return
        n = int(self.headers.get("Content-Length") or 0)
        if not 0 < n <= MAX_BODY:
            return self.reply(413, {"error": "size"})
        try:
            body = json.loads(self.rfile.read(n))
            turns = [("user" if m["role"] == "user" else "assistant", str(m["text"])) for m in body["messages"]]
            paper = str(body.get("paper", ""))
            chat.prompt(paper, turns)
        except (ValueError, KeyError, TypeError, chat.ChatError) as e:
            return self.reply(400, {"error": str(e)[:200]})
        self.send_response(200)
        self.cors()
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        interests, model, effort = self.server.settings
        if body.get("model") in MODELS:
            model = body["model"]
        if body.get("effort") in EFFORTS:
            effort = body["effort"]
        try:
            try:
                for ev in chat.stream(paper, turns, interests, model, effort):
                    self.wfile.write(f"data: {json.dumps(ev, ensure_ascii=False)}\n\n".encode())
                    self.wfile.flush()
            except chat.ChatError as e:
                self.wfile.write(f"data: {json.dumps({'error': str(e)})}\n\n".encode())
        except (BrokenPipeError, ConnectionResetError):
            pass  # the page went away; leaving stream() kills claude

    def log_message(self, fmt: str, *args) -> None:
        sys.stderr.write(f"{self.log_date_time_string()} {fmt % args}\n")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=8791)
    ap.add_argument("--show-key", action="store_true", help="print the key the page needs and exit")
    args = ap.parse_args()
    if args.show_key:
        print(key())
        return
    srv = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    srv.key = key()
    srv.settings = settings()
    print(f"chat server on http://127.0.0.1:{args.port} (model {srv.settings[1]}, effort {srv.settings[2]})", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
