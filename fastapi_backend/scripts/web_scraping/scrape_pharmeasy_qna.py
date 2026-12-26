"""Resumable scraper for PharmEasy AskEasy Q&A (https://pharmeasy.in/qna/).

AskEasy runs on WordPress + AnsPress + Yoast SEO, exposing all question URLs via:
    https://pharmeasy.in/qna/sitemap_index.xml -> question-sitemap*.xml
Uses lightweight httpx + BeautifulSoup (no headless browser required), checkpoints
incrementally to JSONL, and exports a QUOTE_ALL CSV into Patient Doctor QnA/.
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import random
import re
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import httpx
from bs4 import BeautifulSoup

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("scrape_pharmeasy_qna")

BACKEND_DIR = Path(__file__).resolve().parents[2]
QNA_DIR = BACKEND_DIR / "datasets" / "new_medicine_pipeline" / "Patient Doctor QnA"
JSONL_OUT = QNA_DIR / "pharmeasy_askeasy_qna.jsonl"
SKIP_OUT = QNA_DIR / "pharmeasy_askeasy_skipped.jsonl"
CSV_OUT = QNA_DIR / "pharmeasy_askeasy_qna.csv"

SITEMAP_INDEX_URL = "https://pharmeasy.in/qna/sitemap_index.xml"
QNA_HOME_URL = "https://pharmeasy.in/qna/"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

CSV_FIELDS = [
    "url",
    "canonical_url",
    "category",
    "question",
    "answer",
    "doctor_name",
    "asker_name",
    "asked_at",
    "answered_at",
]


def _clean(s: str | None) -> str:
    return re.sub(r"\s+", " ", (s or "").replace("\xa0", " ")).strip()


def fetch_question_urls(client: httpx.Client, discover_categories: bool = False) -> list[str]:
    urls: list[str] = []
    seen: set[str] = set()

    resp = client.get(SITEMAP_INDEX_URL)
    resp.raise_for_status()
    root = ET.fromstring(resp.text)
    ns = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    sub_sitemaps = [el.text.strip() for el in root.findall(".//sm:loc", ns) if el.text]

    for sm_url in sub_sitemaps:
        if "question-sitemap" not in sm_url:
            continue
        r = client.get(sm_url)
        r.raise_for_status()
        sroot = ET.fromstring(r.text)
        for el in sroot.findall(".//sm:loc", ns):
            if el.text:
                u = el.text.strip()
                if "/qna/question/" in u and u.rstrip("/") != "https://pharmeasy.in/qna/question" and u not in seen:
                    seen.add(u)
                    urls.append(u)

    if discover_categories:
        home = client.get(QNA_HOME_URL)
        if home.status_code == 200:
            soup = BeautifulSoup(home.text, "html.parser")
            cat_urls = sorted({
                a["href"] for a in soup.find_all("a", href=True)
                if "/qna/question-category/" in a["href"]
            })
            for cu in cat_urls:
                rc = client.get(cu)
                if rc.status_code == 200:
                    csoup = BeautifulSoup(rc.text, "html.parser")
                    for a in csoup.find_all("a", href=True):
                        href = a["href"].strip()
                        if "/qna/question/" in href and href not in seen:
                            seen.add(href)
                            urls.append(href)
                time.sleep(0.3)

    return urls


def parse_askeasy_html(html: str, source_url: str, final_url: str) -> dict[str, str] | None:
    soup = BeautifulSoup(html, "html.parser")

    canon_tag = soup.find("link", rel="canonical")
    canonical_url = _clean(canon_tag.get("href")) if canon_tag else final_url
    if not canonical_url:
        canonical_url = final_url

    h1 = soup.find("h1")
    question_title = _clean(h1.get_text(" ", strip=True)) if h1 else ""

    # Optional additional question body (distinct from answer .ap-q-content)
    q_body_el = soup.select_one(".ap-q-inner .ap-q-content, .ap-question .ap-q-content")
    q_body = _clean(q_body_el.get_text(" ", strip=True)) if q_body_el else ""
    question = f"{question_title} {q_body}".strip() if (q_body and q_body not in question_title) else question_title

    # Extract category from JSON-LD BreadcrumbList
    category = ""
    for sc in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(sc.string or "")
        except Exception:
            continue
        graph = data.get("@graph", [data]) if isinstance(data, dict) else (data if isinstance(data, list) else [])
        for item in graph:
            if isinstance(item, dict) and item.get("@type") == "BreadcrumbList":
                elems = item.get("itemListElement", [])
                for el in elems:
                    it = el.get("item", {}) if isinstance(el, dict) else {}
                    it_url = it.get("@id", "") if isinstance(it, dict) else ""
                    if "/question-category/" in it_url:
                        category = _clean(el.get("name"))
                        break

    # Asker metadata
    asker_name = ""
    asked_at = ""
    q_meta = soup.select_one(".ap-q-inner [class*='author'], .ap-q-cells [class*='author'], [class*='author']")
    if q_meta:
        parts = [_clean(x) for x in q_meta.get_text("|", strip=True).split("|") if _clean(x)]
        if parts:
            asker_name = parts[0]
        t_el = q_meta.find("time")
        if t_el:
            asked_at = _clean(t_el.get_text(" ", strip=True))

    # Answer & Doctor metadata
    answer = ""
    doctor_name = ""
    answered_at = ""
    ans_blocks = soup.select("#answers div[id^='answer'], #answers .ap-answer, .ap-answers .ap-answer")
    if not ans_blocks:
        ans_fallback = soup.select_one(".ap-answer-content")
        if ans_fallback:
            answer = _clean(ans_fallback.get_text(" ", strip=True))
    for block in ans_blocks:
        ans_el = block.select_one(".ap-answer-content, .ap-a-content, .ap-q-content")
        ans_txt = _clean(ans_el.get_text(" ", strip=True)) if ans_el else ""
        if len(ans_txt) > len(answer):
            answer = ans_txt
            t_ans = block.find("time")
            answered_at = _clean(t_ans.get_text(" ", strip=True)) if t_ans else ""
            doc_el = block.select_one(".ap-user-name, [class*='author'] a, [class*='name']")
            if doc_el:
                doctor_name = _clean(doc_el.get_text(" ", strip=True))
            else:
                # Fallback: leading text before timestamp in answer header
                hdr_txt = _clean(block.get_text(" ", strip=True))
                m_doc = re.match(r"^((?:Dr\.?\s+)?[A-Za-z.\s]{3,50}?)\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\b", hdr_txt)
                if m_doc:
                    doctor_name = _clean(m_doc.group(1))

    if not question or not answer:
        return None

    return {
        "url": source_url,
        "canonical_url": canonical_url,
        "category": category,
        "question": question,
        "answer": answer,
        "doctor_name": doctor_name,
        "asker_name": asker_name,
        "asked_at": asked_at,
        "answered_at": answered_at,
    }


def export_csv() -> int:
    if not JSONL_OUT.exists():
        return 0
    rows_by_url: dict[str, dict[str, Any]] = {}
    with JSONL_OUT.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
                u = obj.get("url")
                if u:
                    rows_by_url[u] = obj
            except json.JSONDecodeError:
                pass
    with CSV_OUT.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS, quoting=csv.QUOTE_ALL)
        writer.writeheader()
        for obj in rows_by_url.values():
            writer.writerow({k: obj.get(k, "") for k in CSV_FIELDS})
    return len(rows_by_url)


def main() -> None:
    parser = argparse.ArgumentParser(description="Scrape PharmEasy AskEasy Q&A")
    parser.add_argument("--limit", type=int, default=0, help="Max new URLs to scrape (0 = all)")
    parser.add_argument("--min-delay", type=float, default=1.0, help="Min delay between requests (s)")
    parser.add_argument("--max-delay", type=float, default=2.5, help="Max delay between requests (s)")
    parser.add_argument("--discover-categories", action="store_true", help="Also scan /qna/ category pages")
    args = parser.parse_args()

    QNA_DIR.mkdir(parents=True, exist_ok=True)
    done_urls: set[str] = set()
    for p in (JSONL_OUT, SKIP_OUT):
        if p.exists():
            with p.open("r", encoding="utf-8") as f:
                for line in f:
                    try:
                        u = json.loads(line).get("url")
                        if u:
                            done_urls.add(u)
                    except Exception:
                        pass

    with httpx.Client(headers=HEADERS, follow_redirects=True, timeout=25.0) as client:
        all_urls = fetch_question_urls(client, discover_categories=args.discover_categories)
        targets = [u for u in all_urls if u not in done_urls]
        if args.limit > 0:
            targets = targets[: args.limit]
        logger.info(f"Sitemap URLs: {len(all_urls):,} | Already done: {len(done_urls):,} | Targets: {len(targets):,}")

        saved = 0
        skipped = 0
        consecutive_errors = 0
        try:
            with (
                JSONL_OUT.open("a", encoding="utf-8") as jf,
                SKIP_OUT.open("a", encoding="utf-8") as sf,
            ):
                for idx, url in enumerate(targets, start=1):
                    try:
                        resp = client.get(url)
                        if resp.status_code in (404, 410):
                            sf.write(json.dumps({"url": url, "status": resp.status_code}) + "\n")
                            sf.flush()
                            skipped += 1
                            consecutive_errors = 0
                        elif resp.status_code >= 400:
                            logger.warning(f"[{idx}/{len(targets)}] HTTP {resp.status_code} for {url}")
                            sf.write(json.dumps({"url": url, "status": resp.status_code}) + "\n")
                            sf.flush()
                            skipped += 1
                            consecutive_errors += 1
                        else:
                            rec = parse_askeasy_html(resp.text, url, str(resp.url))
                            if rec:
                                jf.write(json.dumps(rec, ensure_ascii=False) + "\n")
                                jf.flush()
                                saved += 1
                                consecutive_errors = 0
                            else:
                                sf.write(json.dumps({"url": url, "status": "empty_parse"}) + "\n")
                                sf.flush()
                                skipped += 1
                                consecutive_errors = 0
                    except Exception as exc:
                        logger.warning(f"[{idx}/{len(targets)}] Error {url}: {exc}")
                        consecutive_errors += 1

                    if consecutive_errors >= 10:
                        logger.error("Stopping early after 10 consecutive errors.")
                        break

                    if idx % 25 == 0 or idx == len(targets):
                        logger.info(f"Progress {idx}/{len(targets)} | Saved: {saved} | Skipped: {skipped}")

                    time.sleep(random.uniform(args.min_delay, args.max_delay))
        finally:
            total_csv = export_csv()
            logger.info(f"Exported {total_csv:,} rows -> {CSV_OUT}")


if __name__ == "__main__":
    main()
