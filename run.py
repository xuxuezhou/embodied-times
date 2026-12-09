"""Daily pipeline: fetch arXiv -> rate -> summarize top papers -> write docs/data -> deliver (push, email).

Usage:
  python run.py                    # full run
  python run.py --no-deliver       # build the site data only
  python run.py --limit 80         # rate only the first 80 papers (cheap test)
  python run.py --feed feed.xml    # use a saved RSS file instead of downloading
  python run.py --check [FILE]     # only say whether a new day is ready to build (new=true|false); save the feed to FILE
  python run.py --deliver          # deliver the latest saved day through every enabled channel, once the site lists it
  python run.py --resummarize      # rewrite summaries and overview of the latest saved day (or --resummarize DATE)
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import yaml

from digest import fetch, llm, mailer, notify

ROOT = Path(__file__).parent
DATA = ROOT / "docs" / "data"

log = logging.getLogger("digest")

TOP_PICKS = 3


def load_config() -> dict:
    return yaml.safe_load((ROOT / "config.yaml").read_text())


def set_output(key: str, value: str) -> None:
    """Hand a value to later GitHub Actions steps; does nothing outside Actions."""
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            f.write(f"{key}={value}\n")


def pending(xml: bytes, cfg: dict, force: bool = False) -> tuple[str, list[dict]] | None:
    """(date, papers) when the feed holds a complete day that is not built yet (or force), else None."""
    date, papers = fetch.parse_feed(xml, cfg["arxiv"]["announce_types"])
    if not papers or not date:
        log.info("no new announcements (arXiv skips weekends and holidays)")
        return None
    if (DATA / f"{date}.json").exists() and not force:
        log.info("%s already built; nothing to do (use --force to rebuild)", date)
        return None
    if not fetch.settled(xml):
        log.info("%s: the feed is under %d minutes old and arXiv may still be filling it; a later check builds it",
                 date, fetch.SETTLE.total_seconds() // 60)
        return None
    return date, papers


def build_sections(papers: list[dict], overview: dict | None) -> list[dict]:
    """Group papers under the overview's themes; a paper goes to the first theme that lists it, the rest to the end."""
    ranked = sorted(papers, key=lambda p: p["score"], reverse=True)
    themes = (overview or {}).get("themes", [])
    rest = {
        "name": "More papers" if overview else "Today",
        "name_zh": "其他论文" if overview else "今日",
        "description": "",
        "description_zh": "",
        "paper_ids": [p["id"] for p in ranked],
    }
    placed: set[str] = set()
    sections = []
    for g in themes + [rest]:
        ids = [p["id"] for p in ranked if p["id"] in g["paper_ids"] and p["id"] not in placed]
        placed.update(ids)
        if ids:
            sections.append({**g, "paper_ids": ids})
    return sections


def write_day(day: dict, cfg: dict) -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    (DATA / f"{day['date']}.json").write_text(json.dumps(day, ensure_ascii=False, indent=1))
    index_path = DATA / "index.json"
    index = json.loads(index_path.read_text()) if index_path.exists() else {"days": []}
    overview = day.get("overview") or {}
    entry = {
        "date": day["date"],
        "headline": overview.get("headline", ""),
        "headline_zh": overview.get("headline_zh", ""),
        "selected": day["stats"]["selected"],
        "total": day["stats"]["total"],
    }
    days = [d for d in index["days"] if d["date"] != day["date"]] + [entry]
    index = {
        "title": cfg["site"]["title"],
        "subtitle": cfg["site"]["subtitle"],
        "categories": cfg["arxiv"]["categories"],
        **({"vapid_public_key": cfg["push"]["vapid_public_key"]} if cfg["push"]["enabled"] else {}),
        "updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "days": sorted(days, key=lambda d: d["date"], reverse=True),
    }
    index_path.write_text(json.dumps(index, ensure_ascii=False, indent=1))


def latest_day() -> dict:
    index = json.loads((DATA / "index.json").read_text())
    return json.loads((DATA / f"{index['days'][0]['date']}.json").read_text())


def wait_for_site(date: str, cfg: dict, timeout: int = 600) -> None:
    """Wait until the published site lists the day, so a tap on the notification opens it and not the day before."""
    url = cfg["site"]["url"].rstrip("/") + "/data/index.json"
    deadline = time.monotonic() + timeout
    while True:
        try:
            with urllib.request.urlopen(f"{url}?t={time.time():.0f}", timeout=20) as r:  # the query skips the CDN cache
                if any(d["date"] == date for d in json.load(r)["days"]):
                    return
        except Exception as e:
            log.info("waiting for %s: %s", url, e)
        if time.monotonic() > deadline:
            log.warning("%s still does not list %s after %d s; delivering anyway", url, date, timeout)
            return
        time.sleep(15)


def deliver(day: dict, cfg: dict) -> None:
    """Send the day through every channel config.yaml enables."""
    if cfg["push"]["enabled"]:
        notify.send_push(notify.render_push(day, cfg), cfg["push"]["subject"])
    if cfg["email"]["enabled"]:
        mailer.send_email(*mailer.render_email(day, cfg))
        log.info("email sent")


def resummarize(date: str, cfg: dict) -> None:
    """Rewrite a saved day's summaries, overview and sections; ratings, figures, top picks and order stay."""
    day = latest_day() if date == "latest" else json.loads((DATA / f"{date}.json").read_text())
    papers = day["papers"]
    old = {p["id"]: p.get("summary") for p in papers}
    llm.summarize_papers(papers, cfg)
    for p in papers:  # a failed call keeps the old summary rather than erasing it
        p["summary"] = p["summary"] or old[p["id"]]
    failed = sum(1 for p in papers if p["summary"] is old[p["id"]])
    overview = llm.write_overview(papers, day["stats"]["total"], cfg)
    if overview is None:
        log.warning("overview failed; keeping the old one")
    day["overview"] = overview or day.get("overview")
    day["sections"] = build_sections(papers, day["overview"])
    write_day(day, cfg)
    log.info("rewrote docs/data/%s.json: %d of %d summaries new", day["date"], len(papers) - failed, len(papers))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-deliver", action="store_true", help="build only; send no push or email")
    ap.add_argument("--deliver", action="store_true", help="deliver the latest saved day through every enabled channel, once the published site lists it")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--feed", type=Path)
    ap.add_argument("--check", nargs="?", const="", metavar="SAVE_FEED_TO",
                    help="only say whether a new day is ready to build: prints new=true|false and writes it to $GITHUB_OUTPUT; "
                         "needs only PyYAML. Optionally saves the feed for a later --feed")
    ap.add_argument("--force", action="store_true", help="rebuild even if this date already exists")
    ap.add_argument("--resummarize", nargs="?", const="latest", metavar="DATE",
                    help="rewrite the summaries and overview of a saved day (default: latest); delivers nothing")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    cfg = load_config()

    if args.deliver:
        day = latest_day()
        wait_for_site(day["date"], cfg)
        deliver(day, cfg)
        log.info("delivered %s", day["date"])
        return 0

    if args.resummarize:
        resummarize(args.resummarize, cfg)
        return 0

    xml = args.feed.read_bytes() if args.feed else fetch.fetch_feed(cfg["arxiv"]["categories"])
    if args.check is not None:
        if args.check:
            Path(args.check).write_bytes(xml)
        new = "true" if pending(xml, cfg) else "false"
        set_output("new", new)
        print(f"new={new}")
        return 0
    found = pending(xml, cfg, args.force)
    if not found:
        return 0
    date, papers = found
    log.info("%s: %d papers", date, len(papers))
    total = len(papers)
    if args.limit:
        papers = papers[: args.limit]

    llm.rate_papers(papers, cfg)
    ranked = sorted(papers, key=lambda p: p["score"], reverse=True)
    top = [p for p in ranked if p["score"] >= cfg["ranking"]["min_score"]][: cfg["ranking"]["top_n"]]
    if not top:
        log.error("no paper passed rating; check API errors above")
        return 1

    llm.summarize_papers(top, cfg)
    overview = llm.write_overview(top, total, cfg)
    with ThreadPoolExecutor(6) as pool:
        for p, figure in zip(top, pool.map(fetch.find_figure, [p["id"] for p in top])):
            p["figure"] = figure
    log.info("found figures for %d of %d papers", sum(1 for p in top if p["figure"]), len(top))
    for i, p in enumerate(top):  # top is sorted by score; a fixed few stay meaningful when every score is high
        p["top_pick"] = i < TOP_PICKS

    day = {
        "date": date,
        "generated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "overview": overview,
        "sections": build_sections(top, overview),
        "stats": {"total": total, "rated": len(papers), "selected": len(top)},
        "papers": top,
    }
    write_day(day, cfg)
    log.info("wrote docs/data/%s.json", date)
    set_output("built", "true")

    if not args.no_deliver:
        deliver(day, cfg)
    return 0


if __name__ == "__main__":
    sys.exit(main())
