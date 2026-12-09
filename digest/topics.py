"""Topics: every summarized paper (daily picks, library, columns) sorted into research directions, with related papers
and a bilingual survey per topic.

A paper is one node however many places show it, under the page's tag key: arxiv:<id> when it has an arXiv id, else
<library|column id>:<paper id>. Claude gives each paper one or two topics (the first is its primary) from the current
taxonomy, and may propose a new topic. A proposal becomes a topic once min_size papers point to it; until then its
papers stay in the nearest existing topic. A topic with fewer than min_size primary papers folds into its nearest
neighbour. Topic ids are stable; a folded or merged id keeps a redirect in `aliases`. Related papers are pure Python:
TF-IDF cosine over title, abstract, tags and TL;DR, boosted for a shared topic. A topic's survey is rewritten only
after it gains survey_every papers, or after consolidation changes it.

Working state, the only source of truth: state/topics.json
  {"v": 1, "taxonomy_date": ..., "consolidated": ...,
   "topics": {id: {name, name_zh, description, description_zh, created, survey: {problems, problems_zh, methods,
                   methods_zh, progress, progress_zh} | null, survey_count, survey_updated, stale}},
   "candidates": {id: {name, name_zh, description, description_zh, papers: [key]}},
   "aliases": {old id: id},
   "papers": {key: {"topics": [primary, secondary?], "seen": "YYYY-MM-DD"}}}
Public files, rebuilt from it on every run:
  docs/data/topics/index.json   the topic list with counts, aliases
  docs/data/topics/<id>.json    one topic: its survey and its papers as full card records
  docs/data/topics/papers.json  every paper: {key: {t: title, h: deep-link query, tp: [topic ids], r: [related keys]}}
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock

from digest import llm

log = logging.getLogger(__name__)

ROOT = Path(__file__).parent.parent
DATA = ROOT / "docs" / "data"
OUT = DATA / "topics"
STATE = ROOT / "state" / "topics.json"

DEFAULTS = {
    "assign_model": "sonnet", "assign_effort": "low", "batch_size": 40,
    "taxonomy_model": "opus", "taxonomy_effort": "medium",
    "survey_model": "opus", "survey_effort": "medium", "survey_every": 8, "survey_cap": 60,
    "consolidate_model": "opus", "consolidate_effort": "medium",
    "min_size": 5, "max_size": 80,
    "related": {"k": 5, "threshold": 0.12, "topic_boost": 1.25},
}


def settings(cfg: dict) -> dict:
    own = cfg.get("topics") or {}
    return {**DEFAULTS, **own, "related": {**DEFAULTS["related"], **(own.get("related") or {})}}


def today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def _write(path: Path, data: dict, compact: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, **({"separators": (",", ":")} if compact else {"indent": 1})))
    os.replace(tmp, path)


def _read(path: Path, default):
    return json.loads(path.read_text()) if path.exists() else default


# ---------------------------------------------------------------- the papers


def paper_key(source: str, p: dict) -> str:
    """The page's tag key (paperKey in docs/index.html): arxiv:<id>, else <library|column id>:<id>."""
    arxiv = p["id"] if source == "daily" else p.get("arxiv_id")
    return f"arxiv:{arxiv}" if arxiv else f"{'library' if source == 'library' else p['column']}:{p['id']}"


RANK = {"library": 0, "columns": 1, "daily": 2}  # whose record (and summary) a paper shown in several places uses


def collect() -> dict[str, dict]:
    """Every summarized paper, one card record per key. A record carries `id` = its key, `src` and `home` (the
    deep-link query of the place the page opens it in: the library, else its column, else its latest day)."""
    found: list[tuple[str, dict]] = []
    for f in sorted(DATA.glob("????-??-??.json")):
        day = json.loads(f.read_text())
        for p in day["papers"]:
            if p.get("summary"):
                found.append(("daily", {
                    "id": paper_key("daily", p), "src": "daily", "home": f"date={day['date']}&open={p['id']}",
                    "date": day["date"], "title": p["title"], "authors": p["authors"], "abstract": p["abstract"],
                    "summary": p["summary"], "figure": p.get("figure"), "url": p.get("url"), "pdf": p.get("pdf"),
                    "arxiv_id": p["id"], "venue": "arXiv", "category": (p.get("categories") or [""])[0],
                    "score": p.get("score"), "top_pick": p.get("top_pick", False)}))
    for p in _read(DATA / "library.json", {"papers": []})["papers"]:
        if p.get("summary"):
            found.append(("library", {
                "id": paper_key("library", p), "src": "library", "home": f"view=library&open={p['id']}",
                "date": p["added"], "title": p["title"], "authors": p["authors"], "abstract": p.get("abstract", ""),
                "summary": p["summary"], "figure": p.get("figure"), "url": p.get("url"), "pdf": p.get("pdf"),
                "code": p.get("code"), "project": p.get("project"), "arxiv_id": p.get("arxiv_id"),
                "venue": p.get("venue") or ("arXiv" if p.get("arxiv_id") else ""), "year": p.get("year"), "note": p.get("note")}))
    for f in sorted((DATA / "columns").glob("*.json")):
        if f.name == "index.json":
            continue
        col = json.loads(f.read_text())
        for p in col["papers"]:
            if p.get("summary"):
                found.append(("columns", {
                    "id": paper_key("columns", {**p, "column": col["id"]}), "src": "columns",
                    "home": f"view=columns&col={col['id']}&open={p['id']}",
                    "date": p.get("published") or f"{p.get('year') or col.get('year') or ''}",
                    "title": p["title"], "authors": p["authors"], "abstract": p.get("abstract", ""), "summary": p["summary"],
                    "figure": p.get("figure"), "url": p.get("url"), "pdf": p.get("pdf"), "code": p.get("code"),
                    "project": p.get("project"), "arxiv_id": p.get("arxiv_id"), "venue": col["title"],
                    "short": col.get("short") or col.get("venue"), "col": col["id"], "tier": p["tier"],
                    "tier_name": (col.get("tier_names") or {}).get(p["tier"]), "award": p.get("award"),
                    "evidence": p.get("evidence"), "score": p.get("score"), "year": p.get("year")}))
    groups: dict[str, list[dict]] = defaultdict(list)
    for _, rec in found:
        groups[rec["id"]].append(rec)
    papers = {}
    for key, recs in groups.items():
        recs.sort(key=lambda r: r["date"], reverse=True)
        recs.sort(key=lambda r: RANK[r["src"]])  # stable: the library, else a column, else the latest day
        best = recs[0]
        for other in recs[1:]:  # what only another place knows
            for k in ("award", "evidence", "figure", "code", "project"):
                if not best.get(k) and other.get(k):
                    best[k] = other[k]
        best["score"] = max((r.get("score") or 0 for r in recs), default=0) or None
        papers[key] = best
    return papers


def text_of(p: dict) -> str:
    s = p["summary"]
    return " ".join([p["title"], p["title"], " ".join(s.get("tags") or []) * 2, s.get("tldr", ""), p.get("abstract") or ""])


def line_of(p: dict, n: str, long: bool = False) -> str:
    s = p["summary"]
    where = " · ".join(x for x in [p.get("venue"), p.get("award")] if x)
    out = f"[{n}] {p['title']} ({where})\nTags: {', '.join(s.get('tags') or [])}\nTL;DR: {s.get('tldr', '')}"
    if long:
        out += f"\nMethod: {s.get('method', '')}\nResults: {s.get('results', '')}"
    return out


# ---------------------------------------------------------------- TF-IDF


STOP = set("""a an the and or of to in on for with without by from at as is are was were be been being this that these
those it its we our us they their them which who whom what when where while than then there here such can could may
might will would should must do does did done into onto over under between across about after before during via per
also not no nor only more most less least very much many few each every all any both either neither other others same
new novel propose proposes proposed present presents introduce introduces approach method methods paper work results
show shows shown demonstrate demonstrates based using use used uses achieve achieves achieving significantly however
existing prior while""".split())


def tokens(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-z][a-z0-9\-]+|\d+d", text.lower()) if w not in STOP and len(w) > 2]


def vectors(papers: dict[str, dict]) -> dict[str, dict[str, float]]:
    """Unit TF-IDF vectors (log tf, smooth idf) over text_of each paper."""
    toks = {k: Counter(tokens(text_of(p))) for k, p in papers.items()}
    df = Counter(w for c in toks.values() for w in c)
    n = len(toks)
    out = {}
    for k, c in toks.items():
        v = {w: (1 + math.log(tf)) * math.log((1 + n) / (1 + df[w])) for w, tf in c.items() if df[w] > 1}
        norm = math.sqrt(sum(x * x for x in v.values())) or 1.0
        out[k] = {w: x / norm for w, x in v.items()}
    return out


def cos(a: dict[str, float], b: dict[str, float]) -> float:
    if len(a) > len(b):
        a, b = b, a
    return sum(x * b.get(w, 0.0) for w, x in a.items())


def centroid(vecs: list[dict[str, float]]) -> dict[str, float]:
    c: dict[str, float] = defaultdict(float)
    for v in vecs:
        for w, x in v.items():
            c[w] += x
    norm = math.sqrt(sum(x * x for x in c.values())) or 1.0
    return {w: x / norm for w, x in c.items()}


def related(papers: dict[str, dict], vecs: dict, assigned: dict[str, list[str]], k: int, threshold: float,
            boost: float) -> dict[str, list[str]]:
    """Each paper's top k most similar papers scoring at least `threshold`; a shared primary topic multiplies the
    score by `boost`, any other shared topic by the square root of it."""
    keys = sorted(papers)
    out = {}
    for a in keys:
        ta = assigned.get(a) or []
        scored = []
        for b in keys:
            if a == b:
                continue
            s = cos(vecs[a], vecs[b])
            tb = assigned.get(b) or []
            if ta and tb and ta[0] == tb[0]:
                s *= boost
            elif set(ta) & set(tb):
                s *= math.sqrt(boost)
            if s >= threshold:
                scored.append((s, b))
        scored.sort(reverse=True)
        out[a] = [b for _, b in scored[:k]]
    return out


# ---------------------------------------------------------------- Claude calls

TOPIC_PROPS = {
    "id": {"type": "string"},
    "name": {"type": "string"},
    "name_zh": {"type": "string"},
    "description": {"type": "string"},
    "description_zh": {"type": "string"},
}
TOPIC_ITEM = {"type": "object", "properties": TOPIC_PROPS, "required": list(TOPIC_PROPS), "additionalProperties": False}

GRANULARITY = """A topic is a research direction a researcher would follow, at the level of "dexterous manipulation",
"robot self-improvement" or "agentic robotics": narrower than a field ("robotics", "computer vision"), broader than
one technique or benchmark ("tactile in-hand cube rotation"). Each topic must be able to hold at least {min_size}
papers. Never make a catch-all topic such as "other" or "miscellaneous".
- id: lowercase kebab-case English, 2-4 words, stable and descriptive (e.g. "dexterous-manipulation").
- name: 1-4 words in English, title case. name_zh: the usual Chinese name researchers use; keep standard English
  terms such as VLA or RL.
- description: one sentence, at most 25 words, saying what belongs in the topic. description_zh: """ + llm.ZH_RULE

TAXONOMY_SCHEMA = {
    "type": "object",
    "properties": {"topics": {"type": "array", "items": TOPIC_ITEM}},
    "required": ["topics"],
    "additionalProperties": False,
}

TAXONOMY_SYSTEM = """You organize a researcher's paper collection into research directions. Their interests:

{interests}

You get every paper in the collection, one per line, with its tags. Propose the set of topics that covers them:
usually {lo}-{hi} topics for a collection of this size, so that almost every paper has an obvious primary topic and no
topic holds more than about {max_size} papers.

""" + GRANULARITY


def propose_taxonomy(papers: dict[str, dict], s: dict, cfg: dict) -> list[dict]:
    n = len(papers)
    lines = [f"- {p['title']} [{', '.join(p['summary'].get('tags') or [])}]" for p in papers.values()]
    out = llm._call_json(
        model=s["taxonomy_model"], effort=s["taxonomy_effort"], timeout=900,
        system=TAXONOMY_SYSTEM.format(interests=cfg["interests"].strip(), lo=max(8, n // 40), hi=max(12, n // 18),
                                      max_size=s["max_size"], min_size=s["min_size"]),
        user=f"{n} papers:\n" + "\n".join(lines), schema=TAXONOMY_SCHEMA)
    if not out:
        raise llm.ClaudeError("no taxonomy came back")
    return [t for t in out["topics"] if _slug(t["id"])]


def _slug(s: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")
    return s[:48]


ASSIGN_SCHEMA = {
    "type": "object",
    "properties": {
        "assignments": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "n": {"type": "string"},
                    "topics": {"type": "array", "items": {"type": "string"}},
                    "proposed": {"type": "string"},
                },
                "required": ["n", "topics", "proposed"],
                "additionalProperties": False,
            },
        },
        "new_topics": {"type": "array", "items": TOPIC_ITEM},
    },
    "required": ["assignments", "new_topics"],
    "additionalProperties": False,
}

ASSIGN_SYSTEM = """You file research papers under the research directions ("topics") of one researcher's collection.

Topics (id: name — what belongs in it):
{taxonomy}

For every paper, return its number `n` and `topics`: one or two topic ids from the list, the best fit first (its
primary topic). Add a second topic only when the paper is squarely about both. Use only ids from the list.

Only when no listed topic fits a paper well, also set `proposed` to the id of a new topic, and still give the closest
listed topics in `topics`. Reuse a proposed id listed below when it fits; otherwise define the new topic once in
`new_topics`. Otherwise `proposed` is "". Proposing is rare: most papers fit a listed topic.
{candidates}
""" + GRANULARITY


def _taxonomy_lines(topics: dict[str, dict]) -> str:
    return "\n".join(f"- {tid}: {t['name']} — {t['description']}" for tid, t in sorted(topics.items()))


def assign_batch(batch: list[dict], topics: dict, candidates: dict, s: dict) -> tuple[dict[str, dict], list[dict]]:
    """{key: {"topics": [...], "proposed": id or ""}} for the papers Claude answered for, and the new topics it defined."""
    cands = ("Proposed topics waiting for more papers (id: name — description):\n" + _taxonomy_lines(candidates)
             if candidates else "There are no proposed topics yet.")
    out = llm._call_json(
        model=s["assign_model"], effort=s["assign_effort"],
        system=ASSIGN_SYSTEM.format(taxonomy=_taxonomy_lines(topics), candidates=cands, min_size=s["min_size"]),
        user="Papers:\n\n" + "\n\n".join(line_of(p, f"p{i}") for i, p in enumerate(batch)), schema=ASSIGN_SCHEMA)
    if not out:
        return {}, []
    res = {}
    for a in out["assignments"]:
        n = a["n"].strip().lstrip("p[").rstrip("]")  # "p3", "3" and "[p3]" all mean paper 3
        key = batch[int(n)]["id"] if n.isdigit() and int(n) < len(batch) else None
        if key:
            res[key] = {"topics": [_slug(t) for t in a["topics"]], "proposed": _slug(a["proposed"])}
    return res, out["new_topics"]


SURVEY_FIELDS = ["problems", "methods", "progress"]
SURVEY_SCHEMA = {
    "type": "object",
    "properties": {f: {"type": "string"} for k in SURVEY_FIELDS for f in (k, k + "_zh")},
    "required": [f for k in SURVEY_FIELDS for f in (k, k + "_zh")],
    "additionalProperties": False,
}

SURVEY_SYSTEM = """You write a short survey of one research direction for a researcher, from the papers in their
collection. Their interests:

{interests}

You get the topic and its papers, each with a key in square brackets, its venue, TL;DR, method and results. Write
three parts in English:
- problems: the problems this direction addresses and why they are hard. 1-2 paragraphs, 80-160 words.
- methods: the common families of methods, what distinguishes them, and which papers use each. 1-2 paragraphs,
  120-220 words.
- progress: where the field stands: representative results, trends across the papers, and open problems.
  1-2 paragraphs, 120-220 words.
Then problems_zh, methods_zh, progress_zh: """ + llm.ZH_RULE + """

Cite papers from the list by writing a short name followed by the key in parentheses, as a Markdown link:
[StateWAM](arxiv:2612.11841). Copy the key exactly. Cite only papers from the list, and cite each claim's source.
Cite 8-20 different papers across the three parts; the Chinese parts cite the same papers the same way.
Every number you give must appear in the cited paper's results as given; never invent numbers, datasets or claims.
Separate paragraphs with a blank line. No headings, lists or bold. Be specific and plain; no hype words."""


def survey_papers(members: list[dict], cap: int) -> list[dict]:
    """The papers a survey prompt shows: every award paper, then the highest scored, then the most recent."""
    def rank(p):
        award = 2 if p.get("tier") == "best" else 1 if p.get("award") else 0
        return (award, p.get("score") or 0, p.get("date") or "")
    by_rank = sorted(members, key=rank, reverse=True)
    picked = by_rank[: cap * 2 // 3]
    recent = sorted((p for p in members if p not in picked), key=lambda p: p.get("date") or "", reverse=True)
    return picked + recent[: cap - len(picked)]


CITE = re.compile(r"\[([^\[\]]+)\]\(([^()\s]+)\)")


BARE = re.compile(r"([^\s(（\[\]]+) ?[(（]([a-z0-9-]+:[^()（）\s]+)[)）]")


def _named(name: str, title: str) -> bool:
    """The name's words appear in the title as whole words, in order."""
    n, t = _words(name), _words(title)
    return bool(n) and any(t[i: i + len(n)] == n for i in range(len(t) - len(n) + 1))


def _words(s: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", s.lower())


def clean_citations(text: str, allowed: dict[str, str]) -> tuple[str, int]:
    """Checks every citation against `allowed` ({key: title}). A bare one, "EgoScale (arxiv:2602.16710)", becomes
    [EgoScale](arxiv:2602.16710). One whose name is in another paper's title and not in its own moves to that paper
    (a mistyped key). One whose key is not allowed loses its link. Returns the text and how many were changed."""
    fixed = 0

    def fix(name: str, key: str, bare: str) -> str:
        nonlocal fixed
        owners = [k for k, title in allowed.items() if _named(name, title)] if re.search(r"[A-Z0-9]", name) else []
        if key in allowed and (_named(name, allowed[key]) or len(owners) != 1):
            return f"[{name}]({key})"
        fixed += 1
        return f"[{name}]({owners[0]})" if len(owners) == 1 else bare
    text = BARE.sub(lambda m: fix(m.group(1), m.group(2), m.group(1)), text)
    return CITE.sub(lambda m: fix(m.group(1), m.group(2), m.group(1)), text), fixed


def write_survey(topic: dict, members: list[dict], s: dict, cfg: dict) -> dict | None:
    shown = survey_papers(members, s["survey_cap"])
    out = llm._call_json(
        model=s["survey_model"], effort=s["survey_effort"], timeout=900,
        system=SURVEY_SYSTEM.format(interests=cfg["interests"].strip()),
        user=(f"Topic: {topic['name']}\n{topic['description']}\n\n{len(members)} papers in the collection; "
              f"these {len(shown)} are the ones to draw on:\n\n" + "\n\n".join(line_of(p, p["id"], long=True) for p in shown)),
        schema=SURVEY_SCHEMA)
    if not out:
        return None
    allowed = {p["id"]: p["title"] for p in shown}
    unlinked = 0
    for f in list(out):
        out[f], bad = clean_citations(out[f].strip(), allowed)
        unlinked += bad
    if unlinked:
        log.warning("survey %s: fixed %d citations (unknown key or another paper's name)", topic["name"], unlinked)
    return out


CONSOLIDATE_SCHEMA = {
    "type": "object",
    "properties": {
        "merges": {"type": "array", "items": {
            "type": "object",
            "properties": {"from": {"type": "array", "items": {"type": "string"}}, "into": {"type": "string"},
                           "reason": {"type": "string"}},
            "required": ["from", "into", "reason"], "additionalProperties": False}},
        "splits": {"type": "array", "items": {
            "type": "object",
            "properties": {"topic": {"type": "string"}, "into": {"type": "array", "items": TOPIC_ITEM},
                           "reason": {"type": "string"}},
            "required": ["topic", "into", "reason"], "additionalProperties": False}},
    },
    "required": ["merges", "splits"],
    "additionalProperties": False,
}

CONSOLIDATE_SYSTEM = """You maintain the research directions ("topics") of a researcher's paper collection. You get
every topic with its id, description, paper counts (primary, and as a second topic) and sample titles, and the
proposed topics still waiting for papers. Decide, by these rules only:
- Merge: a topic with fewer than {min_size} primary papers merges into its closest topic. Two topics also merge when
  most of their papers could sit in either, so a reader would not know which to open. `into` is an existing id;
  `from` lists the ids that disappear. A proposed topic may also be merged into an existing one.
- Split: a topic with more than {max_size} papers whose papers fall into two or more coherent directions, each
  likely to hold at least {min_size} papers, splits into those directions. Give each new topic in full; one of them
  may reuse the old id.
- Otherwise change nothing. Most weeks nothing changes; empty lists are the usual answer. Never merge two topics a
  researcher would follow separately just to reduce the count.
Give a one-sentence reason for each change.

""" + GRANULARITY


def ask_consolidation(st: dict, members: dict[str, list[dict]], s: dict) -> dict:
    lines = []
    for tid, t in sorted(st["topics"].items()):
        ps = members.get(tid, [])
        prim = sum(1 for p in ps if st["papers"][p["id"]]["topics"][0] == tid)
        sample = "; ".join(p["title"] for p in sorted(ps, key=lambda p: p.get("date") or "", reverse=True)[:10])
        lines.append(f"- {tid}: {t['name']} — {t['description']} (primary {prim}, second {len(ps) - prim})\n  e.g. {sample}")
    cands = [f"- {cid}: {c['name']} — {c['description']} ({len(c['papers'])} papers)" for cid, c in st["candidates"].items()]
    out = llm._call_json(
        model=s["consolidate_model"], effort=s["consolidate_effort"], timeout=900,
        system=CONSOLIDATE_SYSTEM.format(min_size=s["min_size"], max_size=s["max_size"]),
        user="Topics:\n" + "\n".join(lines) + "\n\nProposed topics:\n" + ("\n".join(cands) or "(none)"),
        schema=CONSOLIDATE_SCHEMA)
    return out or {"merges": [], "splits": []}


# ---------------------------------------------------------------- the taxonomy in the state


def load_state() -> dict:
    st = _read(STATE, {})
    return {"v": 1, "topics": {}, "candidates": {}, "aliases": {}, "papers": {}, **st}


def save_state(st: dict) -> None:
    _write(STATE, st)


def new_topic(t: dict) -> dict:
    return {**{k: t[k].strip() for k in ("name", "name_zh", "description", "description_zh")}, "created": today(),
            "survey": None, "survey_count": 0, "survey_updated": None, "stale": True}


def redirect(st: dict, old: str, new: str) -> None:
    """Every paper and alias that pointed at `old` now points at `new`; `old` stays as an alias."""
    for e in st["papers"].values():
        e["topics"] = list(dict.fromkeys(new if t == old else t for t in e["topics"]))[:2]
    for a, b in st["aliases"].items():
        if b == old:
            st["aliases"][a] = new
    st["aliases"][old] = new
    st["aliases"].pop(new, None)
    st["topics"].pop(old, None)
    if new in st["topics"]:
        st["topics"][new]["stale"] = True


def members_of(st: dict, papers: dict[str, dict]) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = defaultdict(list)
    for key, e in st["papers"].items():
        if key in papers:
            for t in e["topics"]:
                out[t].append(papers[key])
    return out


def nearest(tid: str, st: dict, papers: dict, vecs: dict, among: set[str]) -> str | None:
    cents = {}
    mem = members_of(st, papers)
    for t in among | {tid}:
        vs = [vecs[p["id"]] for p in mem.get(t, [])]
        if vs:
            cents[t] = centroid(vs)
    if tid not in cents:
        return max(among, key=lambda t: len(mem.get(t, [])), default=None)
    return max((t for t in among if t in cents and t != tid), key=lambda t: cos(cents[tid], cents[t]), default=None)


def fold_small(st: dict, papers: dict, vecs: dict, min_size: int) -> list[tuple[str, str]]:
    """Folds each topic with fewer than min_size primary papers into its nearest neighbour, smallest first."""
    folded = []
    while True:
        prim = Counter(e["topics"][0] for k, e in st["papers"].items() if k in papers and e["topics"])
        small = sorted((prim[t], t) for t in st["topics"] if prim[t] < min_size)
        if not small or len(st["topics"]) < 2:
            return folded
        _, tid = small[0]
        into = nearest(tid, st, papers, vecs, set(st["topics"]) - {tid})
        if not into:
            return folded
        log.info("fold %s (%d primary) into %s", tid, prim[tid], into)
        redirect(st, tid, into)
        folded.append((tid, into))


def promote(st: dict, papers: dict, min_size: int) -> list[str]:
    """A proposed topic that min_size papers point to becomes a topic and their primary one."""
    done = []
    for cid, c in list(st["candidates"].items()):
        c["papers"] = [k for k in dict.fromkeys(c["papers"]) if k in papers and k in st["papers"]]
        if cid in st["topics"] or cid in st["aliases"]:
            del st["candidates"][cid]
            continue
        if len(c["papers"]) < min_size:
            continue
        st["topics"][cid] = new_topic(c)
        for k in c["papers"]:
            e = st["papers"][k]
            e["topics"] = [cid] + [t for t in e["topics"] if t != cid][:1]
        del st["candidates"][cid]
        log.info("new topic %s with %d papers", cid, len(c["papers"]))
        done.append(cid)
    return done


def assign(todo: list[dict], st: dict, papers: dict, vecs: dict, s: dict, cfg: dict, topics: dict | None = None,
           replace: str | None = None) -> int:
    """Gives every paper in `todo` its topics, in parallel batches, saving after each. A split passes the new
    `topics` to choose from and the id they `replace`: each paper's best new topic takes that id's place, and
    proposals are ignored. Returns how many papers got topics."""
    offered = topics or st["topics"]
    lock = Lock()
    batches = [todo[i: i + s["batch_size"]] for i in range(0, len(todo), s["batch_size"])]
    done = 0
    with ThreadPoolExecutor(cfg.get("concurrency", 3)) as pool:
        futs = [pool.submit(assign_batch, b, offered, {} if topics else dict(st["candidates"]), s) for b in batches]
        for fut in as_completed(futs):
            res, defined = fut.result()
            with lock:
                if not topics:
                    for t in defined:
                        tid = _slug(t["id"])
                        if tid and tid not in st["topics"] and tid not in st["candidates"]:
                            st["candidates"][tid] = {**{k: t[k] for k in ("name", "name_zh", "description", "description_zh")}, "papers": []}
                for key, a in res.items():
                    ids = [t for t in dict.fromkeys(a["topics"]) if t in offered][:2]
                    if not ids:
                        ids = [nearest_for_paper(key, offered, st, papers, vecs)]
                    old = st["papers"].get(key, {})
                    if replace:
                        ids = list(dict.fromkeys(ids[0] if t == replace else t for t in old["topics"]))
                    st["papers"][key] = {"topics": ids, "seen": old.get("seen") or today()}
                    if not topics and a["proposed"] and a["proposed"] in st["candidates"] and a["proposed"] not in ids:
                        st["candidates"][a["proposed"]]["papers"].append(key)
                    done += 1
                save_state(st)
                log.info("topics: %d of %d papers assigned", done, len(todo))
    return done


def nearest_for_paper(key: str, offered: dict, st: dict, papers: dict, vecs: dict) -> str:
    """The offered topic whose papers' centroid is closest to this paper (Claude named no valid topic)."""
    mem = members_of(st, papers)
    best, score = next(iter(offered)), -1.0
    for t in offered:
        vs = [vecs[p["id"]] for p in mem.get(t, []) if p["id"] != key]
        sc = cos(vecs[key], centroid(vs)) if vs else 0.0
        if sc > score:
            best, score = t, sc
    return best


def consolidate(st: dict, papers: dict, vecs: dict, s: dict, cfg: dict) -> list[str]:
    """The weekly pass: Claude's merges and splits, each checked against the rules, then applied."""
    changes = []
    plan = ask_consolidation(st, members_of(st, papers), s)
    for m in plan["merges"]:
        into = _slug(m["into"])
        if into not in st["topics"]:
            continue
        for old in {_slug(x) for x in m["from"]} - {into}:
            if old in st["topics"]:
                redirect(st, old, into)
                changes.append(f"merge {old} -> {into}: {m['reason']}")
            elif old in st["candidates"]:
                for k in st["candidates"].pop(old)["papers"]:
                    e = st["papers"].get(k)
                    if e and into not in e["topics"]:
                        e["topics"] = (e["topics"] + [into])[:2]
                changes.append(f"merge proposed {old} -> {into}: {m['reason']}")
    for sp in plan["splits"]:
        tid = _slug(sp["topic"])
        mem = members_of(st, papers).get(tid, [])
        kids = {_slug(t["id"]): t for t in sp["into"] if _slug(t["id"])}
        if tid not in st["topics"] or len(mem) <= s["max_size"] or len(kids) < 2:
            continue
        clash = [k for k in kids if k != tid and (k in st["topics"] or k in st["aliases"])]
        if clash:
            log.warning("split of %s skipped: %s already exist", tid, clash)
            continue
        old = st["topics"].pop(tid)
        for k, t in kids.items():
            st["topics"][k] = {**old, **new_topic(t)} if k == tid else new_topic(t)
        keys = sorted({p["id"] for p in mem})
        assign([papers[k] for k in keys], st, papers, vecs, s, cfg, topics={k: st["topics"][k] for k in kids},
               replace=tid)
        for k in keys:  # a paper Claude did not answer for goes to the nearest new topic
            e = st["papers"][k]
            if tid in e["topics"] and tid not in kids:
                e["topics"] = list(dict.fromkeys(nearest_for_paper(k, kids, st, papers, vecs) if t == tid else t
                                                 for t in e["topics"]))
        if tid not in kids:
            biggest = max(kids, key=lambda k: sum(1 for e in st["papers"].values() if e["topics"][:1] == [k]))
            st["aliases"][tid] = biggest
        changes.append(f"split {tid} -> {', '.join(kids)}: {sp['reason']}")
    return changes


# ---------------------------------------------------------------- the public files


def write_public(st: dict, papers: dict, rel: dict[str, list[str]]) -> dict:
    assigned = {k: e["topics"] for k, e in st["papers"].items() if k in papers and e["topics"]}
    mem = members_of(st, papers)
    index = []
    OUT.mkdir(parents=True, exist_ok=True)
    for tid, t in st["topics"].items():
        ps = sorted(mem.get(tid, []), key=lambda p: (p.get("date") or "", p["title"]), reverse=True)
        records = [{**p, "topics": assigned[p["id"]]} for p in ps]
        meta = {"id": tid, **{k: t[k] for k in ("name", "name_zh", "description", "description_zh")},
                "count": len(ps), "primary": sum(1 for p in ps if assigned[p["id"]][0] == tid),
                "updated": max((st["papers"][p["id"]]["seen"] for p in ps), default=t["created"]),
                "survey_updated": t.get("survey_updated")}
        index.append(meta)
        _write(OUT / f"{tid}.json", {**meta, "survey": t.get("survey"), "papers": records})
    for f in OUT.glob("*.json"):
        if f.stem not in st["topics"] and f.name not in ("index.json", "papers.json"):
            f.unlink()
    index.sort(key=lambda m: (-m["count"], m["id"]))
    aliases = {a: b for a, b in st["aliases"].items() if b in st["topics"]}
    _write(OUT / "index.json", {"updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                "papers": len(assigned), "topics": index, "aliases": aliases})
    _write(OUT / "papers.json", {k: {"t": p["title"], "h": p["home"], **({"w": p["venue"]} if p["src"] == "columns" else {}),
                                     "tp": assigned.get(k, []), "r": rel.get(k, [])} for k, p in sorted(papers.items())},
           compact=True)  # every page loads it
    return {"topics": len(index), "papers": len(assigned)}


# ---------------------------------------------------------------- the run


def run(cfg: dict, do_consolidate: bool = False) -> dict:
    """Collect, assign new papers, promote and fold, (consolidate), related, stale surveys, write. Resumable: the
    state is saved after every batch and survey, and a rerun does only what is left."""
    s = settings(cfg)
    papers = collect()
    vecs = vectors(papers)
    st = load_state()
    log.info("topics: %d summarized papers, %d topics, %d assigned", len(papers), len(st["topics"]),
             sum(1 for k in st["papers"] if k in papers))
    if not st["topics"]:
        for t in propose_taxonomy(papers, s, cfg):
            st["topics"][_slug(t["id"])] = new_topic(t)
        st["taxonomy_date"] = today()
        save_state(st)
        log.info("taxonomy: %s", ", ".join(st["topics"]))
    todo = [p for k, p in sorted(papers.items()) if not (st["papers"].get(k) or {}).get("topics")]
    report = {"assigned": assign(todo, st, papers, vecs, s, cfg) if todo else 0}
    left = sum(1 for k in papers if not (st["papers"].get(k) or {}).get("topics"))
    if left:  # counts are partial: promoting, folding or surveying now would act on a fraction of the papers
        raise llm.ClaudeError(f"{left} papers got no topic (Claude did not answer for them); rerun to retry them")
    report["promoted"] = promote(st, papers, s["min_size"])
    if do_consolidate:
        report["changes"] = consolidate(st, papers, vecs, s, cfg)
        st["consolidated"] = today()
        report["promoted"] += promote(st, papers, s["min_size"])
    report["folded"] = fold_small(st, papers, vecs, s["min_size"])
    save_state(st)

    assigned = {k: e["topics"] for k, e in st["papers"].items() if k in papers and e["topics"]}
    r = s["related"]
    rel = related(papers, vecs, assigned, r["k"], r["threshold"], r["topic_boost"])

    mem = members_of(st, papers)
    stale = [tid for tid, t in st["topics"].items()
             if t.get("stale") or not t.get("survey") or len(mem.get(tid, [])) - t.get("survey_count", 0) >= s["survey_every"]]
    log.info("topics: %d surveys to write: %s", len(stale), ", ".join(stale))
    lock = Lock()
    written = []

    def one(tid):
        out = write_survey(st["topics"][tid], mem.get(tid, []), s, cfg)
        with lock:
            if out and tid in st["topics"]:
                st["topics"][tid].update(survey=out, survey_count=len(mem.get(tid, [])), survey_updated=today(), stale=False)
                save_state(st)
                written.append(tid)
    try:
        with ThreadPoolExecutor(cfg.get("concurrency", 3)) as pool:
            for fut in as_completed([pool.submit(one, tid) for tid in stale]):
                fut.result()
    finally:
        report["surveys"] = written
        report.update(write_public(st, papers, rel))
    return report
