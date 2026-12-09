"""Render the digest as an HTML email and send it over SMTP (Gmail app password works out of the box)."""

from __future__ import annotations

import html
import re
import os
import smtplib
import ssl
from datetime import date
from email.message import EmailMessage

CJK = "'PingFang SC','Hiragino Sans GB','Noto Sans SC','Microsoft YaHei'"
SANS = f"Geist,'Helvetica Neue',Helvetica,Arial,{CJK},sans-serif"
MONO = f"'Geist Mono',SFMono-Regular,Menlo,Consolas,{CJK},monospace"
INK, INK_2, MUTE, TAG = "#111111", "#474747", "#8a8a8a", "#1d4ed8"
LABEL = f"font-family:{MONO};font-size:12px;line-height:1.5;letter-spacing:.08em;text-transform:uppercase"
FONTS = "https://fonts.googleapis.com/css2?family=Geist:wght@400..900&family=Geist+Mono:wght@400;500&display=swap"


# The same blocks the page's Summary dialog shows: (field, English label, Chinese label).
BLOCKS = [("problem", "Problem", "问题"), ("method", "Method", "方法"), ("results", "Results", "结果"), ("why_it_matters", "Why it matters", "意义")]


def _classify(doc: str) -> str:
    """Move repeated inline styles into one <style> block of classes. Inline styles repeat hundreds of times,
    and Gmail clips messages over ~102KB; Gmail and Apple Mail both honor class rules in <head>."""
    classes: dict[str, str] = {}

    def swap(m: re.Match) -> str:
        return f'class="{classes.setdefault(m.group(1), f"c{len(classes)}")}"'

    doc = re.sub(r'style="([^"]*)"', swap, doc)
    css = "".join(f".{c}{{{style}}}" for style, c in classes.items())
    return doc.replace("</head>", f"<style>{css}</style></head>", 1)


def _e(s: str) -> str:
    return html.escape(s or "")


def _paper(p: dict, show_figure: bool) -> str:
    s = p.get("summary") or {}
    score = f" · ★ TOP PICK · {p['score']}/10" if p.get("top_pick") else f'<span style="color:{MUTE}"> · {p["score"]}/10</span>'
    figure = ""
    if show_figure and p.get("figure"):
        figure = (
            f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"><tr>'
            f'<td style="border:1px solid #dddddd;background:#ffffff;padding:12px">'
            f'<a href="{_e(p["url"])}"><img src="{_e(p["figure"])}" width="600" alt="" '
            f'style="display:block;width:100%;max-width:600px;height:auto;border:0"></a></td></tr></table>'
            f'<div style="height:14px;line-height:14px;font-size:0">&nbsp;</div>'
        )
    link = f"color:{INK_2};text-decoration:underline"
    en = s.get("tldr") or p.get("score_reason")
    if s.get("tldr_zh"):
        tldr = (f'<div style="padding-top:6px;font-family:{SANS};font-size:15px;line-height:1.6;color:{INK_2}">{_e(s["tldr_zh"])}</div>'
                f'<div style="padding-top:4px;font-family:{SANS};font-size:13px;line-height:1.45;color:{MUTE}">{_e(en)}</div>')
    else:
        tldr = f'<div style="padding-top:6px;font-family:{SANS};font-size:15px;line-height:1.5;color:{INK_2}">{_e(en)}</div>'
    blocks = ""
    for key, label, label_zh in BLOCKS:
        if not s.get(key):
            continue
        zh_label = f'<span style="font-family:{SANS};letter-spacing:0;text-transform:none;font-weight:600">{label_zh}</span> · ' if s.get(f"{key}_zh") else ""
        zh_text = f'<div style="padding-top:3px;font-family:{SANS};font-size:14px;line-height:1.65;color:{INK_2}">{_e(s[f"{key}_zh"])}</div>' if s.get(f"{key}_zh") else ""
        blocks += (f'<div style="padding-top:12px"><div style="{LABEL};font-size:11px;color:{MUTE}">{zh_label}{label}</div>{zh_text}'
                   f'<div style="padding-top:3px;font-family:{SANS};font-size:13px;line-height:1.5;color:{MUTE}">{_e(s[key])}</div></div>')
    if blocks:
        blocks = f'<div style="margin-top:12px;padding-left:14px;border-left:2px solid #e2e2e2">{blocks}</div>'
    return f"""<tr><td style="padding:40px 0 0">{figure}
<div style="{LABEL};color:{TAG}">{_e(p["categories"][0])}{score}</div>
<div style="padding-top:4px"><a href="{_e(p["url"])}" style="font-family:{SANS};font-size:17px;line-height:1.3;font-weight:700;color:{INK};text-decoration:none">{_e(p["title"])}</a></div>
{tldr}
{blocks}
<div style="padding-top:12px;{LABEL};font-size:11px"><a href="{_e(p["url"])}" style="{link}">Abs ↗</a>&nbsp;&nbsp;&nbsp;<a href="{_e(p["pdf"])}" style="{link}">PDF ↗</a></div>
</td></tr>"""


def render_email(day: dict, cfg: dict) -> tuple[str, str, str]:
    """Return (subject, plain text, html): the top email.top_n papers by score, grouped by the day's sections."""
    ranked = sorted(day["papers"], key=lambda p: p["score"], reverse=True)
    papers = ranked[: cfg["email"]["top_n"]]
    picked = {p["id"]: p for p in papers}
    with_figure = {p["id"] for p in ranked[:3]}
    sections = [(s, [picked[i] for i in s["paper_ids"] if i in picked]) for s in day["sections"]]
    sections = [(sec, ps) for sec, ps in sections if ps]

    ov = day.get("overview") or {}
    headline = ov.get("headline") or "Today's papers"
    headline_zh = ov.get("headline_zh")
    d = date.fromisoformat(day["date"])
    when = f"{d:%b} {d.day}, {d.year}"
    count = f"{len(papers)} of {day['stats']['total']:,} papers"
    web = f"{cfg['site']['url'].rstrip('/')}/?date={day['date']}"
    subject = f"{cfg['email']['subject_prefix']} {day['date']} · {headline_zh or ov.get('headline') or f'{len(papers)} papers'}"

    text = [f"{cfg['site']['title']} · {when}", *([headline_zh] if headline_zh else []), headline, f"{count} · {web}"]
    rows = []
    for sec, ps in sections:
        name, name_zh = sec["name"], sec.get("name_zh")
        text += ["", f"{name_zh} · {name.upper()}" if name_zh else name.upper()]
        zh = f'<span style="font-family:{SANS};font-size:13px;font-weight:600;letter-spacing:0;text-transform:none">{_e(name_zh)}</span> · ' if name_zh else ""
        rows.append(
            f'<tr><td style="padding:44px 0 0"><div style="{LABEL};color:{TAG};padding-bottom:10px;'
            f'border-bottom:1px solid #d4d4d4">{zh}{_e(name)}</div></td></tr>'
        )
        for p in ps:
            s = p.get("summary") or {}
            text += ["", p["title"], *([s["tldr_zh"]] if s.get("tldr_zh") else []), s.get("tldr") or p.get("score_reason", "")]
            for key, label, label_zh in BLOCKS:
                if s.get(key):
                    text += [f"  {label_zh} · {label}", *([f"  {s[key + '_zh']}"] if s.get(key + "_zh") else []), f"  {s[key]}"]
            text.append(p["url"])
            rows.append(_paper(p, p["id"] in with_figure))

    if headline_zh:
        head = (f'<tr><td style="padding-top:12px;font-family:{SANS};font-size:26px;line-height:1.3;font-weight:800;color:{INK}">{_e(headline_zh)}</td></tr>'
                f'<tr><td style="padding-top:8px;font-family:{SANS};font-size:15px;line-height:1.4;color:{MUTE}">{_e(headline)}</td></tr>')
    else:
        head = (f'<tr><td style="padding-top:12px;font-family:{SANS};font-size:26px;line-height:1.15;font-weight:800;'
                f'letter-spacing:-.03em;color:{INK}">{_e(headline)}</td></tr>')

    body = f"""<!DOCTYPE html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><link href="{FONTS}" rel="stylesheet"></head>
<body style="margin:0;padding:0;background:#fafafa">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="background:#fafafa"><tr><td align="center" style="padding:36px 16px 56px">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="max-width:640px">
<tr><td style="{LABEL};color:{MUTE}">{_e(cfg["site"]["title"])} · {_e(when)}</td></tr>
{head}
<tr><td style="padding-top:16px;{LABEL}"><a href="{_e(web)}" style="color:{INK};text-decoration:underline">{_e(count)} · Open on the web ↗</a></td></tr>
{"".join(rows)}
</table></td></tr></table></body></html>"""
    return subject, "\n".join(text), _classify(body)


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
