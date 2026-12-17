"""Fail before deploying if Jekyll omitted or changed either headline count."""

from bs4 import BeautifulSoup

from main import ROOT, SITE_DATA, load_snapshot, profile_id


def check_pages():
    stats = load_snapshot(SITE_DATA, profile_id())
    if not stats:
        raise ValueError("No verified statistics for the configured profile")
    for path in ("index.html", "en/index.html"):
        page = BeautifulSoup((ROOT / "_site" / path).read_text(encoding="utf-8"), "html.parser")
        for selector, field in (("#total_pub_summary", "publication_count"), ("#total_cit", "citedby")):
            matches = page.select(selector)
            if len(matches) != 1 or matches[0].get_text(strip=True) != str(stats[field]):
                raise ValueError(f"{path}: expected {field} = {stats[field]}")
        print(f"{path}: verified Scholar snapshot from {stats['updated']}")


if __name__ == "__main__":
    check_pages()
