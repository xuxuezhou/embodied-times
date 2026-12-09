"""Fetch today's arXiv announcements from the official RSS feed."""

from __future__ import annotations

import re
import urllib.request
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime

RSS_URL = "https://rss.arxiv.org/rss/{cats}"
NS = {
    "arxiv": "http://arxiv.org/schemas/atom",
    "dc": "http://purl.org/dc/elements/1.1/",
}


def fetch_feed(categories: list[str], timeout: int = 60) -> bytes:
    url = RSS_URL.format(cats="+".join(categories))
    req = urllib.request.Request(url, headers={"User-Agent": "paper-digest/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def parse_feed(xml_bytes: bytes, announce_types: list[str]) -> tuple[str | None, list[dict]]:
    """Return (announcement date YYYY-MM-DD, papers)."""
    root = ET.fromstring(xml_bytes)
    channel = root.find("channel")
    date = None
    pub = channel.findtext("pubDate") if channel is not None else None
    if pub:
        date = parsedate_to_datetime(pub).date().isoformat()

    papers: dict[str, dict] = {}
    for item in root.iter("item"):
        atype = (item.findtext("arxiv:announce_type", namespaces=NS) or "").strip()
        if atype not in announce_types:
            continue
        link = (item.findtext("link") or "").strip()
        arxiv_id = link.rsplit("/", 1)[-1]
        if not arxiv_id or arxiv_id in papers:
            continue
        desc = item.findtext("description") or ""
        abstract = desc.split("Abstract:", 1)[-1].strip()
        abstract = re.sub(r"\s+", " ", abstract)
        authors = [a.strip() for a in (item.findtext("dc:creator", namespaces=NS) or "").split(",") if a.strip()]
        cats = [c.text.strip() for c in item.findall("category") if c.text]
        papers[arxiv_id] = {
            "id": arxiv_id,
            "title": re.sub(r"\s+", " ", (item.findtext("title") or "").strip()),
            "authors": authors,
            "abstract": abstract,
            "categories": cats,
            "announce_type": atype,
            "url": f"https://arxiv.org/abs/{arxiv_id}",
            "pdf": f"https://arxiv.org/pdf/{arxiv_id}",
        }
    return date, list(papers.values())
