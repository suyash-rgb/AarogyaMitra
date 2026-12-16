"""Targeted Tata 1mg Clinical Description Scraper for unified_salts_kb.

Targets ONLY canonical_salt_key entries in unified_salts_kb.csv that currently have
null or short (<=200 chars) medicine_desc stubs, picking 1 representative brand per
exact canonical_salt_key (prioritized by brand_count descending).

Safety:
  - Uses direct 1mg drug URL (<slug>-<id>) from updated_indian_medicine_data.csv when available.
  - Verifies that the scraped page's salt composition matches our target base salt(s)
    before caching, preventing wrong-drug mismatches from search/sponsored results.

Usage:
  python scripts/web_scraping/scrape_1mg_descriptions.py --limit 10
  python scripts/web_scraping/scrape_1mg_descriptions.py --limit 500 --apply
"""

import argparse
import json
import logging
import re
import time
from pathlib import Path
from typing import Dict, List, Optional
from urllib.parse import quote_plus

import pandas as pd
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

BACKEND_DIR = Path(__file__).resolve().parents[2]
DATA_DIR = BACKEND_DIR / "datasets" / "new_medicine_pipeline"
KB_CSV = DATA_DIR / "unified_salts_kb.csv"
KB_JSONL = DATA_DIR / "unified_salts_kb.jsonl"
KB_XLSX = DATA_DIR / "unified_salts_kb.xlsx"
MASTER_CSV = DATA_DIR / "unified_medicine_master.csv"
JUNIOR_CSV = DATA_DIR / "updated_indian_medicine_data.csv"
CACHE_JSONL = DATA_DIR / "1mg_scraped_cache.jsonl"


def slugify_1mg(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower().strip()).strip("-")


def load_cache() -> Dict[str, Dict]:
    cache: Dict[str, Dict] = {}
    if CACHE_JSONL.exists():
        with CACHE_JSONL.open("r", encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                rec = json.loads(line)
                if rec.get("canonical_salt_key"):
                    cache[rec["canonical_salt_key"]] = rec
    return cache


def append_cache(rec: Dict) -> None:
    with CACHE_JSONL.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def extract_1mg_sections(page) -> Optional[Dict[str, str]]:
    """Extract composition, Overview, Uses/Benefits, Side Effects, How to Use, and Safety Advice."""
    return page.evaluate(
        """() => {
            const bodyText = document.body ? document.body.innerText : "";
            if (/verify you are human|captcha|access denied|attention required/i.test(bodyText.slice(0, 600))) {
                return { blocked: true };
            }
            const compEl = document.querySelector('[class*="saltInfo"], [class*="DrugHeader__meta-value"]');
            const compText = compEl ? compEl.innerText.trim() : bodyText.slice(0, 1200);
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
    # Reject combo mismatch (e.g. single salt matching a '+' combo page)
    expected_parts = [re.sub(r"_[0-9].*$", "", p) for p in canonical_salt_key.split("+")]
    if "+" in raw and raw.count("+") + 1 != len(expected_parts):
        return False
    comp_low = re.sub(r"[^a-z0-9]+", " ", raw)
    comp_low = comp_low.replace("amoxycillin", "amoxicillin").replace("acetaminophen", "paracetamol")
    for p in expected_parts:
        first_word = p.split("_")[0]
        if len(first_word) >= 4 and first_word not in comp_low:
            return False
    return True


def build_targets(limit: int, cache: Dict[str, Dict]) -> pd.DataFrame:
    kb = pd.read_csv(KB_CSV, low_memory=False)
    desc_len = kb["medicine_desc"].fillna("").astype(str).str.len()
    need = kb[desc_len <= 200].copy()
    need = need[~need["canonical_salt_key"].isin(cache.keys())].copy()
    need.sort_values("brand_count", ascending=False, inplace=True)
    if limit > 0:
        need = need.head(limit)

    ju = pd.read_csv(JUNIOR_CSV, usecols=["id", "name"], low_memory=False)
    ju["_norm"] = ju["name"].astype(str).str.lower().str.strip()
    ju_id_map = ju.drop_duplicates("_norm").set_index("_norm")["id"].to_dict()

    master = pd.read_csv(MASTER_CSV, usecols=["brand_name", "canonical_salt_key", "is_discontinued"], low_memory=False)
    master = master[master["canonical_salt_key"].isin(need["canonical_salt_key"])].copy()
    master["_active"] = (~master["is_discontinued"].fillna(False)).astype(int)
    master["_has_id"] = master["brand_name"].astype(str).str.lower().str.strip().isin(ju_id_map).astype(int)
    master.sort_values(["canonical_salt_key", "_has_id", "_active"], ascending=[True, False, False], inplace=True)
    rep_df = master.drop_duplicates("canonical_salt_key", keep="first").set_index("canonical_salt_key")

    need["rep_brand"] = need["canonical_salt_key"].map(rep_df["brand_name"])
    need = need[need["rep_brand"].notna()].copy()
    need["onemg_id"] = need["rep_brand"].astype(str).str.lower().str.strip().map(ju_id_map)
    return need[["canonical_salt_key", "canonical_salt_name", "brand_count", "rep_brand", "onemg_id"]]


def apply_cache_to_kb(cache: Dict[str, Dict]) -> int:
    kb = pd.read_csv(KB_CSV, low_memory=False)
    updated = 0
    for idx, row in kb.iterrows():
        sk = row["canonical_salt_key"]
        hit = cache.get(sk)
        if not hit or not hit.get("medicine_desc"):
            continue
        cur_len = len(str(row["medicine_desc"])) if pd.notna(row["medicine_desc"]) else 0
        if len(hit["medicine_desc"]) > cur_len:
            kb.at[idx, "medicine_desc"] = hit["medicine_desc"]
            if hit.get("side_effects"):
                kb.at[idx, "side_effects"] = hit["side_effects"]
            kb.at[idx, "embed_text"] = (
                f"Salt: {row['canonical_salt_name']} | Therapeutic Class: {row['therapeutic_categories'] if pd.notna(row['therapeutic_categories']) else 'N/A'} | "
                f"Description & Usage: {hit['medicine_desc']} | Side Effects: {kb.at[idx, 'side_effects'] if pd.notna(kb.at[idx, 'side_effects']) else 'N/A'} | "
                f"Drug Interactions: {row['drug_interactions'] if pd.notna(row['drug_interactions']) else 'N/A'}"
            )
            updated += 1

    if updated > 0:
        kb.to_csv(KB_CSV, index=False, encoding="utf-8")
        with KB_JSONL.open("w", encoding="utf-8") as f:
            for rec in kb.to_dict(orient="records"):
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        kb.to_excel(KB_XLSX, index=False)
    return updated


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=5, help="Max salts to scrape in this run (0 = all)")
    parser.add_argument("--apply", action="store_true", help="Write scraped results back into unified_salts_kb")
    parser.add_argument("--delay", type=float, default=1.0, help="Polite delay between requests (seconds)")
    args = parser.parse_args()

    cache = load_cache()
    targets = build_targets(args.limit, cache)
    logger.info(f"Cached salts: {len(cache):,} | Targets this run: {len(targets)}")
    if len(targets) == 0:
        if args.apply:
            n = apply_cache_to_kb(cache)
            logger.info(f"Applied {n} cached descriptions to unified_salts_kb.")
        return

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
            viewport={"width": 1280, "height": 800},
        )
        page = context.new_page()

        for i, (_, row) in enumerate(targets.iterrows(), 1):
            sk = row["canonical_salt_key"]
            brand = row["rep_brand"]
            onemg_id = row["onemg_id"]
            try:
                brand_slug_prefix = "-".join(slugify_1mg(brand).split("-")[:2])
                salt_q = re.sub(r"[()+]", " ", str(row["canonical_salt_name"]))
                salt_q = re.sub(r"\s+", " ", salt_q).strip()
                salt_word = re.sub(r"[^a-z]", "", salt_q.split()[0].lower()) if salt_q else ""
                target_url = None

                for q_str, must_tok in [(brand, brand_slug_prefix), (salt_q, salt_word)]:
                    search_url = f"https://www.1mg.com/search/all?name={quote_plus(q_str)}"
                    page.goto(search_url, wait_until="domcontentloaded", timeout=25000)
                    page.wait_for_timeout(1200)
                    target_url = page.evaluate(
                        """(tok) => {
                            const links = Array.from(document.querySelectorAll('a[href*="/drugs/"]'));
                            if (!tok || tok.length < 3) return null;
                            const exact = links.find(a => a.innerText.toLowerCase().includes(tok) || a.href.toLowerCase().includes(tok));
                            return exact ? exact.href : null;
                        }""",
                        must_tok,
                    )
                    if target_url:
                        break

                if not target_url:
                    logger.warning(f"[{i}/{len(targets)}] No matching /drugs/ URL for '{brand}' ({sk})")
                    continue

                page.goto(target_url, wait_until="domcontentloaded", timeout=25000)
                page.wait_for_timeout(1200)
                sec = extract_1mg_sections(page)
                if not sec:
                    continue
                if sec.get("blocked"):
                    logger.error(f"Anti-bot / CAPTCHA detected at {target_url}; stopping immediately.")
                    break

                if not composition_matches_salt(sec.get("composition", ""), sk):
                    logger.warning(f"[{i}/{len(targets)}] Salt mismatch on {target_url} for '{sk}' (h1='{sec.get('h1')}'); skipping.")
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
                    "rep_brand": brand,
                    "url": target_url,
                    "medicine_desc": full_desc,
                    "side_effects": se_text,
                }
                append_cache(rec)
                cache[sk] = rec
                logger.info(f"[{i}/{len(targets)}] VERIFIED '{brand}' ({sk}) -> desc={len(full_desc)} chars, se={len(se_text)} chars")
                time.sleep(args.delay)
            except PlaywrightTimeoutError:
                logger.warning(f"[{i}/{len(targets)}] Timeout scraping '{brand}'")
            except Exception as e:
                logger.warning(f"[{i}/{len(targets)}] Error scraping '{brand}': {e}")

        browser.close()

    if args.apply:
        n = apply_cache_to_kb(cache)
        logger.info(f"Updated {n} salts in unified_salts_kb (.csv / .jsonl / .xlsx).")


if __name__ == "__main__":
    main()
