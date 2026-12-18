"""Scrape rich medicine descriptions & side effects from Apollo Pharmacy direct URLs.

Matches weak/null rows in `unified_medicine_master.csv` against
`apollo_medicine_details.csv` by normalized brand name, verifies salt
composition, and caches results per `(canonical_salt_key, dosage_form)` group
in `datasets/new_medicine_pipeline/apollo_scraped_cache.jsonl`.
"""

from __future__ import annotations

import argparse
import json
import logging
import random
import re
import time
from pathlib import Path
from typing import Dict, Set

import httpx
import pandas as pd
from bs4 import BeautifulSoup

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("apollo_scraper")

BASE_DIR = Path(__file__).resolve().parents[2]
DATA_DIR = BASE_DIR / "datasets" / "new_medicine_pipeline"
MASTER_CSV = DATA_DIR / "unified_medicine_master.csv"
APOLLO_CSV = DATA_DIR / "apollo_medicine_details.csv"
KB_CSV = DATA_DIR / "unified_salts_kb.csv"
KB_JSONL = DATA_DIR / "unified_salts_kb.jsonl"
KB_XLSX = DATA_DIR / "unified_salts_kb.xlsx"
CACHE_1MG_JSONL = DATA_DIR / "1mg_scraped_cache.jsonl"
CACHE_APOLLO_JSONL = DATA_DIR / "apollo_scraped_cache.jsonl"
SKIPPED_APOLLO_JSONL = DATA_DIR / "apollo_skipped.jsonl"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}


def norm_brand(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(name or "").lower()).strip()


def cache_key(canonical_salt_key: str, dosage_form: str) -> str:
    return f"{canonical_salt_key}||{dosage_form}"


def load_cache(path: Path) -> Dict[str, Dict]:
    cache: Dict[str, Dict] = {}
    if not path.exists():
        return cache
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
                sk = rec.get("canonical_salt_key", "")
                dfm = rec.get("dosage_form", "Other")
                if sk:
                    cache[cache_key(sk, dfm)] = rec
            except Exception:
                continue
    return cache


def load_skipped(path: Path) -> Set[str]:
    skipped: Set[str] = set()
    if not path.exists():
        return skipped
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
                ck = rec.get("ck")
                if ck:
                    skipped.add(ck)
            except Exception:
                continue
    return skipped


def append_jsonl(path: Path, record: Dict) -> None:
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def composition_matches_salt(active_ingredient: str, canonical_salt_key: str) -> bool:
    if not active_ingredient or not canonical_salt_key:
        return False
    comp_low = re.sub(r"[^a-z0-9]+", " ", active_ingredient.lower())
    comp_low = (
        comp_low.replace("amoxycillin", "amoxicillin")
        .replace("acetaminophen", "paracetamol")
        .replace("lactic acid bacillus", "lactobacillus")
    )
    expected_parts = [re.sub(r"_[0-9].*$", "", p) for p in canonical_salt_key.split("+")]
    for p in expected_parts:
        first_word = p.split("_")[0]
        if len(first_word) >= 4 and first_word not in comp_low:
            return False
    return True


def extract_apollo_sections(html: str) -> Dict[str, str]:
    soup = BeautifulSoup(html, "html.parser")
    h1_el = soup.find("h1")
    h1 = h1_el.get_text(" ", strip=True) if h1_el else ""

    sections = {
        "h1": h1,
        "about": "",
        "uses": "",
        "directions": "",
        "how_works": "",
        "side_effects": "",
    }

    for h2 in soup.find_all("h2"):
        title = h2.get_text(" ", strip=True)
        title_low = title.lower()
        if title_low in ("about apollo pharmacy", "our categories", "browse", "our services", "policies"):
            continue
        parent_text = h2.parent.get_text(" ", strip=True) if h2.parent else ""
        if not parent_text:
            continue
        body = parent_text[len(title):].strip() if parent_text.startswith(title) else parent_text
        body = re.sub(r"\s+", " ", body).strip()
        if not body:
            continue

        if title_low.startswith("about ") and not sections["about"]:
            sections["about"] = body
        elif title_low.startswith("uses of ") and not sections["uses"]:
            sections["uses"] = body
        elif title_low.startswith("directions for use") and not sections["directions"]:
            sections["directions"] = body
        elif title_low.startswith("how ") and "works" in title_low and not sections["how_works"]:
            sections["how_works"] = body
        elif title_low.startswith("side effects of ") and not sections["side_effects"]:
            sections["side_effects"] = body

    return sections


def build_targets(
    limit: int,
    existing_cache: Dict[str, Dict],
    skipped: Set[str],
) -> pd.DataFrame:
    master = pd.read_csv(
        MASTER_CSV,
        usecols=["brand_name", "canonical_salt_key", "dosage_form", "medicine_desc", "is_discontinued"],
        low_memory=False,
    )
    desc = master["medicine_desc"].fillna("").astype(str).str.strip()
    needs_mask = (desc == "") | desc.str.startswith("This medicine is used for") | (desc.str.len() <= 200)
    sub = master[needs_mask & master["canonical_salt_key"].notna()].copy()
    sub["_active"] = (~sub["is_discontinued"].fillna(False)).astype(int)
    sub["bn"] = sub["brand_name"].map(norm_brand)

    apollo = pd.read_csv(
        APOLLO_CSV,
        usecols=["url", "drug_name", "active_ingredient"],
        low_memory=False,
    )
    apollo["bn"] = apollo["drug_name"].map(norm_brand)
    apollo = apollo.dropna(subset=["url"]).drop_duplicates("bn", keep="first")

    merged = sub.merge(apollo[["bn", "url", "active_ingredient"]], on="bn", how="inner")
    merged = merged[
        [
            composition_matches_salt(str(ai), str(sk))
            for ai, sk in zip(merged["active_ingredient"], merged["canonical_salt_key"])
        ]
    ].copy()

    counts = sub.groupby(["canonical_salt_key", "dosage_form"], as_index=False).agg(group_count=("brand_name", "count"))
    reps = (
        merged.sort_values(["canonical_salt_key", "dosage_form", "_active"], ascending=[True, True, False])
        .drop_duplicates(["canonical_salt_key", "dosage_form"], keep="first")[
            ["canonical_salt_key", "dosage_form", "brand_name", "url", "active_ingredient"]
        ]
    )
    targets = counts.merge(reps, on=["canonical_salt_key", "dosage_form"], how="inner")
    targets["ck"] = [cache_key(sk, dfm) for sk, dfm in zip(targets["canonical_salt_key"], targets["dosage_form"])]
    targets = targets[(~targets["ck"].isin(existing_cache.keys())) & (~targets["ck"].isin(skipped))].copy()
    targets.sort_values("group_count", ascending=False, inplace=True)
    if limit > 0:
        targets = targets.head(limit)
    return targets.rename(columns={"brand_name": "rep_brand"})


def apply_caches_to_master_and_kb(combined_cache: Dict[str, Dict]) -> tuple[int, int]:
    master = pd.read_csv(MASTER_CSV, low_memory=False)
    desc_series = master["medicine_desc"].fillna("").astype(str).str.strip()
    updated_master = 0

    for idx in range(len(master)):
        sk = str(master.at[idx, "canonical_salt_key"])
        dfm = str(master.at[idx, "dosage_form"])
        hit = combined_cache.get(cache_key(sk, dfm))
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
    salt_best: Dict[str, Dict] = {}
    for rec in combined_cache.values():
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
    parser.add_argument("--apply", action="store_true", help="Write cached results into unified_medicine_master & unified_salts_kb")
    parser.add_argument("--min-delay", type=float, default=1.0, help="Min polite delay between requests (seconds)")
    parser.add_argument("--max-delay", type=float, default=5.0, help="Max polite delay between requests (seconds)")
    args = parser.parse_args()

    cache_1mg = load_cache(CACHE_1MG_JSONL)
    cache_apollo = load_cache(CACHE_APOLLO_JSONL)
    combined_cache = {**cache_1mg, **cache_apollo}
    skipped = load_skipped(SKIPPED_APOLLO_JSONL)

    targets = build_targets(args.limit, combined_cache, skipped)
    logger.info(
        f"1mg cached: {len(cache_1mg):,} | Apollo cached: {len(cache_apollo):,} | "
        f"Apollo skipped: {len(skipped):,} | Targets this run: {len(targets)}"
    )

    if len(targets) == 0:
        if args.apply:
            um, uk = apply_caches_to_master_and_kb(combined_cache)
            logger.info(f"Applied caches -> master rows updated: {um:,}, KB salts updated: {uk:,}")
        return

    consecutive_errors = 0
    saved_count = 0

    with httpx.Client(headers=HEADERS, follow_redirects=True, timeout=20.0) as client:
        for i, (_, row) in enumerate(targets.iterrows(), 1):
            sk = row["canonical_salt_key"]
            dfm = row["dosage_form"]
            brand = row["rep_brand"]
            url = row["url"]
            ck = row["ck"]

            try:
                resp = client.get(url)
                if resp.status_code in (403, 429):
                    logger.error(f"HTTP {resp.status_code} rate-limit/block at {url}; stopping immediately.")
                    break
                if resp.status_code == 404:
                    logger.warning(f"[{i}/{len(targets)}] 404 Not Found: {url}; marking skipped.")
                    append_jsonl(SKIPPED_APOLLO_JSONL, {"ck": ck, "rep_brand": brand, "url": url, "reason": "http_404"})
                    consecutive_errors = 0
                    time.sleep(random.uniform(args.min_delay, args.max_delay))
                    continue
                resp.raise_for_status()
                consecutive_errors = 0

                sec = extract_apollo_sections(resp.text)
                desc_parts = [sec["about"], sec["uses"], sec["directions"], sec["how_works"]]
                full_desc = " ".join(p for p in desc_parts if p).strip()
                se_text = sec["side_effects"]

                if not full_desc or len(full_desc) < 80:
                    logger.warning(f"[{i}/{len(targets)}] Thin/empty sections at {url}; marking skipped.")
                    append_jsonl(SKIPPED_APOLLO_JSONL, {"ck": ck, "rep_brand": brand, "url": url, "reason": "no_sections"})
                    time.sleep(random.uniform(args.min_delay, args.max_delay))
                    continue

                rec = {
                    "canonical_salt_key": sk,
                    "dosage_form": dfm,
                    "rep_brand": brand,
                    "source_url": url,
                    "source": "apollopharmacy",
                    "medicine_desc": full_desc,
                    "side_effects": se_text,
                }
                append_jsonl(CACHE_APOLLO_JSONL, rec)
                cache_apollo[ck] = rec
                combined_cache[ck] = rec
                saved_count += 1
                logger.info(
                    f"[{i}/{len(targets)}] Saved ({row['group_count']} rows): '{brand}' -> "
                    f"desc={len(full_desc)} chars, se={len(se_text)} chars"
                )
            except Exception as e:
                consecutive_errors += 1
                logger.warning(f"[{i}/{len(targets)}] Error fetching {url}: {e}")
                if consecutive_errors >= 5:
                    logger.error("5 consecutive network/HTTP errors; stopping early to avoid hang.")
                    break

            time.sleep(random.uniform(args.min_delay, args.max_delay))

    logger.info(f"Apollo run finished: saved {saved_count} new groups.")
    if args.apply:
        um, uk = apply_caches_to_master_and_kb(combined_cache)
        logger.info(f"Applied caches -> master rows updated: {um:,}, KB salts updated: {uk:,}")


if __name__ == "__main__":
    main()
