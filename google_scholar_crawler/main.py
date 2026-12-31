"""Build a verified Google Scholar snapshot for Jekyll and the stats branch."""

import argparse
import json
import os
import re
import time
from datetime import datetime, timezone
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import Request, urlopen

import yaml
from bs4 import BeautifulSoup


ROOT = Path(__file__).resolve().parents[1]
RESULTS = Path(__file__).resolve().parent / "results"
SITE_DATA = ROOT / "_data" / "scholar.json"
PAGE_SIZE = 100


def parameter(url, key):
    values = parse_qs(urlsplit(url).query).get(key, [])
    return values[0] if len(values) == 1 else ""


def profile_id():
    config = yaml.safe_load((ROOT / "_config.yml").read_text(encoding="utf-8"))
    author_id = parameter(config["author"]["googlescholar"], "user")
    if not re.fullmatch(r"[\w-]+", author_id, flags=re.ASCII):
        raise ValueError("Set author.googlescholar to a profile URL in _config.yml")
    return author_id


def fetch_page(author_id, start):
    params = {"user": author_id, "hl": "en", "pagesize": PAGE_SIZE}
    if start:
        params["cstart"] = start
    url = "https://scholar.google.com/citations?" + urlencode(params)
    request = Request(url, headers={"User-Agent": "AcademicHomepage/1.0"})
    with urlopen(request, timeout=25) as response:
        return response.read().decode("utf-8")


def number(text):
    if not re.fullmatch(r"(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)", text):
        raise ValueError("Invalid Scholar citation count")
    return int(text.replace(",", ""))


def belongs_to(paper, author_id):
    owner, _, key = paper.partition(":")
    return owner == author_id and re.fullmatch(r"[A-Za-z0-9_-]+", key) is not None


def collect(author_id):
    publications = {}
    while True:
        start = len(publications)
        page = BeautifulSoup(fetch_page(author_id, start), "html.parser")
        canonical = page.select_one('link[rel="canonical"][href]')
        if not canonical or parameter(canonical["href"], "user") != author_id:
            raise ValueError("Missing or unexpected Scholar profile")
        if not start:
            # Scholar reports all-time and recent citations side by side.
            row = page.select_one("#gsc_rsb_st tbody tr")
            if not row or not row.get_text(strip=True).startswith("Citations"):
                raise ValueError("Missing Scholar citation totals")
            total = row.select_one(".gsc_rsb_std")
            if not total:
                raise ValueError("Missing all-time citations")
            citedby = number(total.get_text(strip=True))

        rows = page.select("#gsc_a_b .gsc_a_tr")
        more = page.select_one("#gsc_bpf_more")
        label = page.select_one("#gsc_a_nn")
        interval = re.findall(r"\d+", label.get_text().replace(",", "")) if label else []
        if not rows or not more or interval != [str(start + 1), str(start + len(rows))]:
            raise ValueError("Incomplete Scholar publication page")
        for row in rows:
            link = row.select_one(".gsc_a_at[href]")
            citations = row.select_one(".gsc_a_ac")
            paper = parameter(link["href"], "citation_for_view") if link else ""
            if not belongs_to(paper, author_id) or paper in publications or citations is None:
                raise ValueError("Wrong author, duplicate or incomplete publication")
            publications[paper] = {"num_citations": number(citations.get_text(strip=True) or "0")}

        if more.has_attr("disabled"):
            break
        if len(rows) != PAGE_SIZE:
            raise ValueError("Truncated Scholar publication page")

    if not citedby and any(p["num_citations"] for p in publications.values()):
        raise ValueError("Inconsistent Scholar citation totals")
    return {
        "scholar_id": author_id,
        "updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "publication_count": len(publications),
        "citedby": citedby,
        "publications": publications,
    }


def load_snapshot(path, author_id):
    """Ignore legacy branch data without an author or a complete article list."""
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        papers = data["publications"]
        if not isinstance(papers, dict) or data["scholar_id"] != author_id:
            return None
        if not papers or len(papers) != data["publication_count"]:
            return None
        updated = datetime.fromisoformat(data["updated"])
        if updated.tzinfo is None or updated > datetime.now(timezone.utc):
            return None
        if not all(belongs_to(key, author_id) for key in papers):
            return None
        counts = [data["citedby"], *(p["num_citations"] for p in papers.values())]
        if all(type(count) is int and count >= 0 for count in counts):
            return data
    except (KeyError, ValueError, TypeError):
        pass
    return None


def save(path, data):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(path)


def main(daily=False):
    """Return True only when a new, verified snapshot was written."""
    author_id = profile_id()
    branch_data = RESULTS / "gs_data.json"
    # Restore the last successful run before contacting Scholar. A push can
    # still publish unrelated homepage edits during a Scholar outage.
    cached = load_snapshot(branch_data, author_id)
    seed = load_snapshot(SITE_DATA, author_id)
    if cached:
        updated = datetime.fromisoformat(cached["updated"]).astimezone(timezone.utc)
        if not seed or updated > datetime.fromisoformat(seed["updated"]):
            save(SITE_DATA, cached)
            seed = cached
        # Both scheduled checks fall in the same UTC day, beginning at 08:00 CST.
        if daily and updated.date() == datetime.now(timezone.utc).date():
            print(f"Using today's verified Scholar snapshot from {updated.isoformat()}")
            return False

    for attempt in range(3):
        try:
            data = collect(author_id)
            break
        except (OSError, HTTPException, ValueError) as error:
            # Do not immediately retry a refusal or rate limit.
            refused = isinstance(error, HTTPError) and 400 <= error.code < 500
            if isinstance(error, HTTPError):
                error.close()
            if refused or attempt == 2:
                # Automatic runs may reuse verified data. Keep the original
                # timestamp so the next scheduled check will still try.
                if not daily or not seed:
                    raise
                print(f"::notice::Scholar refresh skipped ({error}). "
                      f"Keeping verified statistics from {seed['updated']}.")
                return False
            print(f"Scholar fetch failed ({error}), retrying...", flush=True)
            time.sleep(10 * (attempt + 1))

    RESULTS.mkdir(exist_ok=True)
    save(branch_data, data)
    save(RESULTS / "gs_data_shieldsio.json", {
        "schemaVersion": 1, "label": "citations", "message": str(data["citedby"]),
    })
    save(SITE_DATA, data)
    print(f"{author_id}: {data['publication_count']} works, {data['citedby']} citations")
    return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--daily", action="store_true",
                        help="Reuse today's data or fall back to verified data during outages")
    refreshed = main(daily=parser.parse_args().daily)
    if output := os.environ.get("GITHUB_OUTPUT"):
        with open(output, "a", encoding="utf-8") as stream:
            print(f"refreshed={'true' if refreshed else 'false'}", file=stream)
