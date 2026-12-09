"""The library: papers added one at a time through a GitHub issue, kept newest first in docs/data/library.json.

The issue form gives a link, DOI, title or PDF. Plain HTTP gathers what it can (arXiv metadata, PDF text, DOI
metadata, page text), one Claude call with web search and fetch identifies and summarizes the paper, and every
field is checked before it is written. Everything fetched and everything Claude returns is untrusted data.
"""

from __future__ import annotations

import difflib
import hashlib
import io
import ipaddress
import json
import logging
import os
import re
import socket
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote, urljoin, urlparse
from zoneinfo import ZoneInfo

from digest import fetch, llm, notify

log = logging.getLogger(__name__)
logging.getLogger("pypdf").setLevel(logging.ERROR)  # it warns about every malformed number in a PDF

LIBRARY = Path(__file__).parent.parent / "docs" / "data" / "library.json"
TZ = ZoneInfo("Asia/Singapore")  # the day a paper counts as added
UA = {"User-Agent": "embodied-times/1.0"}
MAX_FETCH = 30 * 1024 * 1024
PDF_PAGES = 25
MAX_TEXT = 60_000

LINK_FIELD, NOTE_FIELD = "link or title", "my note"  # the issue form's labels, lowercased; each heads a "###" section

NEW_ID = r"\d{4}\.\d{4,5}"
OLD_ID = r"[a-z][a-z\-]*(?:\.[A-Z]{2})?/\d{7}"
ARXIV_REFS = [  # where an arXiv id shows up in a submission, most specific first
    re.compile(rf"arxiv\.org/(?:abs|pdf|html)/({NEW_ID}|{OLD_ID})"),
    re.compile(rf"(?i:arxiv)[:.]\s*({NEW_ID}|{OLD_ID})"),  # arXiv:2612.10741, 10.48550/arXiv.2612.10741
    re.compile(rf"^\s*({NEW_ID})(?:v\d+)?\s*$"),  # a bare new-style id
]
ARXIV_ID = re.compile(rf"^(?:{NEW_ID}|{OLD_ID})$")
DOI = re.compile(r"\b(10\.\d{4,9}/[^\s\"'<>\[\]()]+)")
URL = re.compile(r"https?://[^\s<>\"'()\[\]]+")
INTERESTING_LINK = re.compile(r"arxiv\.org/(?:abs|pdf)/|github\.com/[^/]+/[^/]+|doi\.org/|openreview\.net/|\.pdf(?:$|\?)", re.I)
TEXT_FIELDS = [k for k in llm.SUMMARY_SCHEMA["required"] if k != "tags"]
KEPT = ("note", "figure", "code", "project")  # a resubmission without these keeps the earlier ones


class LibraryError(RuntimeError):
    """A submission that cannot become a library entry; the message is shown on the issue."""


# ---------------------------------------------------------------- the issue


def parse_issue(title: str, body: str) -> tuple[str, str]:
    """(link or title text, note) from an issue form's body; without the form, the whole body, else the title."""
    sections: dict[str, list[str]] = {}
    key = None
    for line in (body or "").splitlines():
        if line.startswith("### "):
            key = line[4:].strip().lower()
            sections[key] = []
        elif key is not None:
            sections[key].append(line)
    answer = {k: "\n".join(v).strip() for k, v in sections.items()}
    answer = {k: "" if v == "_No response_" else v for k, v in answer.items()}
    text = answer.get(LINK_FIELD, "") if sections else (body or "").strip()
    if not text:  # the form left empty, the paper named in the issue title
        text = re.sub(r"^\s*add paper\s*:?", "", title or "", flags=re.I).strip()
    return text, answer.get(NOTE_FIELD, "")


def is_attachment(url: str) -> bool:
    """A file dropped into the issue: github.com/user-attachments/..., <owner>/<repo>/files/..., *.githubusercontent.com."""
    u = urlparse(url)
    host = (u.hostname or "").lower()
    if host == "github.com":
        return u.path.startswith("/user-attachments/") or re.match(r"^/[^/]+/[^/]+/files/\d+/", u.path) is not None
    return host.endswith(".githubusercontent.com")


def find_arxiv_id(text: str) -> str | None:
    for pattern in ARXIV_REFS:
        m = pattern.search(text)
        if m:
            return m.group(1)
    return None


def find_doi(text: str) -> str | None:
    m = DOI.search(text)
    return m.group(1).rstrip(".,;") if m else None


# ---------------------------------------------------------------- fetching


def _check_url(url: str) -> None:
    """Only http(s) to public addresses, so neither a submitted link nor a redirect from one reaches the runner's network."""
    u = urlparse(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise LibraryError(f"not an http(s) link: {url[:200]}")
    try:
        addresses = {info[4][0].split("%")[0] for info in socket.getaddrinfo(u.hostname, None)}
    except socket.gaierror as e:
        raise LibraryError(f"cannot resolve {u.hostname}: {e}") from None
    if not all(ipaddress.ip_address(a).is_global for a in addresses):
        raise LibraryError(f"{u.hostname} is not a public address")


class _CheckedRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_opener = urllib.request.build_opener(_CheckedRedirects)


def _get(url: str, accept: str | None = None) -> tuple[bytes, str, str]:
    """(body, content type, final URL) of a GET, refusing more than MAX_FETCH bytes."""
    _check_url(url)
    req = urllib.request.Request(url, headers={**UA, **({"Accept": accept} if accept else {})})
    with _opener.open(req, timeout=60) as r:
        if int(r.headers.get("Content-Length") or 0) > MAX_FETCH:
            raise LibraryError(f"{url[:200]} is over {MAX_FETCH >> 20} MB")
        body = r.read(MAX_FETCH + 1)
        if len(body) > MAX_FETCH:
            raise LibraryError(f"{url[:200]} is over {MAX_FETCH >> 20} MB")
        return body, r.headers.get_content_type(), r.geturl()


ATOM = {"a": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}


def arxiv_meta(arxiv_id: str) -> dict | None:
    """Title, authors, abstract, categories (primary first) and year from the arXiv API, or None for an unknown id."""
    body, _, _ = _get(f"https://export.arxiv.org/api/query?id_list={quote(arxiv_id, safe='/')}")
    entry = ET.fromstring(body).find("a:entry", ATOM)
    if entry is None or "/abs/" not in (entry.findtext("a:id", "", ATOM)):
        return None
    text = lambda path: re.sub(r"\s+", " ", entry.findtext(path, "", ATOM)).strip()  # noqa: E731
    cats = [c.get("term") for c in entry.findall("a:category", ATOM) if c.get("term")]
    primary = entry.find("arxiv:primary_category", ATOM)
    if primary is not None and primary.get("term") in cats:
        cats.remove(primary.get("term"))
        cats.insert(0, primary.get("term"))
    return {
        "id": arxiv_id,
        "title": text("a:title"),
        "authors": [re.sub(r"\s+", " ", a.findtext("a:name", "", ATOM)).strip() for a in entry.findall("a:author", ATOM)],
        "abstract": text("a:summary"),
        "categories": cats,
        "year": int(text("a:published")[:4]) if text("a:published")[:4].isdigit() else None,
    }


def doi_meta(doi: str) -> str:
    """The DOI's citation record from doi.org, as text lines."""
    body, _, _ = _get(f"https://doi.org/{quote(doi, safe='/')}", accept="application/vnd.citationstyles.csl+json")
    csl = json.loads(body)
    first = lambda v: (v[0] if isinstance(v, list) and v else v) or ""  # noqa: E731
    event = csl.get("event")
    return _record({
        "DOI": doi,
        "Title": first(csl.get("title")),
        "Authors": [" ".join(filter(None, [a.get("given"), a.get("family")])) or a.get("literal", "") for a in csl.get("author", [])],
        "Published in": first(csl.get("container-title")) or (event.get("name") if isinstance(event, dict) else event),
        "Issued": "-".join(str(x) for x in (csl.get("issued", {}).get("date-parts") or [[]])[0]),
        "Publisher": csl.get("publisher"),
        "Type": csl.get("type"),
        "URL": csl.get("URL"),
        "Abstract": re.sub(r"<[^>]+>", " ", csl.get("abstract") or ""),
    })


def openreview_id(url: str) -> str | None:
    """The forum id of an openreview.net forum/pdf link."""
    u = urlparse(url)
    if not (u.hostname or "").lower().endswith("openreview.net"):
        return None
    m = re.search(r"(?:^|&)id=([A-Za-z0-9_-]+)", u.query)
    return m.group(1) if m else None


def openreview_meta(forum: str, hint: str) -> str | None:
    """The paper's record from OpenReview. Its pages, PDFs and id lookups sit behind a bot challenge; only its
    search answers, so search for the words the user gave and keep the note whose id is the forum's."""
    if not hint:
        return None
    body, _, _ = _get(f"https://api2.openreview.net/notes/search?term={quote(hint[:300])}&source=forum&limit=25")
    note = next((n for n in json.loads(body).get("notes") or [] if forum in (n.get("id"), n.get("forum"))), None)
    if not note:
        return None
    val = lambda v: v.get("value") if isinstance(v, dict) else v  # noqa: E731
    c = note.get("content") or {}
    return _record({
        "OpenReview forum": f"https://openreview.net/forum?id={forum}",
        "Title": val(c.get("title")),
        "Authors": val(c.get("authors")) or [],
        "Venue": val(c.get("venue")) or val(c.get("venueid")),
        "Abstract": val(c.get("abstract")),
        "PDF": f"https://openreview.net/pdf?id={forum}" if val(c.get("pdf")) else None,
    })


def _record(fields: dict) -> str:
    """"Key: value" lines for the prompt; lists joined, empty fields dropped."""
    return "\n".join(f"{k}: {_squeeze(', '.join(map(str, v)) if isinstance(v, list) else str(v))}" for k, v in fields.items() if v)


def pdf_text(body: bytes) -> str:
    """Text of the first PDF_PAGES pages, at most MAX_TEXT characters."""
    from pypdf import PdfReader  # imported here so the daily job runs without it

    reader = PdfReader(io.BytesIO(body))
    parts, size = [], 0
    for page in reader.pages[:PDF_PAGES]:
        parts.append(page.extract_text() or "")
        size += len(parts[-1])
        if size >= MAX_TEXT:
            break
    return _squeeze("\n".join(parts), keep_lines=True)[:MAX_TEXT]


class _PageText(HTMLParser):
    """Visible text, the citation/Open Graph meta tags, and links to papers, code and PDFs of an HTML page."""

    SKIP = {"script", "style", "noscript", "svg", "template"}
    BLOCK = {"p", "div", "br", "li", "h1", "h2", "h3", "h4", "tr", "section", "article", "title"}

    def __init__(self, base: str) -> None:
        super().__init__(convert_charrefs=True)
        self.base, self.skip = base, 0
        self.text: list[str] = []
        self.meta: list[str] = []
        self.links: list[str] = []

    def handle_starttag(self, tag: str, attrs: list) -> None:
        a = dict(attrs)
        if tag in self.SKIP:
            self.skip += 1
        elif tag == "meta":
            name = (a.get("name") or a.get("property") or "").lower()
            if (name.startswith(("citation_", "og:", "dc.")) or name == "description") and a.get("content"):
                self.meta.append(f"{name}: {a['content']}")
        elif tag == "a" and INTERESTING_LINK.search(a.get("href") or ""):
            link = urljoin(self.base, a["href"])
            if link not in self.links:
                self.links.append(link)
        if tag in self.BLOCK:
            self.text.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self.SKIP and self.skip:
            self.skip -= 1

    def handle_data(self, data: str) -> None:
        if not self.skip:
            self.text.append(data)


def page_text(body: bytes, url: str) -> str:
    page = _PageText(url)
    page.feed(body.decode("utf-8", "replace"))
    parts = page.meta[:60] + (["Links on the page:"] + page.links[:40] if page.links else []) + ["", "".join(page.text)]
    return _squeeze("\n".join(parts), keep_lines=True)[:MAX_TEXT]


def document(url: str) -> tuple[str, str, bool]:
    """(heading, text, is_pdf) of a PDF or web page."""
    body, ctype, final = _get(url)
    if ctype == "application/pdf" or b"%PDF-" in body[:1024]:
        return f"PDF text, first {PDF_PAGES} pages, from {final}", pdf_text(body), True
    return f"Web page text from {final}", page_text(body, final), False


def _squeeze(s: str, keep_lines: bool = False) -> str:
    if not keep_lines:
        return re.sub(r"\s+", " ", s).strip()
    s = re.sub(r"[ \t\r\f\v]+", " ", s)
    return re.sub(r"\n\s*\n\s*(\n\s*)+", "\n\n", s).strip()


# ---------------------------------------------------------------- one submission


def gather(text: str) -> dict:
    """What plain HTTP finds for a submission: its kind, an arXiv record, a DOI, and material for the Claude prompt.
    A fetch that fails is noted in the material and skipped; Claude can still search."""
    urls = [u.rstrip(".,;") for u in URL.findall(text)]
    attachments = [u for u in urls if is_attachment(u)]
    links = [u for u in urls if u not in attachments]
    arxiv_id = find_arxiv_id(text)
    doi = None if arxiv_id else find_doi(text)
    host = (urlparse(links[0]).hostname or "").lower() if links else ""
    if arxiv_id:
        kind = "arxiv"
    elif attachments or (links and urlparse(links[0]).path.lower().endswith(".pdf")):
        kind = "pdf"
    elif doi and (not links or host.endswith("doi.org")):
        kind = "doi"
    else:
        kind = "url" if links else "title"

    material: list[tuple[str, str]] = []
    problems: list[str] = []
    arxiv = None
    if arxiv_id:
        try:
            arxiv = arxiv_meta(arxiv_id)
        except Exception as e:
            problems.append(f"arXiv API for {arxiv_id}: {e}")
        if arxiv:
            material.append(("arXiv record", _record(arxiv)))
        else:
            problems.append(f"arXiv has no paper {arxiv_id}")
    if doi:
        try:
            material.append(("DOI record from doi.org", doi_meta(doi)))
        except Exception as e:
            problems.append(f"doi.org for {doi}: {e}")
    hint = _squeeze(URL.sub(" ", text))
    for url in links:
        forum = openreview_id(url)
        if not forum:
            continue
        try:
            record = openreview_meta(forum, hint)
        except Exception as e:
            record = None
            problems.append(f"OpenReview search for {forum}: {e}")
        if record:
            material.append(("OpenReview record", record))
        elif not hint and len(links) == 1 and not attachments:
            raise LibraryError("OpenReview blocks automated access, so a bare OpenReview link cannot be looked up. "
                               "Edit the issue and add the paper's title after the link · OpenReview 拦截自动访问，"
                               "请编辑 Issue，在链接后面加上论文标题")
    pdf = None  # the submitted PDF, when the paper has no better link to one
    for url in [f"https://arxiv.org/pdf/{arxiv['id']}"] if arxiv else [u for u in attachments + links if not openreview_id(u)]:
        try:
            heading, body, is_pdf = document(url)
        except Exception as e:
            problems.append(f"{url[:200]}: {e}")
            continue
        if not body.strip():
            problems.append(f"{url[:200]}: no text")
            continue
        material.append((heading, body))
        if is_pdf and not arxiv:
            pdf = url
            kind = "pdf" if kind == "url" else kind
        break
    if problems:
        material.append(("Fetch problems", "\n".join(problems)))
    log.info("submission kind %s; material: %s", kind, ", ".join(h for h, _ in material) or "none")
    return {"kind": kind, "input": text, "links": links + attachments, "pdf": pdf, "arxiv": arxiv, "doi": doi, "material": material}


def _fence(s: str) -> str:
    """Untrusted text cannot close the tag it sits in."""
    return re.sub(r"</\s*(submission|material)", r"< /\1", s, flags=re.I)


def prompt(found: dict) -> str:
    material = "\n\n".join(f"## {h}\n{_fence(b)}" for h, b in found["material"])
    return (f'<submission kind="{found["kind"]}">\n{_fence(found["input"])}\n</submission>\n\n'
            f"<material>\n{material or 'Nothing could be fetched. Find the paper with WebSearch and WebFetch.'}\n</material>")


def _text(v, cap: int) -> str:
    return _squeeze(v)[:cap] if isinstance(v, str) else ""


def _link(v) -> str | None:
    s = _text(v, 2000)
    u = urlparse(s)
    return s if u.scheme in ("http", "https") and u.hostname and " " not in s else None


def _norm(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", title.lower()).strip()


def same_title(a: str, b: str) -> bool:
    a, b = _norm(a), _norm(b)
    return bool(a and b) and ((min(len(a), len(b)) >= 20 and (a in b or b in a))  # "X: subtitle" vs "X"
                              or difflib.SequenceMatcher(None, a, b).ratio() >= 0.8)


def build_entry(out: dict, found: dict, issue: int, note: str) -> dict:
    """A library entry from Claude's reply and what was gathered, with every field checked."""
    title = _text(out.get("title"), 500)
    if not title:
        raise LibraryError("Claude could not identify one paper from this submission")
    summary: dict = {k: _text(out.get(k), 2000) for k in TEXT_FIELDS}
    if not all(summary.values()):
        raise LibraryError(f"Claude's summary is missing {', '.join(k for k, v in summary.items() if not v)}")
    summary["tags"] = [t for t in (_text(x, 40).lower() for x in (out.get("tags") or [])[:6]) if t]
    summary = {k: summary[k] for k in llm.SUMMARY_SCHEMA["required"]}

    given = found["arxiv"]  # the submission named this arXiv paper: its record is authoritative
    arxiv = given
    claimed = _text(out.get("arxiv_id"), 40)
    claimed = re.sub(r"v\d+$", "", claimed.removeprefix("arXiv:").removeprefix("arxiv:"))
    if not arxiv and ARXIV_ID.match(claimed):
        try:
            arxiv = arxiv_meta(claimed)
        except Exception as e:
            log.warning("could not check arXiv %s: %s", claimed, e)
        if arxiv and not same_title(arxiv["title"], title):
            log.warning("Claude's arXiv %s is %r, not %r; dropping it", claimed, arxiv["title"], title)
            arxiv = None

    year = out.get("year") if isinstance(out.get("year"), int) else 0
    year = year if 1900 <= year <= datetime.now(TZ).year + 1 else (arxiv or {}).get("year")
    authors = [a for a in (_text(x, 200) for x in (out.get("authors") or [])[:100]) if a]
    url = (_link(out.get("url")) or (arxiv and f"https://arxiv.org/abs/{arxiv['id']}")
           or (found["doi"] and f"https://doi.org/{found['doi']}") or (found["links"] or [None])[0])
    if not url:
        raise LibraryError(f"no web page found for {title!r}")
    if arxiv:
        pid = arxiv["id"]
    elif found["doi"]:
        pid = "doi-" + re.sub(r"[^a-z0-9]+", "-", found["doi"].lower()).strip("-")[:80]
    else:
        pid = hashlib.sha1(_norm(title).encode()).hexdigest()[:10]
    return {
        "id": pid,
        "added": datetime.now(TZ).date().isoformat(),
        "issue": issue,
        "source": {"kind": found["kind"], "input": _text(found["input"], 500)},
        "title": given["title"] if given else title,
        "authors": given["authors"] if given else authors or (arxiv or {}).get("authors", []),
        "venue": _text(out.get("venue"), 120) or None,
        "year": year,
        "url": url,
        "pdf": _link(out.get("pdf")) or (arxiv and f"https://arxiv.org/pdf/{arxiv['id']}") or found["pdf"],
        "code": _link(out.get("code")),
        "project": _link(out.get("project")),
        "arxiv_id": arxiv["id"] if arxiv else None,
        "abstract": given["abstract"] if given else _text(out.get("abstract"), 5000) or (arxiv or {}).get("abstract", ""),
        "categories": arxiv["categories"] if arxiv else [],
        "figure": fetch.find_figure(arxiv["id"]) if arxiv else None,
        "note": _text(note, 1000) or None,
        "summary": summary,
    }


# ---------------------------------------------------------------- library.json


def load() -> dict:
    return json.loads(LIBRARY.read_text()) if LIBRARY.exists() else {"papers": []}


def upsert(entry: dict) -> tuple[dict, bool]:
    """Write the entry into library.json, newest first. The same paper (id, arXiv id or title) is updated in place:
    it keeps its id and the day it was first added, and the KEPT fields the new entry lacks (web search does not
    find the same code and project links every time). Returns (the entry as written, whether it is new).
    Running it twice changes nothing more."""
    papers = load()["papers"]
    old = next((p for p in papers if p["id"] == entry["id"] or _norm(p["title"]) == _norm(entry["title"])
                or (entry["arxiv_id"] and p.get("arxiv_id") == entry["arxiv_id"])), None)
    if old:
        entry = {**entry, "id": old["id"], "added": old["added"], **{k: entry[k] or old.get(k) for k in KEPT}}
    papers = [entry] + [p for p in papers if p is not old]
    papers.sort(key=lambda p: (p["added"], p["issue"]), reverse=True)
    LIBRARY.parent.mkdir(parents=True, exist_ok=True)
    tmp = LIBRARY.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"papers": papers}, ensure_ascii=False, indent=1))
    os.replace(tmp, LIBRARY)
    return entry, old is None


def add_from_issue(issue: int, title: str, body: str, cfg: dict) -> tuple[dict, bool]:
    """Gather, describe with Claude, check and upsert the paper an issue submits. Returns (entry, is new)."""
    text, note = parse_issue(title, body)
    if not text:
        raise LibraryError("the issue has no link, DOI, title or PDF")
    found = gather(text)
    out = llm.describe_paper(prompt(found), cfg)
    if not out:
        raise LibraryError("Claude did not answer; see the run log")
    return upsert(build_entry(out, found, issue, note))


# ---------------------------------------------------------------- the reply on the issue


def _md(s: str) -> str:
    return re.sub(r"([\\`*_{}\[\]()#+!<>|~])", r"\\\1", s)


def reply(entry: dict, new: bool, cfg: dict) -> str:
    s = entry["summary"]
    where = entry["venue"] or (str(entry["year"]) if entry["year"] else "")
    head = "已收录 · Added" if new else f"已更新 · Updated (first added {entry['added']})"
    return (f"{head}: **{_md(entry['title'])}**{f' ({_md(where)})' if where else ''}\n\n"
            f"> {_md(s['tldr_zh'])}\n>\n> {_md(s['tldr'])}\n\n{notify.render_library_push(entry, cfg)['url']}\n")


def failure_reply(error: str) -> str:
    env = os.environ
    log_link = (f"{env['GITHUB_SERVER_URL']}/{env['GITHUB_REPOSITORY']}/actions/runs/{env['GITHUB_RUN_ID']}"
                if env.get("GITHUB_RUN_ID") else "")
    return (f"没能收录 · Could not add this paper: {_md(error[:500])}\n\n"
            f"Edit this issue to try again.{f' Run log: {log_link}' if log_link else ''}\n")
