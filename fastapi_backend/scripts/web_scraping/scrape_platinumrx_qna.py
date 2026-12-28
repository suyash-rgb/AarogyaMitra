"""
Scrape PlatinumRx Health Queries Q&A pages.

Mechanism (verified):
  - `https://www.platinumrx.in/sitemap/health-queries-sitemap.xml` lists ~278 medicine
    health-query listing URLs (`/health-queries/<medicine-slug>/<medicine-id>`).
  - Each listing page shows truncated preview cards with `href` links to individual
    full question detail pages: `/health-queries/<medicine-slug>/<medicine-id>/<question-slug>-<qid>`.
  - Each detail page is server-rendered Next.js HTML (`200 OK`, no browser needed) containing:
    - `<h1>`: full question
    - `Asked by ...`: asker demographics & age
    - `<a href="/editorial-policy/...">`: expert name & qualification (e.g., B. Pharma)
    - Full untruncated answer paragraph
    - Embedded RSC payload with `queryId`, `initialHelpfulCount`, `medicineId`, `medicineName`, `saltComposition`.

Usage:
  python scrape_platinumrx_qna.py --limit 5
  python scrape_platinumrx_qna.py
"""

import argparse
import csv
import json
import logging
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

import httpx
from bs4 import BeautifulSoup

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger("platinumrx_qna_scraper")

BASE_URL = "https://www.platinumrx.in"
SITEMAP_URL = f"{BASE_URL}/sitemap/health-queries-sitemap.xml"

OUT_DIR = Path(
    r"D:\MCA Sage Uni\Semester-3\Project Ideas\ArogyaMitra\fastapi_backend\datasets\new_medicine_pipeline\Patient Doctor QnA"
)
JSONL_PATH = OUT_DIR / "platinumrx_qna.jsonl"
SKIPPED_PATH = OUT_DIR / "platinumrx_qna_skipped.jsonl"
CSV_PATH = OUT_DIR / "platinumrx_qna.csv"

CSV_FIELDS = [
    "query_id",
    "medicine_id",
    "medicine_name",
    "salt_composition",
    "url",
    "listing_url",
    "question",
    "answer",
    "expert_name",
    "expert_qualification",
    "asker_info",
    "helpful_count",
]

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}


def clean_text(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


def fetch_listing_urls(client: httpx.Client) -> List[str]:
    r = client.get(SITEMAP_URL)
    r.raise_for_status()
    return re.findall(r"<loc>(.*?)</loc>", r.text)


def extract_detail_urls(html: str, listing_url: str) -> List[str]:
    soup = BeautifulSoup(html, "html.parser")
    # Match /health-queries/<slug>/<med_id>/<question_slug>
    med_path = listing_url.replace(BASE_URL, "").rstrip("/")
    links: List[str] = []
    seen: Set[str] = set()
    for a in soup.find_all("a", href=True):
        href = a["href"].split("?")[0]
        if href.startswith(med_path + "/") and len(href) > len(med_path) + 1:
            full = href if href.startswith("http") else f"{BASE_URL}{href}"
            if full not in seen:
                seen.add(full)
                links.append(full)
    return links


def parse_detail_page(html: str, detail_url: str, listing_url: str) -> Optional[Dict[str, Any]]:
    soup = BeautifulSoup(html, "html.parser")
    h1 = soup.find("h1")
    if not h1:
        return None
    question = clean_text(h1.get_text(" ", strip=True))
    if not question:
        return None

    # Asker info usually sits in the sibling <p> right after <h1>
    asker_info = ""
    h1_parent = h1.parent
    if h1_parent:
        for p in h1_parent.find_all("p"):
            txt = clean_text(p.get_text(" ", strip=True))
            if txt.lower().startswith("asked by"):
                asker_info = txt
                break

    # Expert block: <a href="/editorial-policy/...">
    expert_name = ""
    expert_qual = ""
    answer = ""
    expert_link = soup.find("a", href=re.compile(r"^/editorial-policy/"))
    if expert_link:
        ps = [clean_text(p.get_text(" ", strip=True)) for p in expert_link.find_all("p")]
        if len(ps) >= 1:
            expert_name = ps[0]
        if len(ps) >= 2:
            expert_qual = ps[1]

        # The answer <p> is inside the parent container of expert_link (excluding expert_link itself)
        ans_container = expert_link.parent
        if ans_container:
            # Find direct/non-expert paragraphs with substantial answer text
            candidates = []
            for p in ans_container.find_all("p"):
                if expert_link in p.parents:
                    continue
                txt = clean_text(p.get_text(" ", strip=True))
                if txt and "found helpful" not in txt.lower() and txt != asker_info:
                    candidates.append(txt)
            if candidates:
                answer = max(candidates, key=len)

    if not answer:
        return None

    # Extract metadata from RSC __next_f payload (escaped or unescaped JSON)
    unescaped = html.replace('\\"', '"')
    query_id = ""
    helpful_count = ""
    medicine_id = ""
    medicine_name = ""
    salt_composition = ""

    m_qid = re.search(r'"queryId":(\d+)', unescaped)
    if m_qid:
        query_id = m_qid.group(1)
    else:
        m_url_qid = re.search(r"-(\d+)$", detail_url.rstrip("/"))
        if m_url_qid:
            query_id = m_url_qid.group(1)

    m_help = re.search(r'"initialHelpfulCount":(\d+)', unescaped)
    if m_help:
        helpful_count = m_help.group(1)

    m_mid = re.search(r'"medicineId":"([^"]*)"', unescaped)
    if m_mid:
        medicine_id = m_mid.group(1)

    m_mname = re.search(r'"medicineName":"([^"]*)"', unescaped)
    if m_mname:
        medicine_name = m_mname.group(1)

    m_salt = re.search(r'"saltComposition":"([^"]*)"', unescaped)
    if m_salt:
        salt_composition = m_salt.group(1)

    return {
        "query_id": query_id,
        "medicine_id": medicine_id,
        "medicine_name": medicine_name,
        "salt_composition": salt_composition,
        "url": detail_url,
        "listing_url": listing_url,
        "question": question,
        "answer": answer,
        "expert_name": expert_name,
        "expert_qualification": expert_qual,
        "asker_info": asker_info,
        "helpful_count": helpful_count,
    }


def load_done_urls() -> Set[str]:
    done: Set[str] = set()
    for p in (JSONL_PATH, SKIPPED_PATH):
        if p.exists():
            with p.open("r", encoding="utf-8") as f:
                for line in f:
                    try:
                        obj = json.loads(line)
                        if obj.get("url"):
                            done.add(obj["url"])
                    except Exception:
                        pass
    return done


def export_csv() -> int:
    if not JSONL_PATH.exists():
        return 0
    seen_urls: Set[str] = set()
    rows = 0
    with JSONL_PATH.open("r", encoding="utf-8") as fin, CSV_PATH.open("w", encoding="utf-8", newline="") as fout:
        writer = csv.DictWriter(fout, fieldnames=CSV_FIELDS, quoting=csv.QUOTE_ALL)
        writer.writeheader()
        for line in fin:
            try:
                rec = json.loads(line)
            except Exception:
                continue
            u = rec.get("url", "")
            if not u or u in seen_urls:
                continue
            seen_urls.add(u)
            writer.writerow({k: rec.get(k, "") for k in CSV_FIELDS})
            rows += 1
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description="Scrape PlatinumRx Health Queries Q&A")
    parser.add_argument("--limit", type=int, default=0, help="Max listing pages to process (0 = all)")
    parser.add_argument("--delay", type=float, default=0.3, help="Delay between requests (seconds)")
    args = parser.parse_args()

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    done_urls = load_done_urls()
    log.info(f"Already processed detail URLs: {len(done_urls)}")

    saved = 0
    skipped = 0

    with httpx.Client(headers=HEADERS, follow_redirects=True, timeout=25.0) as client:
        listing_urls = fetch_listing_urls(client)
        if args.limit > 0:
            listing_urls = listing_urls[: args.limit]
        log.info(f"Target medicine listing pages: {len(listing_urls)}")

        with (
            JSONL_PATH.open("a", encoding="utf-8") as f_out,
            SKIPPED_PATH.open("a", encoding="utf-8") as f_skip,
        ):
            for idx, l_url in enumerate(listing_urls, start=1):
                try:
                    rl = client.get(l_url)
                    if rl.status_code != 200:
                        log.warning(f"Listing {l_url} -> HTTP {rl.status_code}")
                        continue
                    detail_urls = extract_detail_urls(rl.text, l_url)
                except Exception as e:
                    log.warning(f"Listing error {l_url}: {e}")
                    continue

                for d_url in detail_urls:
                    if d_url in done_urls:
                        continue
                    try:
                        rd = client.get(d_url)
                        if rd.status_code != 200:
                            f_skip.write(json.dumps({"url": d_url, "reason": f"http_{rd.status_code}"}) + "\n")
                            f_skip.flush()
                            done_urls.add(d_url)
                            skipped += 1
                            continue
                        rec = parse_detail_page(rd.text, str(rd.url), l_url)
                        if not rec:
                            f_skip.write(json.dumps({"url": str(rd.url), "reason": "parse_failed"}) + "\n")
                            f_skip.flush()
                            done_urls.add(d_url)
                            skipped += 1
                        else:
                            f_out.write(json.dumps(rec, ensure_ascii=False) + "\n")
                            f_out.flush()
                            done_urls.add(d_url)
                            saved += 1
                    except Exception as e:
                        f_skip.write(json.dumps({"url": d_url, "reason": str(e)}) + "\n")
                        f_skip.flush()
                        done_urls.add(d_url)
                        skipped += 1

                    if args.delay > 0:
                        time.sleep(args.delay)

                if idx % 20 == 0 or idx == len(listing_urls):
                    log.info(f"Listings {idx}/{len(listing_urls)} | Saved={saved} | Skipped={skipped}")

                if args.delay > 0:
                    time.sleep(args.delay)

    total = export_csv()
    log.info(f"Done! Saved={saved}, Skipped={skipped} | Exported {total} rows -> {CSV_PATH}")


if __name__ == "__main__":
    main()
