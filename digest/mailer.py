"""Render the digest as an HTML email and send it over SMTP (Gmail app password works out of the box)."""

from __future__ import annotations

import html
import os
import smtplib
import ssl
from email.message import EmailMessage

ACCENT = "#c2410c"


def _e(s: str) -> str:
    return html.escape(s or "")


def render_email(day: dict, cfg: dict) -> tuple[str, str, str]:
    """Return (subject, plain text, html)."""
    n = cfg["email"]["top_n"]
    papers = day["papers"][:n]
    ov = day.get("overview") or {}
    site = cfg["site"]["url"].rstrip("/") + "/"
    subject = f"{cfg['email']['subject_prefix']} {day['date']} · {ov.get('headline') or f'{len(papers)} papers'}"

    text_lines = [f"{cfg['site']['title']} — {day['date']}", "", ov.get("overview", ""), ""]
    cards = []
    for i, p in enumerate(papers, 1):
        s = p.get("summary") or {}
        authors = ", ".join(p["authors"][:4]) + (" et al." if len(p["authors"]) > 4 else "")
        text_lines += [f"{i}. {p['title']} ({p['score']}/10)", f"   {authors}", f"   {s.get('tldr', '')}", f"   {p['url']}", ""]
        tags = " ".join(
            f'<span style="display:inline-block;background:#f4f1ec;color:#57534e;border-radius:10px;padding:1px 8px;margin:0 4px 4px 0;font-size:12px">{_e(t)}</span>'
            for t in s.get("tags", [])
        )
        detail = ""
        if s:
            detail = (
                f'<p style="margin:6px 0;font-size:14px;line-height:1.5"><b>Method.</b> {_e(s["method"])}</p>'
                f'<p style="margin:6px 0;font-size:14px;line-height:1.5"><b>Results.</b> {_e(s["results"])}</p>'
                f'<p style="margin:6px 0;font-size:14px;line-height:1.5;color:#57534e"><b>Why it matters.</b> {_e(s["why_it_matters"])}</p>'
            )
        cards.append(
            f"""<tr><td style="padding:18px 0;border-top:1px solid #e7e5e4">
<div style="font-size:12px;color:#78716c;margin-bottom:4px">#{i} · {_e(" · ".join(p["categories"][:3]))} · <b style="color:{ACCENT}">{p["score"]}/10</b></div>
<a href="{_e(p["url"])}" style="font-size:17px;font-weight:600;color:#1c1917;text-decoration:none;line-height:1.35">{_e(p["title"])}</a>
<div style="font-size:13px;color:#78716c;margin:4px 0 8px">{_e(authors)}</div>
<p style="margin:6px 0;font-size:15px;line-height:1.5"><b>TL;DR</b> {_e(s.get("tldr") or p["abstract"][:300])}</p>
{detail}
<div style="margin-top:8px">{tags}</div>
<div style="font-size:13px;margin-top:6px"><a href="{_e(p["url"])}" style="color:{ACCENT}">arXiv</a> · <a href="{_e(p["pdf"])}" style="color:{ACCENT}">PDF</a></div>
</td></tr>"""
        )

    themes = "".join(
        f'<li style="margin:4px 0"><b>{_e(t["name"])}</b> — {_e(t["description"])}</li>' for t in ov.get("themes", [])
    )
    body = f"""<!DOCTYPE html><html><head><meta charset="utf-8"></head><body style="margin:0;background:#faf9f7;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Helvetica,Arial,sans-serif;color:#1c1917">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr><td align="center" style="padding:24px 12px">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:680px;background:#fff;border-radius:12px;padding:28px">
<tr><td>
<div style="font-size:13px;color:#78716c;letter-spacing:.04em;text-transform:uppercase">{_e(cfg["site"]["title"])} · {_e(day["date"])}</div>
<h1 style="font-size:24px;line-height:1.3;margin:8px 0 12px">{_e(ov.get("headline", "Today's papers"))}</h1>
<p style="font-size:15px;line-height:1.6;margin:0 0 12px">{_e(ov.get("overview", ""))}</p>
{f'<ul style="font-size:14px;line-height:1.5;padding-left:18px;margin:0 0 8px">{themes}</ul>' if themes else ""}
<div style="font-size:13px;color:#78716c;margin:8px 0 4px">{day["stats"]["total"]} papers announced · {day["stats"]["selected"]} selected · <a href="{_e(site)}" style="color:{ACCENT}">open on the web</a></div>
</td></tr>
{"".join(cards)}
</table></td></tr></table></body></html>"""
    return subject, "\n".join(text_lines), body


def _clean(v: str) -> str:
    # Gmail shows app passwords as "abcd efgh ijkl mnop"; pasted secrets can also carry newlines.
    return "".join(v.split())


def _deliver(host: str, port: int, user: str, password: str, msg: EmailMessage) -> None:
    ctx = ssl.create_default_context()
    if port == 465:
        with smtplib.SMTP_SSL(host, port, context=ctx, timeout=30) as s:
            s.login(user, password)
            s.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=30) as s:
            s.starttls(context=ctx)
            s.login(user, password)
            s.send_message(msg)


def send_email(subject: str, text: str, html_body: str) -> None:
    host = os.environ.get("SMTP_HOST") or "smtp.gmail.com"
    port = int(os.environ.get("SMTP_PORT") or "465")
    user = _clean(os.environ["SMTP_USER"])
    password = _clean(os.environ["SMTP_PASSWORD"])
    recipients = [_clean(r) for r in (os.environ.get("EMAIL_TO") or user).split(",") if r.strip()]

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = os.environ.get("EMAIL_FROM") or user
    msg["To"] = ", ".join(recipients)
    msg.set_content(text)
    msg.add_alternative(html_body, subtype="html")

    # Shape only, never the values: helps spot a wrong secret.
    print(f"SMTP user: {len(user)} chars, has @: {'@' in user}; password: {len(password)} chars, "
          f"letters only: {password.isalpha()}, ascii: {password.isascii()}; recipients: {len(recipients)}", flush=True)
    ports = [port] + ([587] if port == 465 else [])
    for i, p in enumerate(ports):
        try:
            _deliver(host, p, user, password, msg)
            return
        except smtplib.SMTPAuthenticationError as e:
            raise RuntimeError(
                f"SMTP login rejected for {user!r} ({e.smtp_code}): {e.smtp_error.decode(errors='replace')}. "
                "For Gmail, SMTP_PASSWORD must be a 16-letter app password, not your account password."
            ) from e
        except (smtplib.SMTPServerDisconnected, OSError) as e:
            if i == len(ports) - 1:
                raise RuntimeError(f"SMTP to {host} failed on ports {ports}: {e!r}") from e
