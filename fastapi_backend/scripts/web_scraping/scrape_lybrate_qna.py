"""
Scrape Lybrate Health Feed / Topic Q&A pages (including all doctor answers per question).

Mechanism (verified):
  - Lybrate's robots.txt and sitemap.xml have an infinite 301 self-redirect loop, so sitemap discovery cannot be used.
  - Lybrate is a Next.js app whose SSR HTML embeds `__NEXT_DATA__` (including `buildId` and full `questionDTO` + `answers`).
  - Topic Q&A listing pages paginate cleanly via Next.js's data endpoint:
      https://www.lybrate.com/_next/data/{build_id}/topic/{topic_slug}/health-feed/questions/desktop.json?page={N}
    returning 10 Q&A items per page until HTTP 404/410 or empty list.
  - Each question page (`/question/{code}/x` or full `seoPageUrl`) embeds `pageProps.feedbackItems.questionDTO`,
    which contains the full question `body`, `topics`, primary `sp` (speciality), and ALL doctor `answers`
    (each with `richText`, doctor `namePrefix`/`firstName`/`lastName`, `speciality`, `degrees`, `preSlugUrl`, `created`).
  - New topic slugs discovered in `questionDTO.topics` are queued via BFS to expand coverage across specialties.

Usage:
  python scrape_lybrate_qna.py --limit 5
  python scrape_lybrate_qna.py --max-pages-per-topic 20 --delay 0.8
"""

import argparse
import csv
import json
import logging
import re
import time
from collections import deque
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import httpx
from bs4 import BeautifulSoup

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger("lybrate_qna_scraper")

BASE_URL = "https://www.lybrate.com"
HEALTH_FEED_URL = f"{BASE_URL}/health-feed"

OUT_DIR = Path(
    r"D:\MCA Sage Uni\Semester-3\Project Ideas\ArogyaMitra\fastapi_backend\datasets\new_medicine_pipeline\Patient Doctor QnA"
)
JSONL_PATH = OUT_DIR / "lybrate_qna.jsonl"
SKIPPED_PATH = OUT_DIR / "lybrate_qna_skipped.jsonl"
CSV_PATH = OUT_DIR / "lybrate_qna.csv"

CSV_FIELDS = [
    "question_id",
    "answer_id",
    "answer_index",
    "total_answers",
    "url",
    "title",
    "question",
    "answer",
    "doctor_name",
    "doctor_speciality",
    "doctor_degrees",
    "doctor_city",
    "answered_at",
    "primary_speciality",
    "topics",
]

SEED_TOPICS = [
    "rashes",
    "managing-acne",
    "diabetes",
    "fever",
    "acidity",
    "hair-fall",
    "headache",
    "thyroid-disorders",
    "pcos",
    "high-blood-pressure",
    "cough",
    "back-pain",
    "allergy",
    "depression",
    "pregnancy",
    "asthma",
    "urinary-tract-infection",
    "joint-pain",
    "high-cholesterol",
    "irregular-periods",
    "stomach-pain",
    "skin-care",
    "weight-loss",
    "anxiety",
    "constipation",
    "vitamin-deficiency",
]

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}


def clean_html_text(html_str: str) -> str:
    if not html_str:
        return ""
    text = BeautifulSoup(html_str, "html.parser").get_text(" ", strip=True)
    return re.sub(r"\s+", " ", text).strip()


def extract_next_data(html: str) -> Optional[Dict[str, Any]]:
    soup = BeautifulSoup(html, "html.parser")
    script = soup.find("script", id="__NEXT_DATA__")
    if not script or not script.string:
        return None
    try:
        return json.loads(script.string)
    except json.JSONDecodeError:
        return None


def get_build_id_and_seed_urls(client: httpx.Client) -> Tuple[str, List[str]]:
    resp = client.get(HEALTH_FEED_URL)
    resp.raise_for_status()
    nd = extract_next_data(resp.text)
    if not nd or not nd.get("buildId"):
        raise RuntimeError("Could not extract Next.js buildId from Lybrate /health-feed")
    build_id = nd["buildId"]
    items = nd.get("props", {}).get("pageProps", {}).get("healthFeed", {}).get("healthFeed") or []
    seed_urls = []
    for it in items:
        u = it.get("seoPageUrl")
        if u and "/question/" in u:
            seed_urls.append(u if u.startswith("http") else f"{BASE_URL}{u}")
    return build_id, seed_urls


def fetch_topic_question_urls(
    client: httpx.Client,
    build_id: str,
    topic_slug: str,
    max_pages: int,
    delay: float,
) -> List[str]:
    urls: List[str] = []
    for page in range(1, max_pages + 1):
        data_url = f"{BASE_URL}/_next/data/{build_id}/topic/{topic_slug}/health-feed/questions/desktop.json?page={page}"
        try:
            r = client.get(data_url)
        except Exception as e:
            log.warning(f"Topic {topic_slug} page {page} error: {e}")
            break
        if r.status_code in (404, 410):
            break
        if r.status_code != 200:
            log.warning(f"Topic {topic_slug} page {page} -> HTTP {r.status_code}")
            break
        try:
            payload = r.json()
        except Exception:
            break
        items = payload.get("pageProps", {}).get("healthFeed", {}).get("healthFeed") or []
        if not items:
            break
        for it in items:
            seo = it.get("seoPageUrl")
            if seo and "/question/" in seo:
                urls.append(seo if seo.startswith("http") else f"{BASE_URL}{seo}")
        if delay > 0:
            time.sleep(delay * 0.5)
    return urls


def parse_question_page(html: str, final_url: str) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    nd = extract_next_data(html)
    if not nd:
        return None, []
    pp = nd.get("props", {}).get("pageProps", {})
    fi = pp.get("feedbackItems", {})
    qdto = fi.get("questionDTO")
    if not qdto or not qdto.get("body"):
        return None, []

    q_code = str(qdto.get("code") or pp.get("questionCode") or "")
    title = clean_html_text(pp.get("questionTitle") or fi.get("title") or "")
    question_body = clean_html_text(qdto.get("body") or "")
    primary_spec = (qdto.get("sp") or "").strip()

    topic_names: List[str] = []
    discovered_topic_slugs: List[str] = []
    for t in qdto.get("topics") or []:
        if t.get("name"):
            topic_names.append(t["name"].strip())
        if t.get("pageUrl"):
            discovered_topic_slugs.append(t["pageUrl"].strip("/"))

    answers_out: List[Dict[str, Any]] = []
    for ans in qdto.get("answers") or []:
        ans_text = clean_html_text(ans.get("richText") or ans.get("body") or "")
        if not ans_text:
            continue
        doc = ans.get("from") or {}
        name_parts = [doc.get("namePrefix") or "", doc.get("firstName") or "", doc.get("lastName") or ""]
        doc_name = re.sub(r"\s+", " ", " ".join(p for p in name_parts if p)).strip()
        answers_out.append(
            {
                "answer_id": str(ans.get("code") or ""),
                "answer": ans_text,
                "doctor_name": doc_name,
                "doctor_speciality": (doc.get("speciality") or "").strip(),
                "doctor_degrees": (doc.get("degrees") or "").strip(),
                "doctor_city": (doc.get("preSlugUrl") or "").strip(),
                "answered_at": (ans.get("created") or ans.get("formattedCreatedDate") or "").strip(),
            }
        )

    if not answers_out:
        return None, discovered_topic_slugs

    record = {
        "question_id": q_code,
        "url": final_url,
        "title": title,
        "question": question_body,
        "primary_speciality": primary_spec,
        "topics": " | ".join(topic_names),
        "total_answers": len(answers_out),
        "answers": answers_out,
    }
    return record, discovered_topic_slugs


def load_done_ids() -> Set[str]:
    done: Set[str] = set()
    for p in (JSONL_PATH, SKIPPED_PATH):
        if p.exists():
            with p.open("r", encoding="utf-8") as f:
                for line in f:
                    try:
                        obj = json.loads(line)
                        if obj.get("question_id"):
                            done.add(str(obj["question_id"]))
                        elif obj.get("url"):
                            m = re.search(r"/question/(\d+)", obj["url"])
                            if m:
                                done.add(m.group(1))
                    except Exception:
                        pass
    return done


def export_csv() -> int:
    if not JSONL_PATH.exists():
        return 0
    rows_written = 0
    seen_pairs: Set[Tuple[str, str]] = set()
    with JSONL_PATH.open("r", encoding="utf-8") as fin, CSV_PATH.open("w", encoding="utf-8", newline="") as fout:
        writer = csv.DictWriter(fout, fieldnames=CSV_FIELDS, quoting=csv.QUOTE_ALL)
        writer.writeheader()
        for line in fin:
            try:
                rec = json.loads(line)
            except Exception:
                continue
            qid = str(rec.get("question_id") or "")
            answers = rec.get("answers") or []
            total = len(answers)
            for idx, ans in enumerate(answers, start=1):
                aid = str(ans.get("answer_id") or idx)
                if (qid, aid) in seen_pairs:
                    continue
                seen_pairs.add((qid, aid))
                writer.writerow(
                    {
                        "question_id": qid,
                        "answer_id": aid,
                        "answer_index": idx,
                        "total_answers": total,
                        "url": rec.get("url", ""),
                        "title": rec.get("title", ""),
                        "question": rec.get("question", ""),
                        "answer": ans.get("answer", ""),
                        "doctor_name": ans.get("doctor_name", ""),
                        "doctor_speciality": ans.get("doctor_speciality", ""),
                        "doctor_degrees": ans.get("doctor_degrees", ""),
                        "doctor_city": ans.get("doctor_city", ""),
                        "answered_at": ans.get("answered_at", ""),
                        "primary_speciality": rec.get("primary_speciality", ""),
                        "topics": rec.get("topics", ""),
                    }
                )
                rows_written += 1
    return rows_written


def main() -> None:
    parser = argparse.ArgumentParser(description="Scrape Lybrate Health Feed & Topic Q&As")
    parser.add_argument("--limit", type=int, default=0, help="Max questions to scrape (0 = unlimited)")
    parser.add_argument("--max-pages-per-topic", type=int, default=25, help="Max pages per topic")
    parser.add_argument("--max-topics", type=int, default=100, help="Max topics to crawl via BFS")
    parser.add_argument("--delay", type=float, default=0.8, help="Delay between requests (seconds)")
    args = parser.parse_args()

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    done_ids = load_done_ids()
    log.info(f"Already processed question IDs: {len(done_ids)}")

    saved_q = 0
    skipped_q = 0

    with httpx.Client(headers=HEADERS, follow_redirects=True, timeout=25.0) as client:
        build_id, feed_urls = get_build_id_and_seed_urls(client)
        log.info(f"Lybrate Next.js buildId={build_id} | /health-feed seed URLs={len(feed_urls)}")

        topic_queue: deque[str] = deque(SEED_TOPICS)
        seen_topics: Set[str] = set(SEED_TOPICS)
        url_queue: deque[str] = deque(feed_urls)
        queued_qids: Set[str] = set()

        for u in feed_urls:
            m = re.search(r"/question/(\d+)", u)
            if m:
                queued_qids.add(m.group(1))

        topics_crawled = 0

        with (
            JSONL_PATH.open("a", encoding="utf-8") as f_out,
            SKIPPED_PATH.open("a", encoding="utf-8") as f_skip,
        ):
            while (topic_queue and topics_crawled < args.max_topics) or url_queue:
                if args.limit and (saved_q + skipped_q) >= args.limit:
                    break

                # Refill url_queue from next topic if needed
                while not url_queue and topic_queue and topics_crawled < args.max_topics:
                    slug = topic_queue.popleft()
                    topics_crawled += 1
                    t_urls = fetch_topic_question_urls(
                        client, build_id, slug, args.max_pages_per_topic, args.delay
                    )
                    added = 0
                    for u in t_urls:
                        m = re.search(r"/question/(\d+)", u)
                        qid = m.group(1) if m else u
                        if qid not in done_ids and qid not in queued_qids:
                            queued_qids.add(qid)
                            url_queue.append(u)
                            added += 1
                    log.info(f"Topic '{slug}' ({topics_crawled}/{args.max_topics}): found {len(t_urls)} URLs, queued {added} new")

                if not url_queue:
                    break

                q_url = url_queue.popleft()
                m = re.search(r"/question/(\d+)", q_url)
                qid = m.group(1) if m else q_url
                if qid in done_ids:
                    continue

                try:
                    rq = client.get(q_url)
                    if rq.status_code != 200:
                        f_skip.write(json.dumps({"question_id": qid, "url": q_url, "reason": f"http_{rq.status_code}"}) + "\n")
                        f_skip.flush()
                        done_ids.add(qid)
                        skipped_q += 1
                        continue

                    record, new_topics = parse_question_page(rq.text, str(rq.url))
                    for ts in new_topics:
                        if ts and ts not in seen_topics:
                            seen_topics.add(ts)
                            topic_queue.append(ts)

                    if not record:
                        f_skip.write(json.dumps({"question_id": qid, "url": str(rq.url), "reason": "no_answers_or_parse_failed"}) + "\n")
                        f_skip.flush()
                        done_ids.add(qid)
                        skipped_q += 1
                    else:
                        f_out.write(json.dumps(record, ensure_ascii=False) + "\n")
                        f_out.flush()
                        done_ids.add(qid)
                        saved_q += 1
                except Exception as e:
                    log.warning(f"Error scraping {q_url}: {e}")
                    f_skip.write(json.dumps({"question_id": qid, "url": q_url, "reason": str(e)}) + "\n")
                    f_skip.flush()
                    done_ids.add(qid)
                    skipped_q += 1

                if (saved_q + skipped_q) % 10 == 0 or (args.limit and (saved_q + skipped_q) >= args.limit):
                    log.info(f"Progress questions={saved_q + skipped_q} | Saved={saved_q} | Skipped={skipped_q}")

                if args.delay > 0:
                    time.sleep(args.delay)

    total_rows = export_csv()
    log.info(f"Done! Questions saved={saved_q}, skipped={skipped_q} | Exported {total_rows} (question, answer) rows -> {CSV_PATH}")


if __name__ == "__main__":
    main()
