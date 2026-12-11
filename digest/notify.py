"""Web Push to every subscribed device: the day's headline and top picks, or a paper just added to the library.

The devices subscribe through the page (POST /api/subscribe), kept in state/push.json. The VAPID key pair that signs
each push is made on this machine on first use, in state/vapid.pem; the page reads its public half from /api/health.
SITE_URL (set in .env by scripts/setup.sh) is the address the notifications open.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import threading
from datetime import date
from pathlib import Path
from urllib.parse import quote, urlparse

log = logging.getLogger(__name__)

STATE = Path(__file__).resolve().parent.parent / "state"
SUBS = STATE / "push.json"
KEY = STATE / "vapid.pem"
TTL = 12 * 3600  # a phone that stays offline longer than this skips the day
MAX_BODY = 180


_lock = threading.Lock()


def site() -> str:
    return (os.environ.get("SITE_URL") or "http://localhost:8791").rstrip("/")


def ensure_key() -> None:
    """Make the VAPID key pair once; later calls keep it, so subscribed devices stay valid."""
    if KEY.exists():
        return
    from py_vapid import Vapid
    v = Vapid()
    v.generate_keys()
    KEY.parent.mkdir(parents=True, exist_ok=True)
    v.save_key(str(KEY))
    KEY.chmod(0o600)


def public_key() -> str:
    """The applicationServerKey the page subscribes with: the public point, uncompressed, base64url."""
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    from py_vapid import Vapid
    point = Vapid.from_file(str(KEY)).public_key.public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
    return base64.urlsafe_b64encode(point).rstrip(b"=").decode()


def subscriptions() -> list[dict]:
    return json.loads(SUBS.read_text()) if SUBS.exists() else []


def _save(subs: list[dict]) -> None:
    SUBS.parent.mkdir(parents=True, exist_ok=True)
    tmp = SUBS.with_suffix(".tmp")
    tmp.write_text(json.dumps(subs, indent=1))
    os.replace(tmp, SUBS)


def subscribe(sub: dict) -> None:
    with _lock:
        _save([s for s in subscriptions() if s["endpoint"] != sub["endpoint"]] + [sub])


def unsubscribe(endpoint: str) -> None:
    with _lock:
        _save([s for s in subscriptions() if s["endpoint"] != endpoint])


def _short(title: str, limit: int = 32) -> str:
    """The name before the colon ("EdgeWAM: An Efficient ..." -> "EdgeWAM"), else the title cut to `limit` characters."""
    name = title.split(":", 1)[0].strip()
    return name if len(name) <= limit else name[: limit - 1].rstrip() + "…"


def render_push(day: dict, cfg: dict) -> dict:
    """The notification: Chinese date in the title, headline and top picks in the body, a tap opens that day's page."""
    ov = day.get("overview") or {}
    d = date.fromisoformat(day["date"])
    body = ov.get("headline_zh") or ov.get("headline") or f"{len(day['papers'])} 篇新论文"
    picks = [_short(p["title"]) for p in day["papers"] if p.get("top_pick")]
    if picks:
        body += "\n精选：" + "；".join(picks)
    if len(body) > MAX_BODY:
        body = body[: MAX_BODY - 1].rstrip() + "…"
    return {
        "title": f"{cfg['site']['title']} · {d.month}月{d.day}日",
        "body": body,
        "url": f"{site()}/?date={day['date']}",
        "tag": f"digest-{day['date']}",  # a resend replaces the day's notification instead of stacking a second one
        "icon": f"{site()}/icons/icon-192.png",
        "badge": f"{site()}/icons/badge-96.png",
    }


def render_library_push(entry: dict, cfg: dict) -> dict:
    """The notification for a paper added to the library: its short title, its TL;DR, a tap opens its summary."""
    s = entry["summary"]
    zh = bool(s.get("tldr_zh"))
    body = s["tldr_zh"] if zh else s["tldr"]
    return {
        "title": f"{'已收录' if zh else 'Added'} · {_short(entry['title'])}",
        "body": body if len(body) <= MAX_BODY else body[: MAX_BODY - 1].rstrip() + "…",
        "url": f"{site()}/?view=library&open={quote(entry['id'], safe='')}",
        "tag": f"library-{entry['id']}",  # a resubmission replaces the paper's notification
        "icon": f"{site()}/icons/icon-192.png",
        "badge": f"{site()}/icons/badge-96.png",
    }


def render_library_failure(text: str, error: str) -> dict:
    """The notification for a submission that could not be added: what was submitted and why."""
    return {
        "title": f"没能收录 · {_short(text, 40)}",
        "body": error if len(error) <= MAX_BODY else error[: MAX_BODY - 1].rstrip() + "…",
        "url": f"{site()}/?view=library",
        "tag": "library-failed",
        "icon": f"{site()}/icons/icon-192.png",
        "badge": f"{site()}/icons/badge-96.png",
    }


def send_push(payload: dict) -> None:
    """Push the payload to every subscribed device. A device whose subscription expired is dropped; any other failure
    raises after every device was tried."""
    subs = subscriptions()
    if not subs:
        log.info("push: no device has subscribed; nothing to send")
        return

    # Imported here so that `run.py --check` runs with only the standard library and PyYAML installed.
    from py_vapid import Vapid
    from pywebpush import WebPushException, webpush

    vapid = Vapid.from_file(str(KEY))
    subject = "{0.scheme}://{0.netloc}".format(urlparse(site()))  # the VAPID contact: the site's origin
    data = json.dumps(payload, ensure_ascii=False)
    failed = []
    for i, sub in enumerate(subs, 1):
        who = f"push {i}/{len(subs)} {urlparse(sub.get('endpoint', '')).hostname}"
        try:
            # A fresh claims dict per call: pywebpush writes the endpoint's origin into it as "aud".
            r = webpush(sub, data, vapid_private_key=vapid, vapid_claims={"sub": subject},
                        ttl=TTL, headers={"Urgency": "normal"}, timeout=30)
            log.info("%s: %s", who, r.status_code)
        except WebPushException as e:
            status = getattr(e.response, "status_code", None)
            if status in (404, 410):
                log.warning("%s: %s, this device's subscription expired; dropping it", who, status)
                unsubscribe(sub["endpoint"])
                continue
            log.error("%s: %s", who, f"{status} {e.response.text[:200]}" if status else e.message)
            failed.append(f"{i} ({status or 'invalid entry'})")
        except Exception as e:  # network errors, malformed entries
            log.error("%s: %s", who, type(e).__name__)
            failed.append(f"{i} ({type(e).__name__})")
    if failed:
        raise RuntimeError(f"push failed for devices {', '.join(failed)} of {len(subs)}")
