import html as html_lib
import logging
import re
from html.parser import HTMLParser
from typing import Any, Dict, List, Optional
import httpx

logger = logging.getLogger(__name__)

SCREENER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/json",
}


class _TableParser(HTMLParser):
    """Lightweight HTML table parser using only Python stdlib."""

    def __init__(self):
        super().__init__()
        self.tables: List[List[List[str]]] = []
        self._in_table = False
        self._in_row = False
        self._in_cell = False
        self._current_table: List[List[str]] = []
        self._current_row: List[str] = []
        self._current_cell: List[str] = []

    def handle_starttag(self, tag: str, attrs):
        if tag == "table":
            self._in_table = True
            self._current_table = []
        elif self._in_table and tag == "tr":
            self._in_row = True
            self._current_row = []
        elif self._in_row and tag in ("th", "td"):
            self._in_cell = True
            self._current_cell = []

    def handle_endtag(self, tag: str):
        if tag in ("th", "td") and self._in_cell:
            self._in_cell = False
            text = re.sub(r"\s+", " ", "".join(self._current_cell)).strip()
            self._current_row.append(text)
        elif tag == "tr" and self._in_row:
            self._in_row = False
            if self._current_row:
                self._current_table.append(self._current_row)
        elif tag == "table" and self._in_table:
            self._in_table = False
            if self._current_table:
                self.tables.append(self._current_table)

    def handle_data(self, data: str):
        if self._in_cell:
            self._current_cell.append(data)


def _strip_html(raw: str) -> str:
    text = re.sub(r"<[^>]+>", " ", raw)
    return re.sub(r"\s+", " ", text).strip()


def _extract_section_html(html: str, section_id: str) -> str:
    marker = f'id="{section_id}"'
    idx = html.find(marker)
    if idx == -1:
        return ""
    next_sec = html.find("<section", idx + len(marker))
    return html[idx:next_sec] if next_sec != -1 else html[idx : idx + 30000]


def _parse_first_table(section_html: str) -> Dict[str, Any]:
    if not section_html:
        return {}
    parser = _TableParser()
    parser.feed(section_html)
    if not parser.tables:
        return {}
    rows = parser.tables[0]
    if len(rows) < 2:
        return {}
    headers = rows[0]
    # Keep last 4 period columns for compactness
    col_indices = list(range(1, len(headers)))
    if len(col_indices) > 4:
        col_indices = col_indices[-4:]
    selected_headers = [headers[i] for i in col_indices]

    data: Dict[str, Dict[str, str]] = {}
    for row in rows[1:]:
        if not row:
            continue
        label = row[0].replace("+", "").strip()
        if not label:
            continue
        row_vals = {}
        for idx, h in zip(col_indices, selected_headers):
            if idx < len(row):
                row_vals[h] = row[idx]
        data[label] = row_vals
    return {"periods": selected_headers, "rows": data}


def fetch_screener_data(company_name: str) -> Optional[Dict[str, Any]]:
    """
    Searches Screener.in for a listed Indian company and extracts its live
    company profile, key ratios, Profit & Loss, Balance Sheet, and Shareholding.
    Returns None if not found or unreachable.
    """
    if not company_name or not company_name.strip():
        return None

    try:
        with httpx.Client(headers=SCREENER_HEADERS, timeout=8.0, follow_redirects=True) as client:
            search_resp = client.get(
                "https://www.screener.in/api/company/search/",
                params={"q": company_name.strip()},
            )
            if search_resp.status_code != 200:
                logger.warning(f"Screener search returned {search_resp.status_code}")
                return None

            results = search_resp.json()
            if not isinstance(results, list) or not results:
                logger.info(f"No Screener.in match found for: {company_name}")
                return None

            best = results[0]
            rel_url = best.get("url")
            if not rel_url:
                return None

            full_url = f"https://www.screener.in{rel_url}"
            page_resp = client.get(full_url)
            if page_resp.status_code != 200:
                logger.warning(f"Screener company page {full_url} returned {page_resp.status_code}")
                return None

            html = page_resp.text

            # About / Profile summary
            about_match = re.search(
                r'<div class="sub show-more-box about"[^>]*>(.*?)</div>',
                html,
                re.DOTALL,
            )
            about_text = _strip_html(about_match.group(1)) if about_match else ""

            # Top Ratios
            top_ratios: Dict[str, str] = {}
            ratios_ul = re.search(r'<ul id="top-ratios">(.*?)</ul>', html, re.DOTALL)
            if ratios_ul:
                for li in re.findall(r"<li[^>]*>(.*?)</li>", ratios_ul.group(1), re.DOTALL):
                    name_m = re.search(r'<span class="name"[^>]*>(.*?)</span>', li, re.DOTALL)
                    val_m = re.search(r'<span class="nowrap value"[^>]*>(.*?)</span>', li, re.DOTALL)
                    if name_m and val_m:
                        top_ratios[_strip_html(name_m.group(1))] = _strip_html(val_m.group(1))

            profit_loss = _parse_first_table(_extract_section_html(html, "profit-loss"))
            balance_sheet = _parse_first_table(_extract_section_html(html, "balance-sheet"))
            shareholding = _parse_first_table(_extract_section_html(html, "shareholding"))

            # Keep only key rows so the AI prompt remains concise and accurate
            def _pick_rows(table_dict: Dict[str, Any], keywords: List[str]) -> Dict[str, Any]:
                if not table_dict:
                    return {}
                filtered = {}
                for k, v in table_dict.get("rows", {}).items():
                    kl = k.lower()
                    if any(kw in kl for kw in keywords):
                        filtered[k] = v
                return {"periods": table_dict.get("periods", []), "rows": filtered}

            return {
                "source": "screener.in",
                "screener_name": best.get("name"),
                "screener_url": full_url,
                "about": about_text[:1200],
                "top_ratios": top_ratios,
                "profit_loss_cr": _pick_rows(profit_loss, ["sales", "revenue", "operating profit", "depreciation", "net profit", "eps"]),
                "balance_sheet_cr": _pick_rows(balance_sheet, ["equity capital", "reserves", "borrowings", "other liabilities", "total liabilities", "fixed assets", "total assets"]),
                "shareholding_pct": _pick_rows(shareholding, ["promoters", "fiis", "diis", "public"]),
            }
    except Exception as e:
        logger.warning(f"Screener.in fetch failed for {company_name}: {e}")
        return None


def fetch_web_search_context(company_name: str, user_prompt: str = "") -> List[Dict[str, str]]:
    """
    Fetches live internet search snippets (via DuckDuckGo HTML) for company profile,
    CIN, directors/promoters, and financial data when a company is not on Screener.in
    or to supplement Screener with individual promoter/director details.
    """
    if not company_name or not company_name.strip():
        return []

    queries = [
        f"{company_name.strip()} CIN directors promoters revenue profit financial India",
    ]
    if user_prompt and user_prompt.strip():
        queries.append(f"{company_name.strip()} {user_prompt.strip()}")

    results: List[Dict[str, str]] = []
    seen_snippets = set()

    try:
        with httpx.Client(headers=SCREENER_HEADERS, timeout=6.0, follow_redirects=True) as client:
            for q in queries[:2]:
                resp = client.post("https://html.duckduckgo.com/html/", data={"q": q})
                if resp.status_code != 200:
                    continue
                titles = re.findall(r'class="result__a"[^>]*>(.*?)</a>', resp.text, re.DOTALL)
                snippets = re.findall(r'class="result__snippet"[^>]*>(.*?)</a>', resp.text, re.DOTALL)
                for idx, raw_snip in enumerate(snippets[:6]):
                    snip = html_lib.unescape(_strip_html(raw_snip))
                    title = html_lib.unescape(_strip_html(titles[idx])) if idx < len(titles) else ""
                    if snip and snip not in seen_snippets:
                        seen_snippets.add(snip)
                        results.append({"title": title, "snippet": snip})
    except Exception as e:
        logger.warning(f"Web search fallback failed for {company_name}: {e}")

    return results[:10]
