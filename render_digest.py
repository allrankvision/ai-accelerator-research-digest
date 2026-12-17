"""Validate editions and reading guides and render the self-contained research digest."""
import argparse
import base64
import json
import math
import re
import tempfile
from datetime import date
from html import escape
from pathlib import Path
from urllib.parse import urlsplit
from xml.etree import ElementTree

from scripts.daily_review import WEIGHTS as RATING_WEIGHTS, canonical, validate_review, validate_history_rows

ROOT = Path(__file__).resolve().parent
OUTPUT = ROOT / "index.html"


def bilingual(value):
    if not all(isinstance(value[key], str) and value[key].strip() for key in ("en", "zh")):
        raise ValueError("Expected nonempty English and Chinese text")


def https_url(value):
    url = urlsplit(value)
    if url.scheme != "https" or not url.hostname or url.username:
        raise ValueError("Expected an HTTPS source link")


def validate_topics(tags, topics):
    if not isinstance(tags, list) or any(not isinstance(tag, str) or tag not in topics for tag in tags):
        raise ValueError("Expected a list of registered topic IDs")
    if len(set(tags)) != len(tags):
        raise ValueError("Duplicate topic ID")


ORIGINAL_MEDIA = {"image", "hosted_image", "demo"}
EVIDENCE_TYPES = {"measured", "simulation", "projection"}
HARDWARE_ROLES = {"primary", "baseline", "prototype"}


def validate_vendors(vendors):
    for vendor in vendors.values():
        bilingual(vendor["name"])
        for target in vendor.get("watch", []):
            if not target["platform"].strip():
                raise ValueError("Hardware watch target requires a platform name")
            if target["segment"] not in {"datacenter", "client"}:
                raise ValueError("Hardware watch target requires a datacenter or client segment")
            https_url(target["url"])


def validate_hardware(rows, vendors, evidence):
    seen = set()
    for row in rows:
        signature = (row["vendor"], row["platform"], row["role"])
        if row["vendor"] not in vendors or row["role"] not in HARDWARE_ROLES or not row["platform"].strip():
            raise ValueError("Hardware coverage requires a registered vendor, platform and role")
        index = row["evidence"]
        if type(index) is not int or not 0 <= index < len(evidence):
            raise ValueError("Hardware coverage requires a valid evidence row index")
        if row["role"] == "primary" and evidence[index]["kind"] != "measured":
            raise ValueError("A primary hardware measurement must point to measured evidence")
        if signature in seen:
            raise ValueError("Duplicate hardware coverage on an item")
        seen.add(signature)


def validate_evidence(rows, source_count):
    if not isinstance(rows, list) or not rows:
        raise ValueError("Every item needs at least one evidence row")
    for row in rows:
        if row["kind"] not in EVIDENCE_TYPES:
            raise ValueError("Unknown evidence type")
        for field in ("metric", "result", "conditions"):
            bilingual(row[field])
        source = row["source"]
        if type(source) is not int or not 0 <= source < source_count:
            raise ValueError("Evidence row requires a valid source index")


def validate_visual(visual, source_count):
    bilingual(visual["title"])
    bilingual(visual["caption"])
    source = visual["source"]
    if type(source) is not int or not 0 <= source < source_count:
        raise ValueError("Visual requires a valid source index")
    kind = visual["kind"]
    if kind in {"hosted_image", "demo"}:
        https_url(visual["preview_url"])
        bilingual(visual["alt"])
        bilingual(visual["credit"])
        return
    if kind == "reference":
        return
    if kind == "flow":
        if len(visual["steps"]) < 2:
            raise ValueError("A flow diagram requires at least two steps")
        for step in visual["steps"]:
            bilingual(step)
        return
    if kind == "panels":
        if not visual["panels"]:
            raise ValueError("A setup diagram requires at least one panel")
        for panel in visual["panels"]:
            bilingual(panel["label"])
            bilingual(panel["detail"])
        return
    if kind in {"image", "illustration"}:
        bilingual(visual["alt"])
        bilingual(visual["credit"])
        license_link = visual.get("license")
        if license_link:
            license_url = urlsplit(license_link)
            if license_url.scheme != "https" or not license_url.hostname or license_url.username:
                raise ValueError("Original figure requires an HTTPS license link")
        elif kind == "image" and visual.get("user_supplied") is not True:
            raise ValueError("Original figure requires an HTTPS license link")
        asset = Path(visual["asset"])
        if asset.name != str(asset) or asset.suffix not in {".gif", ".png", ".svg", ".webp"}:
            raise ValueError("Original figure requires a GIF, PNG, SVG or WebP filename in figures/")
        try:
            content = (ROOT / "figures" / asset).read_bytes()
        except OSError as error:
            raise ValueError(f"Cannot read figure asset {asset}") from error
        if asset.suffix == ".png":
            if not content.startswith(b"\x89PNG\r\n\x1a\n"):
                raise ValueError(f"Figure asset {asset} is not a PNG")
            media_type = "image/png"
        elif asset.suffix == ".webp":
            if content[:4] != b"RIFF" or content[8:12] != b"WEBP":
                raise ValueError(f"Figure asset {asset} is not a WebP")
            media_type = "image/webp"
        elif asset.suffix == ".gif":
            if not content.startswith((b"GIF87a", b"GIF89a")):
                raise ValueError(f"Figure asset {asset} is not a GIF")
            media_type = "image/gif"
        else:
            if ElementTree.fromstring(content).tag != "{http://www.w3.org/2000/svg}svg":
                raise ValueError(f"Figure asset {asset} is not an SVG")
            media_type = "image/svg+xml"
        visual["image_data"] = f"data:{media_type};base64," + base64.b64encode(content).decode("ascii")
        return
    if kind == "table":
        bilingual(visual["row_heading"])
        columns = visual["columns"]
        if not columns or not visual["rows"]:
            raise ValueError("Table requires columns and data")
        for column in columns:
            bilingual(column)
        for row in visual["rows"]:
            bilingual(row["label"])
            if len(row["values"]) != len(columns):
                raise ValueError("Table row does not match its columns")
            if not all(isinstance(value, str) for value in row["values"]):
                raise ValueError("Table cells must preserve the published display values as text")
        return
    if kind not in {"bars", "matrix"}:
        raise ValueError("Unknown visual type")
    maximum = visual["max"]
    if not math.isfinite(maximum) or maximum <= 0 or not visual["rows"]:
        raise ValueError("Numeric chart requires a positive scale and data")
    if not isinstance(visual["unit"], str):
        raise ValueError("Numeric chart requires a unit label")
    if kind == "matrix":
        bilingual(visual["row_heading"])
        if not visual["columns"]:
            raise ValueError("Results matrix requires column labels")
        for column in visual["columns"]:
            bilingual(column)
    for row in visual["rows"]:
        bilingual(row["label"])
        values = [row["value"]] if kind == "bars" else row["values"]
        if kind == "matrix" and len(values) != len(visual["columns"]):
            raise ValueError("Matrix row does not match its columns")
        if not all(type(value) in (int, float) and 0 <= value <= maximum for value in values):
            raise ValueError("Chart value is outside its scale")


def validate_edition(edition, day, topics, vendors):
    start = date.fromisoformat(edition["window_start"])
    if edition["date"] != day.isoformat() or start > day:
        raise ValueError("Invalid edition date or coverage window")
    validate_collection(edition, topics, vendors, window=(start, day))


def validate_collection(collection, topics, vendors, window=None):
    bilingual(collection["intro"])
    ids = set()
    for item in collection["items"]:
        if item["id"] in ids or not item["id"].strip():
            raise ValueError("Duplicate or empty item ID")
        ids.add(item["id"])
        if item["type"] not in {"paper", "github", "blog"}:
            raise ValueError("Unknown item type")
        published = date.fromisoformat(item["published"])
        backfill = item.get("backfill")
        if backfill is not None and backfill not in ("reader", "discovery"):
            raise ValueError("Expected a reader or discovery backfill")
        if window is not None and (published > window[1] or (published < window[0] and backfill is None)):
            raise ValueError("Publication is outside the edition window")
        for key in ("title", "summary", "problem", "method", "outcome", "caveat"):
            bilingual(item[key])
        validate_topics(item.get("topics", []), topics)
        for detail in item.get("method_details", []):
            bilingual(detail["label"])
            bilingual(detail["detail"])
        if window is not None:
            rating = item["rating"]
            for key in RATING_WEIGHTS:
                if type(rating[key]) is not int or not 0 <= rating[key] <= 5:
                    raise ValueError(f"{key} rating must be an integer from 0 to 5")
            bilingual(rating["rationale"])
            rating["total"] = sum(rating[key] * weight for key, weight in RATING_WEIGHTS.items())
        if not item["sources"]:
            raise ValueError("Every item requires a source")
        for source in item["sources"]:
            https_url(source["url"])
            bilingual(source["label"])
        if "affiliations" in item:
            affiliations = item["affiliations"]
            source = affiliations["source"]
            if type(source) is not int or not 0 <= source < len(item["sources"]):
                raise ValueError("Author affiliations need a valid source index")
            organizations = affiliations["organizations"]
            if not isinstance(organizations, list):
                raise ValueError("Author organizations must be a list")
            for organization in organizations:
                bilingual(organization)
        validate_evidence(item["evidence"], len(item["sources"]))
        validate_hardware(item.get("hardware", []), vendors, item["evidence"])
        visuals = item.get("visuals", [])
        if "visuals" not in item and item.get("visual") is not None:
            visuals = [item["visual"]]
        if not isinstance(visuals, list):
            raise ValueError("Expected a list of visuals")
        for visual in visuals:
            validate_visual(visual, len(item["sources"]))
        media_count = sum(v["kind"] in ORIGINAL_MEDIA for v in visuals)
        if not 1 <= media_count <= 4 or visuals[0]["kind"] not in ORIGINAL_MEDIA:
            raise ValueError(f"{item['id']} needs one to four original figures or demos, with one first")
        if any(v["kind"] not in ORIGINAL_MEDIA | {"table", "reference"} for v in visuals):
            raise ValueError(f"{item['id']} contains an editorial substitute for original media")
        item["visuals"] = visuals

    for highlight in collection.get("briefing", []):
        bilingual(highlight["title"])
        bilingual(highlight["summary"])
        if not highlight["links"]:
            raise ValueError("Briefing points must link to items in the edition")
        for reference in highlight["links"]:
            bilingual(reference["label"])
            if reference["id"] not in ids:
                raise ValueError(f"Briefing references an absent item: {reference['id']}")


def validate_discovery(record, day, topics, edition):
    if record["date"] != day.isoformat() or record["mode"] not in {"recorded", "reconstructed"}:
        raise ValueError("Invalid discovery date or recording mode")
    bilingual(record["note"])
    channels = set()
    for channel in record["coverage"]:
        key = channel["id"]
        if not key or key in channels:
            raise ValueError("Duplicate or empty coverage ID")
        channels.add(key)
        if channel["status"] not in {"checked", "partial", "unavailable", "not_checked", "unknown"}:
            raise ValueError(f"Unknown coverage status for {key}")
        if channel.get("window_start") and date.fromisoformat(channel["window_start"]) > day:
            raise ValueError(f"Source coverage starts after the discovery date: {key}")
        for url in channel["urls"]:
            https_url(url)
        bilingual(channel["note"])
    if not channels:
        raise ValueError("Discovery records require source coverage")

    decisions = {
        "selected", "out_of_scope", "already_covered", "insufficient_evidence",
        "lower_priority", "pending_verification",
    }
    ids = set()
    selected = {}
    selected_works = set()
    for candidate in record["candidates"]:
        key = candidate["id"]
        if not key or key in ids:
            raise ValueError("Duplicate or empty candidate ID")
        ids.add(key)
        if not candidate["work_id"] or not candidate["title"].strip():
            raise ValueError(f"Candidate requires a work ID and title: {key}")
        if candidate["published"] is not None and date.fromisoformat(candidate["published"]) > day:
            raise ValueError(f"Candidate has a future publication date: {key}")
        https_url(candidate["primary_url"])
        if not candidate["channels"] or not set(candidate["channels"]) <= channels:
            raise ValueError(f"Candidate refers to a missing coverage entry: {key}")
        validate_topics(candidate["topics"], topics)
        bilingual(candidate["reason"])
        if candidate["decision"] not in decisions:
            raise ValueError(f"Unknown selection decision for {key}")
        if candidate["decision"] == "selected":
            work_id = canonical(candidate["work_id"])
            if not work_id or work_id in selected_works:
                raise ValueError(f"Empty or duplicate selected work ID: {key}")
            selected_works.add(work_id)
            selected[key] = (set(candidate["topics"]), candidate["published"], candidate["title"])

    published = {}
    for item in edition["items"] if edition else []:
        title = item["title"]["en"]
        if item["title"]["zh"] != title:
            raise ValueError(f"Both language views must retain the original title: {item['id']}")
        published[item["id"]] = (set(item.get("topics", [])), item["published"], title)
    if selected != published:
        raise ValueError("Selected IDs, topics, dates and titles must match the published edition")


def write_html(path, html):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
        try:
            file.write(html)
            file.close()
            Path(file.name).replace(path)
        finally:
            Path(file.name).unlink(missing_ok=True)


def render_archive(editions):
    entries = []
    for edition in editions:
        day = escape(edition["date"])
        entries.append(f'<li><a href="../index.html?edition={day}">{day}</a>'
                       f' <span>· {len(edition["items"])} 条 / entries</span></li>')
    archive = (ROOT / "reports" / "index.html.template").read_text(encoding="utf-8")
    if archive.count("{{ARCHIVE_ENTRIES}}") != 1:
        raise ValueError("Archive template requires one entries placeholder")
    return archive.replace("{{ARCHIVE_ENTRIES}}", "\n    ".join(entries))


GENERATED_REPORT = "<!-- Generated from the edition JSON by render_digest.py -->"


def render_github_archive(editions):
    directory = ["# AI 加速器研究日报", "",
                 "[打开在线双语阅读器](https://allrankvision.github.io/ai-accelerator-research-digest/)",
                 "", "## 历期导览", ""]
    for edition in editions:
        day = edition["date"]
        directory.append(f'- [{day}](reports/{day}.md) · {len(edition["items"])} 篇')
        path = ROOT / "reports" / f"{day}.md"
        # Keep the original, hand-edited Chinese reports at their published URLs.
        if path.exists() and not path.read_text(encoding="utf-8").startswith(GENERATED_REPORT):
            continue
        lines = [GENERATED_REPORT, "", f"# AI 加速器研究日报 · {day}", "",
                 "[返回历期导览](../README.md)", "", edition["intro"]["zh"]]
        for item in edition["items"]:
            sources = item["sources"]
            orgs = [org["zh"] for org in item.get("affiliations", {}).get("organizations", [])]
            lines.extend(["", "## " + item["title"]["zh"], "",
                          " · ".join([item["byline"], *orgs, item["published"]]),
                          "", item["summary"]["zh"]])
            for visual in item["visuals"]:
                if visual["kind"] in ORIGINAL_MEDIA:
                    url = visual.get("preview_url") or "../figures/" + visual["asset"]
                    source = sources[visual["source"]]["url"]
                    lines.extend(["", f'![{visual["alt"]["zh"]}]({url})', "",
                                  f'{visual["caption"]["zh"]} [{visual["credit"]["zh"]}]({source})'])
            for label, key in (("研究问题", "problem"), ("方法", "method"), ("结果", "outcome")):
                lines.extend(["", f'**{label}**　{item[key]["zh"]}'])
            for row in item["evidence"]:
                source = sources[row["source"]]["url"]
                lines.extend(["", f'- **{row["metric"]["zh"]}**　{row["result"]["zh"]}。'
                              f'{row["conditions"]["zh"]} [数据出处]({source})'])
            lines.extend(["", "**局限**　" + item["caveat"]["zh"], "",
                          " · ".join(f'[{s["label"]["zh"]}]({s["url"]})' for s in sources)])
        write_html(path, "\n".join(lines) + "\n")
    write_html(ROOT / "README.md", "\n".join(directory) + "\n")


def main(expected_latest=None):
    topics = json.loads((ROOT / "topics.json").read_text(encoding="utf-8"))
    for label in topics.values():
        bilingual(label)
    vendors = json.loads((ROOT / "vendors.json").read_text(encoding="utf-8"))
    validate_vendors(vendors)
    editions = []
    for path in sorted((ROOT / "editions").glob("*.json"), reverse=True):
        try:
            edition = json.loads(path.read_text(encoding="utf-8"))
            validate_edition(edition, date.fromisoformat(path.stem), topics, vendors)
        except (ValueError, KeyError, TypeError, ElementTree.ParseError) as error:
            raise SystemExit(f"{path.name}: {error}") from error
        editions.append(edition)
    if not editions:
        raise SystemExit("No editions found")
    if expected_latest is not None and editions[0]["date"] != expected_latest.isoformat():
        raise SystemExit(f"Expected latest edition {expected_latest}, found {editions[0]['date']}")
    guides = []
    for path in sorted((ROOT / "guides").glob("*.json")):
        try:
            guide = json.loads(path.read_text(encoding="utf-8"))
            bilingual(guide["title"])
            validate_collection(guide, topics, vendors)
        except (ValueError, KeyError, TypeError, ElementTree.ParseError) as error:
            raise SystemExit(f"guides/{path.name}: {error}") from error
        guide["id"] = path.stem
        guides.append(guide)
    editions_by_date = {edition["date"]: edition for edition in editions}
    recorded_dates = set()
    candidates = []
    published_ids = {}
    for path in sorted((ROOT / "discovery").glob("*.json")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            validate_discovery(record, date.fromisoformat(path.stem), topics, editions_by_date.get(path.stem))
            validate_review(record, editions_by_date.get(path.stem), path.stem == editions[0]["date"])
        except (ValueError, KeyError, TypeError) as error:
            raise SystemExit(f"discovery/{path.name}: {error}") from error
        recorded_dates.add(path.stem)
        edition = editions_by_date.get(path.stem)
        cards = {item["id"]: item for item in edition["items"]} if edition else {}
        for candidate in record["candidates"]:
            if candidate["decision"] != "selected":
                candidates.append({"issue": record["date"], **candidate})
                continue
            work_id = canonical(candidate["work_id"])
            published_ids[work_id] = record["date"]
            card = cards[candidate["id"]]
            if "work_id" in card and canonical(card["work_id"]) != work_id:
                raise SystemExit(f"Work ID differs from discovery for {card['id']}")
            if candidate.get("version") != card.get("version"):
                raise SystemExit(f"Version differs from discovery for {card['id']}")
            card["work_id"] = work_id
    try:
        validate_history_rows(editions)
    except (KeyError, ValueError, TypeError) as exc:
        raise SystemExit(str(exc)) from exc
    # Preserve the ledger, but send resolved leads to the published card.
    candidates = [c for c in candidates if c["decision"] not in {"pending_verification", "already_covered"}
                  or canonical(c["work_id"]) not in published_ids
                  or (c["decision"] == "pending_verification"
                      and c["issue"] > published_ids[canonical(c["work_id"])])]
    for edition in editions:
        if edition["date"] not in recorded_dates:
            raise SystemExit(f"Missing discovery record for edition {edition['date']}")
    for edition in editions:
        edition["items"].sort(key=lambda item: (
            -item["rating"]["total"],
            -date.fromisoformat(item["published"]).toordinal(),
            item["id"],
        ))
    template = (ROOT / "digest.html.template").read_text(encoding="utf-8")
    html = template
    published_vendors = {row["vendor"] for collection in [*editions, *guides]
                         for item in collection["items"] for row in item.get("hardware", [])}
    vendor_names = {key: vendor["name"] for key, vendor in vendors.items() if key in published_vendors}
    for placeholder, data in (("{{TOPICS}}", topics), ("{{VENDORS}}", vendor_names), ("{{EDITIONS}}", editions),
                              ("{{GUIDES}}", guides), ("{{CANDIDATES}}", candidates)):
        if template.count(placeholder) != 1:
            raise SystemExit(f"Template must contain one {placeholder} placeholder")
        payload = json.dumps(data, ensure_ascii=False, allow_nan=False).replace("<", "\\u003c")
        html = html.replace(placeholder, payload, 1)
    archive = render_archive(editions)
    write_html(OUTPUT, html)
    write_html(ROOT / "reports" / "index.html", archive)
    render_github_archive(editions)
    print(f"Rendered {len(editions)} edition(s). Latest: {editions[0]['date']}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expect-latest", type=date.fromisoformat, metavar="YYYY-MM-DD",
                        help="require this edition to be the default before replacing the reader")
    main(parser.parse_args().expect_latest)
