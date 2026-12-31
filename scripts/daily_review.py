"""Reconcile published work and validate the editorial queue. Standard library only."""
import argparse
import json
import re
import unicodedata
from pathlib import Path
from datetime import date

ROOT = Path(__file__).resolve().parents[1]
WEIGHTS = {"evidence": 10, "contribution": 6, "relevance": 4}


def canonical(value):
    key = value.strip().casefold()
    match = re.fullmatch(r"(?:arxiv:|https?://arxiv\.org/(?:abs|pdf|html)/)(\d{4}\.\d{4,5})(?:v\d+)?(?:\.pdf)?(?:[?#].*)?", key)
    if match:
        return "arxiv:" + match[1]
    return re.sub(r"^https?://github\.com/([^/]+/[^/]+?)(?:\.git)?/?$", r"github:\1", key)


def title_key(title):
    key = re.sub(r"[\W_]", "", unicodedata.normalize("NFKC", title).casefold())
    return key if len(key) >= 16 else ""


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def reconcile(roots, start, end):
    """Report union of shortlisted work across checkouts and earlier publications."""
    pool, previous, titles = {}, {}, {}
    for name, root in roots.items():
        if not (root / "editions").is_dir():
            raise ValueError(f"Missing editions in {root}")
        for path in sorted((root / "editions").glob("*.json")):
            if path.stem > end:
                continue
            log = load(root / "discovery" / path.name)
            decisions = {c["id"]: c for c in log["candidates"] if c["decision"] == "selected"}
            for card in load(path)["items"]:
                key = canonical(decisions[card["id"]]["work_id"])
                title = card["title"]["en"]
                token = title_key(title)
                if token:
                    titles.setdefault(token, set()).add(key)
                if path.stem < start:
                    previous.setdefault(key, set()).add(path.stem)
                    continue
                row = pool.setdefault(key, {"titles": [], "sources": []})
                if title not in row["titles"]:
                    row["titles"].append(title)
                row["sources"].append(dict(origin=name, date=path.stem, id=card["id"],
                                           version=card.get("version"), url=decisions[card["id"]]["primary_url"]))
    for key, row in pool.items():
        row["previous"] = sorted(previous.get(key, set()))
        matches = set()
        for title in row["titles"]:
            matches.update(titles.get(title_key(title), set()))
        row["possible_duplicates"] = sorted(matches - {key})
    return pool


def validate_history_rows(editions):
    seen, ids = {}, set()
    for issue in sorted(editions, key=lambda e: e["date"]):
        today = set()
        for card in issue["items"]:
            key = canonical(card["work_id"])
            version = card.get("version", "").strip().casefold()
            if key in today or card["id"] in ids:
                raise ValueError(f"Duplicate card or work {key}")
            if key in seen:
                update = card.get("update", {})
                if not version or version in seen[key] or not update:
                    raise ValueError(f"Repeat needs a distinct version and a dated update for {key}")
                when = date.fromisoformat(update["date"])
                if not date.fromisoformat(card["published"]) <= when <= date.fromisoformat(issue["date"]):
                    raise ValueError(f"Invalid update date for {key}")
                if not all(update["summary"][lang].strip() for lang in ("en", "zh")):
                    raise ValueError(f"Missing update summary for {key}")
            ids.add(card["id"])
            today.add(key)
            seen.setdefault(key, set()).add(version)


def validate_review(record, edition, latest=False):
    day = record["date"]
    if not edition or day < "2026-12-12":
        return
    review = record.get("review")
    if not review:
        raise ValueError("Missing daily review")
    channels = {row["id"]: row for row in record["coverage"]}
    if day >= "2026-12-17":
        labs = review["labs"]
        urls = {r["url"] for r in labs.values()}
        if not labs or set(channels["lab-watch"]["urls"]) != urls:
            raise ValueError("Missing lab coverage")
        if latest:
            expected = {k: v[1] for k, v in load(ROOT / "labs.json").items()}
            if expected != {k: v["url"] for k, v in labs.items()}:
                raise ValueError("Lab registry differs from daily review")
        if any(r["status"] not in {"partial", "retrieved", "unavailable"} for r in labs.values()):
            raise ValueError("Invalid lab status")
        if day > "2026-12-17":
            for source in load(ROOT / "scan_sources.json"):
                if source not in channels or channels[source]["status"] in {"unknown", "not_checked"}:
                    raise ValueError(f"Missing scan for {source}")
                for window in ("daily", "rolling"):
                    scan = review["scans"][source][window]
                    if not scan["urls"] or not set(scan["urls"]) <= set(channels[source]["urls"]):
                        raise ValueError(f"Missing scan URLs for {source}/{window}")
                    if len(set(scan["ids"])) != len(scan["ids"]):
                        raise ValueError(f"Duplicate scan IDs for {source}/{window}")
                    if scan["total"] is not None and scan["total"] != len(scan["ids"]):
                        raise ValueError(f"Incomplete scan for {source}/{window}")
                    if not set(scan["flagged"]) <= set(scan["ids"]):
                        raise ValueError(f"Invalid flags for {source}/{window}")
                    decisions = {canonical(c["work_id"]) for c in record["candidates"] if source in c["channels"]}
                    if not {canonical(k) for k in scan["flagged"]} <= decisions:
                        raise ValueError(f"Missing flagged decision for {source}/{window}")
    cards = {c["id"]: c for c in edition["items"]}
    rated = {c["id"]: c for c in record["candidates"] if "rating" in c}
    origins = {}
    for origin, keys in review["shortlists"].items():
        for key in keys:
            origins.setdefault(key, set()).add(origin)
    if set(rated) != set(origins):
        raise ValueError("Missing shortlist decision")
    works, titles = set(), set()
    for key, row in rated.items():
        work, title = canonical(row["work_id"]), title_key(row["title"])
        if work in works or title and title in titles:
            raise ValueError(f"Duplicate shortlist entry {key}")
        works.add(work)
        titles.add(title)
        if day >= "2026-12-17" and not set(row["lab_matches"]).issubset(review["labs"]):
            raise ValueError(f"Unknown lab reference {key}")
        if set(row["origins"]) != origins[key] or row["decision"] not in {"selected", "lower_priority"}:
            raise ValueError(f"Invalid review {key}")
        r = row["rating"]
        if any(type(r[k]) is not int or not 0 <= r[k] <= 5 for k in WEIGHTS):
            raise ValueError(f"Invalid component score {key}")
        if r["total"] != sum(r[k]*w for k,w in WEIGHTS.items()):
            raise ValueError(f"Incorrect score {key}")
        if key in cards and (cards[key]["rating"] != r or cards[key]["published"] != row["published"]):
            raise ValueError(f"Card differs from review {key}")
    order = sorted(rated, key=lambda k: (-rated[k]["rating"]["total"],
                                          -date.fromisoformat(rated[k]["published"]).toordinal(), k))
    limit = 15 if record["date"] >= "2027-01-01" else 20
    if set(cards) != set(order[:limit]):
        raise ValueError(f"Published set differs from top {limit}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("start", type=date.fromisoformat)
    parser.add_argument("end", type=date.fromisoformat)
    parser.add_argument("--peer", action="append", default=[], type=Path)
    args = parser.parse_args()
    roots = {"current": ROOT, **{f"peer-{i}": p for i,p in enumerate(args.peer,1)}}
    print(json.dumps(reconcile(roots, args.start.isoformat(), args.end.isoformat()), ensure_ascii=False, indent=2))
