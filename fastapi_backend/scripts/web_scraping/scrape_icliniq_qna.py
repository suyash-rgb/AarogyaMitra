"""
Scrape iCliniq Medical Q&A pages (`https://www.icliniq.com/qa`).

Mechanism (verified):
  - `https://www.icliniq.com/qa?page={N}` paginates across ~64,959+ questions (~30 unique
    questions per page across ~2,167 pages).
  - Each question page (`/qa/<topic>/<slug>`) returns server-rendered HTML (`200 OK`)
    containing structured `QAPage` and `BreadcrumbList` JSON-LD blocks with:
      - `mainEntity.name` (title)
      - `mainEntity.text` (full patient question)
      - `mainEntity.datePublished` (asked_at)
      - `mainEntity.upvoteCount`
      - `mainEntity.acceptedAnswer.text` (full doctor answer)
      - `mainEntity.acceptedAnswer.author.name` (doctor_name)
      - `mainEntity.acceptedAnswer.datePublished` (answered_at)
      - `BreadcrumbList` items for `speciality` and `topic`

Usage:
  python scrape_icliniq_qna.py --limit 5
  python scrape_icliniq_qna.py --start-page 1 --max-pages 100 --delay 0.5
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
log = logging.getLogger("icliniq_qna_scraper")

BASE_URL = "https://www.icliniq.com"
QA_LIST_URL = f"{BASE_URL}/qa"

OUT_DIR = Path(
    r"D:\MCA Sage Uni\Semester-3\Project Ideas\ArogyaMitra\fastapi_backend\datasets\new_medicine_pipeline\Patient Doctor QnA"
)
JSONL_PATH = OUT_DIR / "icliniq_qna.jsonl"
SKIPPED_PATH = OUT_DIR / "icliniq_qna_skipped.jsonl"
CSV_PATH = OUT_DIR / "icliniq_qna.csv"

CSV_FIELDS = [
    "url",
    "speciality",
    "topic",
    "title",
    "question",
    "answer",
    "doctor_name",
    "asked_at",
    "answered_at",
    "upvote_count",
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


def extract_question_links(html: str) -> List[str]:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup.find_all(["header", "nav", "footer"]):
        tag.decompose()
    links: List[str] = []
    seen: Set[str] = set()
    for a in soup.find_all("a", href=True):
        href = a["href"].split("?")[0].split("#")[0]
        if re.match(r"^(/qa/|https://www\.icliniq\.com/qa/)[^/]+/[^/]+$", href):
            full = href if href.startswith("http") else f"{BASE_URL}{href}"
            if full not in seen:
                seen.add(full)
                links.append(full)
    return links


def parse_question_page(html: str, url: str) -> Optional[Dict[str, Any]]:
    soup = BeautifulSoup(html, "html.parser")
    qa_data: Optional[Dict[str, Any]] = None
    bc_data: Optional[Dict[str, Any]] = None

    for sc in soup.find_all("script", type="application/ld+json"):
        try:
            obj = json.loads(sc.string or "")
        except Exception:
            continue
        if isinstance(obj, dict):
            if obj.get("@type") == "QAPage":
                qa_data = obj
            elif obj.get("@type") == "BreadcrumbList":
                bc_data = obj

    if not qa_data:
        return None

    main_ent = qa_data.get("mainEntity") or {}
    title = clean_text(main_ent.get("name") or "")
    question = clean_text(main_ent.get("text") or "")

    ans_obj = main_ent.get("acceptedAnswer") or {}
    if not ans_obj and isinstance(main_ent.get("suggestedAnswer"), list) and main_ent["suggestedAnswer"]:
        ans_obj = main_ent["suggestedAnswer"][0]

    answer = clean_text(ans_obj.get("text") or "")
    if not question or not answer:
        return None

    doc_author = ans_obj.get("author") or {}
    doctor_name = clean_text(doc_author.get("name") or "")
    asked_at = clean_text(str(main_ent.get("datePublished") or ""))
    answered_at = clean_text(str(ans_obj.get("datePublished") or ""))
    upvote_count = str(main_ent.get("upvoteCount") or "")

    speciality = ""
    topic = ""
    if bc_data:
        elems = bc_data.get("itemListElement") or []
        if len(elems) >= 3:
            speciality = clean_text((elems[2].get("item") or {}).get("name") or "")
        if len(elems) >= 4:
            topic = clean_text((elems[3].get("item") or {}).get("name") or "")

    return {
        "url": url,
        "speciality": speciality,
        "topic": topic,
        "title": title,
        "question": question,
        "answer": answer,
        "doctor_name": doctor_name,
        "asked_at": asked_at,
        "answered_at": answered_at,
        "upvote_count": upvote_count,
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
    seen: Set[str] = set()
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
            if not u or u in seen:
                continue
            seen.add(u)
            writer.writerow({k: rec.get(k, "") for k in CSV_FIELDS})
            rows += 1
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description="Scrape iCliniq /qa pages")
    parser.add_argument("--limit", type=int, default=0, help="Max questions to scrape (0 = unlimited)")
    parser.add_argument("--start-page", type=int, default=1, help="First /qa?page=N to crawl")
    parser.add_argument("--max-pages", type=int, default=2200, help="Max /qa listing pages to crawl")
    parser.add_argument("--delay", type=float, default=0.5, help="Delay between requests (seconds)")
    args = parser.parse_args()

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    done_urls = load_done_urls()
    log.info(f"Already processed URLs: {len(done_urls)}")

    saved = 0
    skipped = 0

    with httpx.Client(headers=HEADERS, follow_redirects=True, timeout=25.0) as client:
        with (
            JSONL_PATH.open("a", encoding="utf-8") as f_out,
            SKIPPED_PATH.open("a", encoding="utf-8") as f_skip,
        ):
            for page in range(args.start_page, args.start_page + args.max_pages):
                if args.limit and (saved + skipped) >= args.limit:
                    break

                list_url = f"{QA_LIST_URL}?page={page}"
                try:
                    rl = client.get(list_url)
                    if rl.status_code != 200:
                        log.info(f"Listing page {page} -> HTTP {rl.status_code}; stopping.")
                        break
                    q_links = extract_question_links(rl.text)
                    if not q_links:
                        log.info(f"Listing page {page} returned 0 links; stopping.")
                        break
                except Exception as e:
                    log.warning(f"Listing page {page} error: {e}")
                    continue

                new_on_page = 0
                for q_url in q_links:
                    if args.limit and (saved + skipped) >= args.limit:
                        break
                    if q_url in done_urls:
                        continue
                    new_on_page += 1
                    try:
                        rq = client.get(q_url)
                        if rq.status_code != 200:
                            f_skip.write(json.dumps({"url": q_url, "reason": f"http_{rq.status_code}"}) + "\n")
                            f_skip.flush()
                            done_urls.add(q_url)
                            skipped += 1
                            continue
                        rec = parse_question_page(rq.text, str(rq.url))
                        if not rec:
                            f_skip.write(json.dumps({"url": str(rq.url), "reason": "parse_failed"}) + "\n")
                            f_skip.flush()
                            done_urls.add(q_url)
                            skipped += 1
                        else:
                            f_out.write(json.dumps(rec, ensure_ascii=False) + "\n")
                            f_out.flush()
                            done_urls.add(q_url)
                            saved += 1
                    except Exception as e:
                        f_skip.write(json.dumps({"url": q_url, "reason": str(e)}) + "\n")
                        f_skip.flush()
                        done_urls.add(q_url)
                        skipped += 1

                    if args.delay > 0:
                        time.sleep(args.delay)

                log.info(f"Page {page}: links={len(q_links)}, new={new_on_page} | Saved={saved} | Skipped={skipped}")
                if args.delay > 0:
                    time.sleep(args.delay)

    total = export_csv()
    log.info(f"Done! Saved={saved}, Skipped={skipped} | Exported {total} rows -> {CSV_PATH}")


if __name__ == "__main__":
    main()
