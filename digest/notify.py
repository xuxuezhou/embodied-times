"""Web Push to every subscribed device: the day's headline and top picks, or a paper just added to the library."""

from __future__ import annotations

import json
import logging
import os
from datetime import date
from urllib.parse import quote, urlparse

log = logging.getLogger(__name__)

TTL = 12 * 3600  # a phone that stays offline longer than this skips the day
MAX_BODY = 180


def _short(title: str, limit: int = 32) -> str:
    """The name before the colon ("EdgeWAM: An Efficient ..." -> "EdgeWAM"), else the title cut to `limit` characters."""
    name = title.split(":", 1)[0].strip()
    return name if len(name) <= limit else name[: limit - 1].rstrip() + "…"


def render_push(day: dict, cfg: dict) -> dict:
    """The notification: Chinese date in the title, headline and top picks in the body, a tap opens that day's page."""
    ov = day.get("overview") or {}
    d = date.fromisoformat(day["date"])
    site = cfg["site"]["url"].rstrip("/")
    body = ov.get("headline_zh") or ov.get("headline") or f"{len(day['papers'])} 篇新论文"
    picks = [_short(p["title"]) for p in day["papers"] if p.get("top_pick")]
    if picks:
        body += "\n精选：" + "；".join(picks)
    if len(body) > MAX_BODY:
        body = body[: MAX_BODY - 1].rstrip() + "…"
    return {
        "title": f"{cfg['site']['title']} · {d.month}月{d.day}日",
        "body": body,
        "url": f"{site}/?date={day['date']}",
        "tag": f"digest-{day['date']}",  # a resend replaces the day's notification instead of stacking a second one
        "icon": f"{site}/icons/icon-192.png",
        "badge": f"{site}/icons/badge-96.png",
    }


def render_library_push(entry: dict, cfg: dict) -> dict:
    """The notification for a paper added to the library: its short title, its TL;DR, a tap opens its summary."""
    site = cfg["site"]["url"].rstrip("/")
    s = entry["summary"]
    zh = bool(s.get("tldr_zh"))
    body = s["tldr_zh"] if zh else s["tldr"]
    return {
        "title": f"{'已收录' if zh else 'Added'} · {_short(entry['title'])}",
        "body": body if len(body) <= MAX_BODY else body[: MAX_BODY - 1].rstrip() + "…",
        "url": f"{site}/?view=library&open={quote(entry['id'], safe='')}",
        "tag": f"library-{entry['id']}",  # a resubmission replaces the paper's notification
        "icon": f"{site}/icons/icon-192.png",
        "badge": f"{site}/icons/badge-96.png",
    }


def _subscriptions() -> list[dict]:
    raw = os.environ.get("PUSH_SUBSCRIPTIONS") or "[]"
    try:
        subs = json.loads(raw)
    except json.JSONDecodeError as e:
        raise RuntimeError(f"PUSH_SUBSCRIPTIONS must be a JSON array of subscriptions: {e}") from None
    return [subs] if isinstance(subs, dict) else subs  # one device's JSON, pasted as is, also works


def send_push(payload: dict, subject: str) -> None:
    """Push the payload to every subscription in PUSH_SUBSCRIPTIONS, signed with VAPID_PRIVATE_KEY.
    An expired subscription is logged and skipped; any other failure raises after every device was tried."""
    subs = _subscriptions()
    if not subs:
        log.info("push: PUSH_SUBSCRIPTIONS is empty; nothing to send")
        return
    key = (os.environ.get("VAPID_PRIVATE_KEY") or "").strip()
    if not key:
        raise RuntimeError("VAPID_PRIVATE_KEY is not set")

    # Imported here so that `run.py --check` runs with only the standard library and PyYAML installed.
    from py_vapid import Vapid
    from pywebpush import WebPushException, webpush

    vapid = Vapid.from_pem(key.encode()) if key.startswith("-----BEGIN") else key  # PEM text; pywebpush reads a path or base64url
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
                log.warning("%s: %s, this device's subscription expired; remove entry %d from PUSH_SUBSCRIPTIONS", who, status, i)
                continue
            log.error("%s: %s", who, f"{status} {e.response.text[:200]}" if status else e.message)
            failed.append(f"{i} ({status or 'invalid entry'})")
        except Exception as e:  # network errors, malformed entries
            log.error("%s: %s", who, type(e).__name__)
            failed.append(f"{i} ({type(e).__name__})")
    if failed:
        raise RuntimeError(f"push failed for entries {', '.join(failed)} of {len(subs)} in PUSH_SUBSCRIPTIONS")
