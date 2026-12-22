"""Standalone Apollo Pharmacy HealthQuery Q&A Scraper.

Saves all outputs in the same folder as this script:
  - apollo_healthquery_urls.txt
  - apollo_healthquery_qna.jsonl
  - apollo_healthquery_skipped.jsonl
  - apollo_healthquery_qna.csv (when --export-csv is passed)

Dependencies:
  pip install httpx beautifulsoup4
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import random
import re
import time
from pathlib import Path
from typing import Dict, List, Optional, Set

import httpx
from bs4 import BeautifulSoup

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("apollo_healthquery_standalone")

OUT_DIR = Path(__file__).resolve().parent
SITEMAP_INDEX_URL = "https://www.apollopharmacy.in/sitemap/sitemap-healthquery.xml"


def get_output_paths(sitemap_num: int) -> Dict[str, Path]:
    tag = f"sitemap_{sitemap_num}" if sitemap_num > 0 else "all"
    return {
        "urls": OUT_DIR / f"apollo_healthquery_{tag}_urls.txt",
        "qna_jsonl": OUT_DIR / f"apollo_healthquery_{tag}_qna.jsonl",
        "skipped_jsonl": OUT_DIR / f"apollo_healthquery_{tag}_skipped.jsonl",
        "qna_csv": OUT_DIR / f"apollo_healthquery_{tag}_qna.csv",
    }

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

CSV_FIELDS = [
    "url",
    "canonical_url",
    "product_slug",
    "question",
    "answer",
    "doctor_name",
    "doctor_qualification",
    "doctor_profile_url",
    "answered_ago",
    "asker_info",
    "asker_gender",
    "asker_age",
]


def load_seen_urls(path: Path) -> Set[str]:
    seen: Set[str] = set()
    if not path.exists():
        return seen
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
                u = rec.get("url")
                if u:
                    seen.add(u)
            except Exception:
                continue
    return seen


def append_jsonl(path: Path, record: Dict) -> None:
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def fetch_sitemap_urls(client: httpx.Client, sitemap_num: int, urls_cache_txt: Path, refresh: bool = False) -> List[str]:
    if urls_cache_txt.exists() and not refresh:
        urls = [u.strip() for u in urls_cache_txt.read_text(encoding="utf-8").splitlines() if u.strip()]
        if urls:
            return urls

    if sitemap_num > 0:
        sub_urls = [f"https://www.apollopharmacy.in/sitemap/sitemap-pharmacy-healthquery-{sitemap_num}.xml"]
    else:
        idx_resp = client.get(SITEMAP_INDEX_URL)
        idx_resp.raise_for_status()
        sub_urls = re.findall(r"<loc>(.*?)</loc>", idx_resp.text)

    all_urls: List[str] = []
    for sm_url in sub_urls:
        logger.info(f"Fetching sitemap: {sm_url}")
        resp = client.get(sm_url)
        resp.raise_for_status()
        locs = re.findall(r"<loc>(.*?)</loc>", resp.text)
        all_urls.extend(locs)

    deduped = list(dict.fromkeys(all_urls))
    urls_cache_txt.write_text("\n".join(deduped) + "\n", encoding="utf-8")
    return deduped


def parse_healthquery_html(html: str, url: str, canonical_url: str = "") -> Optional[Dict]:
    """Extract Q&A fields using structural DOM traversal."""
    soup = BeautifulSoup(html, "html.parser")
    h1 = soup.find("h1")
    if not h1:
        return None
    question = re.sub(r"\s+", " ", h1.get_text(" ", strip=True)).strip()
    if not question:
        return None

    card = h1.parent.parent if h1.parent and h1.parent.parent else h1.parent
    if not card:
        return None

    asker_info = ""
    asker_gender = ""
    asker_age: Optional[int] = None
    for p_tag in card.find_all("p", recursive=False):
        txt = re.sub(r"\s+", " ", p_tag.get_text(" ", strip=True)).strip()
        if txt.lower().startswith("asked by"):
            asker_info = txt
            m_ga = re.search(r"Asked by\s+([A-Za-z]+)\s*,\s*(\d+)", txt, re.I)
            if m_ga:
                asker_gender = m_ga.group(1)
                asker_age = int(m_ga.group(2))
            break

    doctor_name = ""
    doctor_qualification = ""
    doctor_profile_url = ""
    answered_ago = ""
    doc_link = card.find("a", href=re.compile(r"/doctors/"))
    if doc_link:
        doctor_profile_url = doc_link.get("href", "").strip()
        ps = [re.sub(r"\s+", " ", x.get_text(" ", strip=True)).strip() for x in doc_link.find_all("p")]
        ps = [x for x in ps if x]
        if len(ps) >= 1:
            doctor_name = ps[0]
        if len(ps) >= 2:
            doctor_qualification = ps[1]
        if len(ps) >= 3:
            answered_ago = ps[2]

    answer = ""
    for div in card.find_all("div", recursive=False):
        if div.find("h1") or div.find("a", href=re.compile(r"/doctors/")) or div.find("img"):
            continue
        txt = re.sub(r"\s+", " ", div.get_text(" ", strip=True)).strip()
        if len(txt) >= 20:
            answer = txt
            break

    if not answer:
        return None

    m_slug = re.search(r"apollopharmacy\.in/([^/]+)/health-queries/", url)
    product_slug = m_slug.group(1) if m_slug else ""

    return {
        "url": url,
        "canonical_url": canonical_url or url,
        "product_slug": product_slug,
        "question": question,
        "answer": answer,
        "doctor_name": doctor_name,
        "doctor_qualification": doctor_qualification,
        "doctor_profile_url": doctor_profile_url,
        "answered_ago": answered_ago,
        "asker_info": asker_info,
        "asker_gender": asker_gender,
        "asker_age": asker_age,
    }


def export_csv(qna_jsonl: Path, qna_csv: Path) -> int:
    if not qna_jsonl.exists():
        return 0
    deduped: Dict[str, Dict] = {}
    with qna_jsonl.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
                key = rec.get("canonical_url") or rec.get("url")
                if key:
                    deduped[key] = rec
            except Exception:
                continue
    if not deduped:
        return 0
    with qna_csv.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS, extrasaction="ignore", quoting=csv.QUOTE_ALL)
        writer.writeheader()
        writer.writerows(deduped.values())
    return len(deduped)


def main() -> None:
    parser = argparse.ArgumentParser(description="Standalone Apollo Pharmacy HealthQuery Q&A Scraper")
    parser.add_argument("--sitemap", type=int, default=1, help="Sub-sitemap number 1..8 (0 = all)")
    parser.add_argument("--limit", type=int, default=50, help="Max Q&A pages to scrape this run (0 = all)")
    parser.add_argument("--all", action="store_true", help="Scrape all sitemaps (1..8) with no limit")
    parser.add_argument("--min-delay", type=float, default=1.0, help="Min polite delay between requests (seconds)")
    parser.add_argument("--max-delay", type=float, default=3.0, help="Max polite delay between requests (seconds)")
    parser.add_argument("--refresh-sitemaps", action="store_true", help="Re-fetch sitemap XMLs")
    parser.add_argument("--export-csv", action="store_true", help="Export JSONL cache to CSV")
    args = parser.parse_args()

    if args.all:
        args.sitemap = 0
        args.limit = 0

    paths = get_output_paths(args.sitemap)
    seen = load_seen_urls(paths["qna_jsonl"]) | load_seen_urls(paths["skipped_jsonl"])

    with httpx.Client(headers=HEADERS, follow_redirects=True, timeout=20.0) as client:
        all_urls = fetch_sitemap_urls(client, args.sitemap, paths["urls"], refresh=args.refresh_sitemaps)
        pending = [u for u in all_urls if u not in seen]
        if args.limit > 0:
            pending = pending[: args.limit]

        total_locs = len(all_urls)
        already_done = len(seen)
        remaining = len(pending)
        if args.limit > 0:
            pending = pending[: args.limit]

        logger.info(
            f"Sitemap <loc> URLs: {total_locs:,} | Already done: {already_done:,} | "
            f"Remaining: {remaining:,} | Targets this run: {len(pending):,}"
        )

        saved = 0
        consecutive_errors = 0
        for i, url in enumerate(pending, 1):
            done_so_far = already_done + i
            try:
                resp = client.get(url)
                if resp.status_code in (403, 429):
                    logger.error(f"HTTP {resp.status_code} rate-limit/block at {url}; stopping immediately.")
                    break
                if resp.status_code == 404:
                    append_jsonl(paths["skipped_jsonl"], {"url": url, "reason": "http_404"})
                    consecutive_errors = 0
                    time.sleep(random.uniform(args.min_delay, args.max_delay))
                    continue
                resp.raise_for_status()
                consecutive_errors = 0

                rec = parse_healthquery_html(resp.text, url, canonical_url=str(resp.url))
                if not rec:
                    append_jsonl(paths["skipped_jsonl"], {"url": url, "reason": "no_qna_parsed"})
                else:
                    append_jsonl(paths["qna_jsonl"], rec)
                    saved += 1
                    logger.info(
                        f"[{done_so_far:,}/{total_locs:,} total | {i}/{len(pending)} run] "
                        f"Saved Q&A ({rec['doctor_name'] or 'N/A'}): "
                        f"Q={len(rec['question'])}c, A={len(rec['answer'])}c"
                    )
            except Exception as e:
                consecutive_errors += 1
                logger.warning(f"[{i}/{len(pending)}] Error fetching {url}: {e}")
                if consecutive_errors >= 5:
                    logger.error("5 consecutive errors; stopping early.")
                    break

            time.sleep(random.uniform(args.min_delay, args.max_delay))

    logger.info(f"Run finished: saved {saved} new Q&A pairs.")
    if args.export_csv:
        n_csv = export_csv(paths["qna_jsonl"], paths["qna_csv"])
        logger.info(f"Exported {n_csv:,} unique Q&A pairs to {paths['qna_csv']}")


if __name__ == "__main__":
    main()
