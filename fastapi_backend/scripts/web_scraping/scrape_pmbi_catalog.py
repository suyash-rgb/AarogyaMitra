import re
import logging
from pathlib import Path
from typing import Dict, List

import pandas as pd
from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeoutError

# ==============================================================================
# PMBI (Pharmaceuticals & Medical Devices Bureau of India) Catalog Scraper 
# ==============================================================================

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger(__name__)

# Resolve BACKEND_DIR cleanly whether run from scripts/ or scripts/web_scraping/
_current = Path(__file__).resolve().parent
BACKEND_DIR = _current.parent.parent if _current.name == "web_scraping" else _current.parent
OUT_DIR = BACKEND_DIR / "datasets" / "new_medicine_pipeline"
OUT_CSV = OUT_DIR / "pmbi_drug_code_wise_catalog.csv"

PMBI_SORTING_URL = "https://pmbi.co.in/SortingView.aspx"


def extract_rows_from_page(page) -> List[Dict]:
    """
    Runs inside the browser DOM to locate the actual results table (ignoring
    outer layout/form tables), dynamically detects column indices from headers,
    and extracts all product rows.
    """
    result = page.evaluate(
        """() => {
            const tables = Array.from(document.querySelectorAll('table'));
            let bestTable = null;
            let bestRowCount = 0;

            for (const table of tables) {
                // Skip outer layout tables that wrap another table
                if (table.querySelector('table')) continue;

                const text = table.innerText.toLowerCase();
                const hasProductHeaders =
                    (text.includes('drug code') || text.includes('code')) &&
                    (text.includes('generic') || text.includes('product') || text.includes('mrp'));

                const rows = Array.from(table.querySelectorAll('tr'));
                if (hasProductHeaders && rows.length > bestRowCount) {
                    bestTable = table;
                    bestRowCount = rows.length;
                }
            }

            if (!bestTable) return { headers: [], rows: [] };

            const trs = Array.from(bestTable.querySelectorAll('tr'));
            let headers = [];
            const dataRows = [];

            for (const tr of trs) {
                const ths = Array.from(tr.querySelectorAll('th')).map(c => c.innerText.trim());
                if (ths.length >= 3 && headers.length === 0) {
                    headers = ths;
                    continue;
                }
                const tds = Array.from(tr.querySelectorAll('td')).map(c => c.innerText.trim());
                if (tds.length >= 3) {
                    // Some ASP.NET tables put headers in the first <tr> as <td>
                    const joined = tds.join(' ').toLowerCase();
                    if (headers.length === 0 && joined.includes('drug code') && joined.includes('mrp')) {
                        headers = tds;
                        continue;
                    }
                    dataRows.push(tds);
                }
            }

            return { headers, rows: dataRows };
        }"""
    )

    headers = [h.lower() for h in result.get("headers", [])]
    raw_rows = result.get("rows", [])
    if not raw_rows:
        return []

    # Dynamically map column indices from headers (with sensible fallbacks)
    def find_col(keywords: List[str], default_idx: int) -> int:
        for idx, h in enumerate(headers):
            if any(k in h for k in keywords):
                return idx
        return default_idx

    has_sr_no = (
        (len(headers) >= 5 and any(k in headers[0] for k in ["sr", "s.no", "sl"]))
        or (not headers and len(raw_rows[0]) >= 6)
    )
    offset = 1 if has_sr_no else 0

    col_code = find_col(["drug code", "code"], offset)
    col_name = find_col(["generic", "product name", "medicine"], offset + 1)
    col_unit = find_col(["unit", "pack", "size"], offset + 2)
    col_mrp = find_col(["mrp", "price", "rate"], offset + 3)
    col_group = find_col(["group", "category", "therapeutic"], offset + 4 if len(raw_rows[0]) > offset + 4 else -1)

    records: List[Dict] = []
    for cols in raw_rows:
        if len(cols) <= max(col_code, col_name, col_unit, col_mrp):
            continue

        # Skip pagination footer rows or repeated headers
        first_cell = cols[0].lower()
        if "drug code" in cols[col_code].lower() or first_cell.startswith("page") or cols[col_code].strip() == "...":
            continue

        drug_code = cols[col_code].strip()
        generic_name = re.sub(r"\s+", " ", cols[col_name]).strip()
        unit_size = re.sub(r"\s+", " ", cols[col_unit]).strip()
        mrp_raw = re.sub(r"[^\d.]", "", cols[col_mrp])

        if not drug_code or not generic_name:
            continue

        try:
            mrp = float(mrp_raw) if mrp_raw else 0.0
        except ValueError:
            mrp = 0.0

        rec = {
            "drug_code": drug_code,
            "generic_name": generic_name,
            "unit_size": unit_size,
            "mrp": mrp,
        }
        if col_group != -1 and col_group < len(cols):
            rec["group_name"] = re.sub(r"\s+", " ", cols[col_group]).strip()

        records.append(rec)

    return records


def scrape_pmbi_catalog():
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    all_records: Dict[str, Dict] = {}

    with sync_playwright() as p:
        logger.info("Launching headless Chromium...")
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            )
        )
        page = context.new_page()

        try:
            logger.info(f"Opening {PMBI_SORTING_URL}...")
            page.goto(PMBI_SORTING_URL, wait_until="networkidle", timeout=60000)

            # 1. Select 'Drug Code wise' from the dropdown
            dropdown = page.locator("select").filter(has_text="Drug Code wise").first
            dropdown.wait_for(state="visible", timeout=20000)
            logger.info("Selecting 'Drug Code wise'...")
            dropdown.select_option(label="Drug Code wise")

            # 2. Click the Search button and wait for the ASP.NET postback to finish
            search_btn = page.locator("input[type='submit'][value*='Search' i], input[name*='btnSearch' i]").first
            if search_btn.count() > 0 and search_btn.is_visible():
                logger.info("Clicking Search button and waiting for postback...")
                try:
                    with page.expect_navigation(wait_until="networkidle", timeout=45000):
                        search_btn.click()
                except PlaywrightTimeoutError:
                    # Fallback if the site uses an AJAX UpdatePanel instead of full navigation
                    page.wait_for_load_state("networkidle", timeout=45000)

            # 3. Wait specifically for the RESULTS table (must contain 'MRP' and at least 5 rows)
            logger.info("Waiting for product results table to render...")
            page.wait_for_function(
                """() => {
                    const tables = Array.from(document.querySelectorAll('table'));
                    return tables.some(t =>
                        !t.querySelector('table') &&
                        t.innerText.toLowerCase().includes('mrp') &&
                        t.querySelectorAll('tr').length >= 5
                    );
                }""",
                timeout=60000,
            )
            page.wait_for_timeout(1000)

            # 4. Extract all rows from the current page (and paginate if ASP.NET GridView splits pages)
            page_num = 1
            while True:
                rows = extract_rows_from_page(page)
                for rec in rows:
                    all_records[rec["drug_code"]] = rec

                logger.info(f"Page {page_num}: parsed {len(rows)} rows (Total unique: {len(all_records)})")

                # Check if there is a next pagination link (e.g., Page$2, Page$3...)
                next_page_num = page_num + 1
                next_link = page.locator(f"a[href*='Page${next_page_num}']").first
                if next_link.count() == 0:
                    ellipsis_links = page.locator("a:text-is('...')")
                    if ellipsis_links.count() > 0 and page_num % 10 == 0:
                        ellipsis_links.last.click()
                        page.wait_for_load_state("networkidle")
                        page.wait_for_timeout(1000)
                        page_num += 1
                        continue
                    break

                next_link.click()
                page.wait_for_load_state("networkidle")
                page.wait_for_timeout(1000)
                page_num += 1

        except PlaywrightTimeoutError as exc:
            logger.error(f"Timed out waiting for PMBI table to load: {exc}")
            (OUT_DIR / "pmbi_debug.html").write_text(page.content(), encoding="utf-8")
            page.screenshot(path=str(OUT_DIR / "pmbi_debug.png"), full_page=True)
            logger.info("Saved pmbi_debug.html and pmbi_debug.png for inspection.")
            return
        except Exception as exc:
            logger.error(f"Unexpected error during Playwright scrape: {exc}")
            return
        finally:
            browser.close()

    if not all_records:
        logger.warning("0 records extracted.")
        return

    # Sort strictly by numeric Drug Code where possible
    df = pd.DataFrame(list(all_records.values()))
    df["_sort_num"] = pd.to_numeric(df["drug_code"], errors="coerce")
    df.sort_values(by=["_sort_num", "drug_code"], ascending=[True, True], inplace=True)
    df.drop(columns=["_sort_num"], inplace=True)

    df.to_csv(OUT_CSV, index=False, encoding="utf-8")
    logger.info(f"SUCCESS! Exported {len(df)} unique generic medicines to:\n{OUT_CSV}")


if __name__ == "__main__":
    scrape_pmbi_catalog()