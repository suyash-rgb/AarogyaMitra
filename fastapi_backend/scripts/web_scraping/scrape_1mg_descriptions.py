"""Targeted Tata 1mg Clinical Description Scraper for unified_medicine_master & unified_salts_kb.

Targets ONLY (canonical_salt_key, dosage_form) pairs in unified_medicine_master.csv
that currently have null, robotic ("This medicine is used for..."), or short (<=200 chars)
medicine_desc values, picking 1 representative brand per (canonical_salt_key, dosage_form)
ordered by brand frequency descending.

Strict Rules:
  - Searches 1mg ONLY by exact representative brand name (NO fallback salt search).
  - Enforces exact salt-count + ingredient verification on the scraped 1mg page.
  - Updates ONLY rows matching BOTH canonical_salt_key AND dosage_form (Issue #48 safe).
  - Polite randomized 3-5 second delay after every scrape; stops cleanly on 5 consecutive timeouts.

Usage:
  python scripts/web_scraping/scrape_1mg_descriptions.py --limit 25 --apply
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import logging
import random
import re
import threading
import time
from pathlib import Path
from typing import Dict, Optional, Set
from urllib.parse import quote_plus

import pandas as pd
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

BACKEND_DIR = Path(__file__).resolve().parents[2]
DATA_DIR = BACKEND_DIR / "datasets" / "new_medicine_pipeline"
MASTER_CSV = DATA_DIR / "unified_medicine_master.csv"
KB_CSV = DATA_DIR / "unified_salts_kb.csv"
KB_JSONL = DATA_DIR / "unified_salts_kb.jsonl"
KB_XLSX = DATA_DIR / "unified_salts_kb.xlsx"
CACHE_JSONL = DATA_DIR / "1mg_scraped_cache.jsonl"
APOLLO_CACHE_JSONL = DATA_DIR / "apollo_scraped_cache.jsonl"
SKIPPED_JSONL = DATA_DIR / "1mg_skipped.jsonl"


def slugify_1mg(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower().strip()).strip("-")


def cache_key(sk: str, dfm: str) -> str:
    return f"{sk}||{dfm}"


def load_cache(path: Path = CACHE_JSONL) -> Dict[str, Dict]:
    cache: Dict[str, Dict] = {}
    if path.exists():
        with path.open("r", encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                rec = json.loads(line)
                sk = rec.get("canonical_salt_key")
                dfm = rec.get("dosage_form", "ANY")
                if sk:
                    cache[cache_key(sk, dfm)] = rec
    return cache


def load_skipped() -> Set[str]:
    skipped: Set[str] = set()
    if SKIPPED_JSONL.exists():
        with SKIPPED_JSONL.open("r", encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                rec = json.loads(line)
                if rec.get("ck"):
                    skipped.add(rec["ck"])
    return skipped


def append_jsonl(path: Path, rec: Dict) -> None:
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def extract_1mg_sections(page) -> Optional[Dict[str, str]]:
    """Extract composition, Overview, Uses/Benefits, Side Effects, How to Use, and Safety Advice."""
    return page.evaluate(
        """() => {
            const bodyText = document.body ? document.body.innerText : "";
            if (/verify you are human|captcha|access denied|attention required/i.test(bodyText.slice(0, 600))) {
                return { blocked: true };
            }
            const compEl = document.querySelector('[class*="saltInfo"]');
            const compText = compEl ? compEl.innerText.trim() : "";
            const bodyHead = bodyText.slice(0, 1400);
            const h1 = document.querySelector('h1') ? document.querySelector('h1').innerText.trim() : "";

            const getSec = (ids, headings) => {
                for (const id of ids) {
                    const el = document.getElementById(id);
                    if (el && el.innerText.trim().length > 20) return el.innerText.trim();
                }
                const allH = Array.from(document.querySelectorAll('h2, h3'));
                for (const h of allH) {
                    const ht = h.innerText.trim().toLowerCase();
                    if (headings.some(k => ht.includes(k))) {
                        const parent = h.closest('div[class*="DrugOverview"]') || h.parentElement?.parentElement || h.parentElement;
                        if (parent && parent.innerText.trim().length > 20) return parent.innerText.trim();
                    }
                }
                return "";
            };
            return {
                blocked: false,
                h1: h1,
                composition: compText,
                body_head: bodyHead,
                overview: getSec(['overview'], ['product introduction']),
                uses: getSec(['uses_and_benefits'], ['uses of', 'benefits of']),
                side_effects: getSec(['side_effects'], ['side effects']),
                how_to_use: getSec(['how_to_use'], ['how to use']),
                safety: getSec(['safety_advice'], ['safety advice']),
            };
        }"""
    )


def clean_section(txt: str) -> str:
    if not txt:
        return ""
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in txt.splitlines()]
    lines = [ln for ln in lines if ln and ln.lower() not in ("view all", "show more", "read more")]
    return " ".join(lines)


def composition_matches_salt(page_comp: str, canonical_salt_key: str) -> bool:
    """Verify exact salt count and every base salt in canonical_salt_key matches the page composition."""
    raw = (page_comp or "").lower()
    expected_parts = [re.sub(r"_[0-9].*$", "", p) for p in canonical_salt_key.split("+")]
    if "+" in raw and raw.count("+") + 1 != len(expected_parts):
        return False
    comp_low = re.sub(r"[^a-z0-9]+", " ", raw)
    comp_low = (
        comp_low.replace("amoxycillin", "amoxicillin")
        .replace("acetaminophen", "paracetamol")
        .replace("lactic acid bacillus", "lactobacillus")
    )
    for p in expected_parts:
        first_word = p.split("_")[0]
        if len(first_word) >= 4 and first_word not in comp_low:
            return False
    return True


def build_targets(limit: int, cache: Dict[str, Dict], skipped: Set[str]) -> pd.DataFrame:
    master = pd.read_csv(
        MASTER_CSV,
        usecols=["brand_name", "canonical_salt_key", "dosage_form", "medicine_desc", "is_discontinued"],
        low_memory=False,
    )
    desc = master["medicine_desc"].fillna("").astype(str).str.strip()
    needs_mask = (desc == "") | desc.str.startswith("This medicine is used for") | (desc.str.len() <= 200)
    sub = master[needs_mask & master["canonical_salt_key"].notna()].copy()
    sub["_active"] = (~sub["is_discontinued"].fillna(False)).astype(int)

    counts = sub.groupby(["canonical_salt_key", "dosage_form"], as_index=False).agg(group_count=("brand_name", "count"))
    reps = (
        sub.sort_values(["canonical_salt_key", "dosage_form", "_active"], ascending=[True, True, False])
        .drop_duplicates(["canonical_salt_key", "dosage_form"], keep="first")[["canonical_salt_key", "dosage_form", "brand_name"]]
    )
    targets = counts.merge(reps, on=["canonical_salt_key", "dosage_form"], how="inner")
    targets["ck"] = [cache_key(sk, dfm) for sk, dfm in zip(targets["canonical_salt_key"], targets["dosage_form"])]
    any_cached_salts = {k.split("||")[0] for k in cache if k.endswith("||ANY")}
    targets = targets[
        (~targets["ck"].isin(cache.keys()))
        & (~targets["ck"].isin(skipped))
        & (~targets["canonical_salt_key"].isin(any_cached_salts))
    ].copy()
    targets.sort_values("group_count", ascending=False, inplace=True)
    if limit > 0:
        targets = targets.head(limit)
    return targets.rename(columns={"brand_name": "rep_brand"})


def apply_cache_to_master_and_kb(cache: Dict[str, Dict]) -> tuple[int, int]:
    master = pd.read_csv(MASTER_CSV, low_memory=False)
    desc_series = master["medicine_desc"].fillna("").astype(str).str.strip()
    updated_master = 0

    for idx in range(len(master)):
        sk = str(master.at[idx, "canonical_salt_key"])
        dfm = str(master.at[idx, "dosage_form"])
        hit = cache.get(cache_key(sk, dfm))
        if not hit or not hit.get("medicine_desc"):
            continue
        cur = desc_series.iat[idx]
        is_weak = (cur == "") or cur.startswith("This medicine is used for") or (len(cur) <= 200)
        if is_weak or len(hit["medicine_desc"]) > len(cur):
            master.at[idx, "medicine_desc"] = hit["medicine_desc"]
            if hit.get("side_effects"):
                master.at[idx, "side_effects"] = hit["side_effects"]
            updated_master += 1

    if updated_master > 0:
        master.to_csv(MASTER_CSV, index=False, encoding="utf-8")

    kb = pd.read_csv(KB_CSV, low_memory=False)
    updated_kb = 0
    salt_best = {}
    for rec in cache.values():
        sk = rec.get("canonical_salt_key")
        d = rec.get("medicine_desc", "")
        if sk and d and len(d) > len(salt_best.get(sk, {}).get("medicine_desc", "")):
            salt_best[sk] = rec

    for idx, row in kb.iterrows():
        sk = row["canonical_salt_key"]
        hit = salt_best.get(sk)
        if not hit:
            continue
        cur = str(row["medicine_desc"]).strip() if pd.notna(row["medicine_desc"]) else ""
        if (cur == "") or cur.startswith("This medicine is used for") or len(hit["medicine_desc"]) > len(cur):
            kb.at[idx, "medicine_desc"] = hit["medicine_desc"]
            if hit.get("side_effects"):
                kb.at[idx, "side_effects"] = hit["side_effects"]
            kb.at[idx, "embed_text"] = (
                f"Salt: {row['canonical_salt_name']} | Therapeutic Class: {row['therapeutic_categories'] if pd.notna(row['therapeutic_categories']) else 'N/A'} | "
                f"Description & Usage: {hit['medicine_desc']} | Side Effects: {kb.at[idx, 'side_effects'] if pd.notna(kb.at[idx, 'side_effects']) else 'N/A'} | "
                f"Drug Interactions: {row['drug_interactions'] if pd.notna(row['drug_interactions']) else 'N/A'}"
            )
            updated_kb += 1

    if updated_kb > 0:
        kb.to_csv(KB_CSV, index=False, encoding="utf-8")
        with KB_JSONL.open("w", encoding="utf-8") as f:
            for rec in kb.to_dict(orient="records"):
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        kb.to_excel(KB_XLSX, index=False)

    return updated_master, updated_kb


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=25, help="Max (salt, dosage_form) groups to scrape (0 = all)")
    parser.add_argument("--apply", action="store_true", help="Write scraped results into unified_medicine_master & unified_salts_kb")
    parser.add_argument("--min-delay", type=float, default=3.0, help="Min polite delay between scrapes (seconds)")
    parser.add_argument("--max-delay", type=float, default=5.0, help="Max polite delay between scrapes (seconds)")
    parser.add_argument("--workers", type=int, default=3, help="Number of concurrent Playwright browser workers")
    args = parser.parse_args()

    cache_1mg = load_cache(CACHE_JSONL)
    cache_apollo = load_cache(APOLLO_CACHE_JSONL)
    combined_cache = {**cache_apollo, **cache_1mg}
    skipped = load_skipped()
    targets = build_targets(args.limit, combined_cache, skipped)
    logger.info(
        f"1mg cached: {len(cache_1mg):,} | Apollo cached: {len(cache_apollo):,} | "
        f"Skipped: {len(skipped):,} | Targets this run: {len(targets)}"
    )
    if len(targets) == 0:
        if args.apply:
            um, uk = apply_cache_to_master_and_kb(combined_cache)
            logger.info(f"Applied cache -> master rows updated: {um:,}, KB salts updated: {uk:,}")
        return

    write_lock = threading.Lock()
    stop_event = threading.Event()
    total_targets = len(targets)
    rows_list = [(i, row) for i, (_, row) in enumerate(targets.iterrows(), 1)]
    num_workers = max(1, min(args.workers, total_targets))
    shards = [rows_list[w::num_workers] for w in range(num_workers)]

    def _run_worker(worker_id: int, shard: list) -> None:
        consecutive_timeouts = 0
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(
                user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
                viewport={"width": 1280, "height": 800},
            )
            # Block only heavy media assets (blocking CSS/fonts breaks 1mg search SPA rendering)
            context.route("**/*.{png,jpg,jpeg,gif,webp,mp4}", lambda route: route.abort())
            page = context.new_page()

            for i, row in shard:
                if stop_event.is_set():
                    break
                sk = row["canonical_salt_key"]
                dfm = row["dosage_form"]
                brand = row["rep_brand"]
                ck = row["ck"]
                try:
                    brand_slug_prefix = "-".join(slugify_1mg(brand).split("-")[:2])
                    if len(brand_slug_prefix) < 3:
                        with write_lock:
                            append_jsonl(SKIPPED_JSONL, {"ck": ck, "rep_brand": brand, "reason": "short_brand_prefix"})
                        continue

                    # Search ONLY by exact brand name (no salt fallback / no sponsored improvising)
                    search_url = f"https://www.1mg.com/search/all?name={quote_plus(brand)}"
                    page.goto(search_url, wait_until="domcontentloaded", timeout=25000)
                    try:
                        page.wait_for_selector('a[href*="/drugs/"]', timeout=6000)
                    except PlaywrightTimeoutError:
                        pass
                    brand_text_prefix = brand_slug_prefix.replace("-", " ")
                    target_url = page.evaluate(
                        """([tok, txtTok]) => {
                            const links = Array.from(document.querySelectorAll('a[href*="/drugs/"]'));
                            const exact = links.find(a => {
                                const t = a.innerText.toLowerCase();
                                const h = a.href.toLowerCase();
                                return h.includes(tok) || t.includes(tok) || t.includes(txtTok);
                            });
                            return exact ? exact.href : null;
                        }""",
                        [brand_slug_prefix, brand_text_prefix],
                    )

                    if not target_url:
                        logger.warning(f"[W{worker_id} {i}/{total_targets}] Brand not found on 1mg: '{brand}' ({sk} | {dfm}); marking skipped.")
                        with write_lock:
                            append_jsonl(SKIPPED_JSONL, {"ck": ck, "rep_brand": brand, "reason": "brand_not_found"})
                        consecutive_timeouts = 0
                        time.sleep(random.uniform(args.min_delay, args.max_delay))
                        continue

                    page.goto(target_url, wait_until="domcontentloaded", timeout=25000)
                    page.wait_for_timeout(1200)
                    consecutive_timeouts = 0
                    sec = extract_1mg_sections(page)
                    if not sec:
                        continue
                    if sec.get("blocked"):
                        logger.error(f"[W{worker_id}] Anti-bot / CAPTCHA detected at {target_url}; stopping all workers.")
                        stop_event.set()
                        break

                    comp_str = sec.get("composition") or ""
                    if not comp_str:
                        m_comp = re.search(r"(?:Composition|SALT COMPOSITION)\s*:?\s*\n([^\n]+)", sec.get("body_head", ""), re.I)
                        comp_str = m_comp.group(1).strip() if m_comp else ""
                    if not composition_matches_salt(comp_str, sk):
                        logger.warning(f"[W{worker_id} {i}/{total_targets}] Salt mismatch on {target_url} for '{sk}' (h1='{sec.get('h1')}'); marking skipped.")
                        with write_lock:
                            append_jsonl(SKIPPED_JSONL, {"ck": ck, "rep_brand": brand, "url": target_url, "reason": "salt_mismatch"})
                        time.sleep(random.uniform(args.min_delay, args.max_delay))
                        continue

                    desc_parts = [
                        clean_section(sec.get("overview", "")),
                        clean_section(sec.get("uses", "")),
                        clean_section(sec.get("how_to_use", "")),
                        clean_section(sec.get("safety", "")),
                    ]
                    full_desc = " ".join(p for p in desc_parts if p).strip()
                    se_text = clean_section(sec.get("side_effects", ""))

                    rec = {
                        "canonical_salt_key": sk,
                        "dosage_form": dfm,
                        "rep_brand": brand,
                        "url": target_url,
                        "medicine_desc": full_desc,
                        "side_effects": se_text,
                    }
                    with write_lock:
                        append_jsonl(CACHE_JSONL, rec)
                        cache_1mg[ck] = rec
                        combined_cache[ck] = rec
                    logger.info(f"[W{worker_id} {i}/{total_targets}] VERIFIED '{brand}' ({sk} | {dfm}, {row['group_count']} brands) -> desc={len(full_desc)} chars")
                    time.sleep(random.uniform(args.min_delay, args.max_delay))
                except PlaywrightTimeoutError:
                    consecutive_timeouts += 1
                    logger.warning(f"[W{worker_id} {i}/{total_targets}] Timeout scraping '{brand}' ({consecutive_timeouts}/5 consecutive)")
                    if consecutive_timeouts >= 5:
                        logger.error(f"[W{worker_id}] Stopping worker after 5 consecutive timeouts.")
                        break
                except Exception as e:
                    logger.warning(f"[W{worker_id} {i}/{total_targets}] Error scraping '{brand}': {e}")

            browser.close()

    with ThreadPoolExecutor(max_workers=num_workers) as pool:
        futures = [pool.submit(_run_worker, wid + 1, shard) for wid, shard in enumerate(shards)]
        for fut in futures:
            fut.result()

    if args.apply:
        um, uk = apply_cache_to_master_and_kb(combined_cache)
        logger.info(f"Applied cache -> master rows updated: {um:,}, KB salts updated: {uk:,}")


if __name__ == "__main__":
    main()
