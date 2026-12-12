import html as html_lib
import json
import logging
import os
import re
from html.parser import HTMLParser
from typing import Any, Dict, List, Optional
import httpx
from app.core.config import settings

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


def _normalize_company_name(company_name: str) -> str:
    """Fixes missing spaces before Pvt/Ltd/Limited (e.g. 'Sys-TekPvt.' -> 'Sys-Tek Pvt.')."""
    name = re.sub(r"([a-zA-Z0-9])(Pvt\.?|Private|Ltd\.?|Limited|LLP)\b", r"\1 \2", company_name.strip())
    return re.sub(r"\s+", " ", name).strip()


def fetch_screener_data(company_name: str) -> Optional[Dict[str, Any]]:
    """
    Searches Screener.in for a listed Indian company and extracts its live
    company profile, key ratios, Profit & Loss, Balance Sheet, and Shareholding.
    Returns None if not found or unreachable.
    """
    if not company_name or not company_name.strip():
        return None
    company_name = _normalize_company_name(company_name)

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


def fetch_web_search_context(company_name: str, user_prompt: str = "", include_financials: bool = True) -> List[Dict[str, str]]:
    """
    Fetches verified company profile, founders, promoters/directors, and financial
    summary from live web search (Serper/Tavily if configured) and Wikipedia's
    official public JSON API.
    """
    if not company_name or not company_name.strip():
        return []

    company_name = _normalize_company_name(company_name)
    results: List[Dict[str, str]] = []

    # 1. Live Google/Web Search via Serper.dev or Tavily (if API key configured)
    serper_key = (settings.SERPER_API_KEY or os.getenv("SERPER_API_KEY", "")).strip()
    tavily_key = (settings.TAVILY_API_KEY or os.getenv("TAVILY_API_KEY", "")).strip()
    # Strip legal suffixes and avoid strict quotes so 'Advanced Systek Pvt Ltd' matches 'Advanced Sys-Tek Limited'
    core_name = re.sub(r"\b(Pvt\.?|Private|Ltd\.?|Limited|LLP)\b", "", company_name, flags=re.IGNORECASE).strip()
    core_name = re.sub(r"\s+", " ", core_name) or company_name

    # Quote core_name first so Google only returns pages about this exact company (avoiding unrelated companies' directors)
    queries = [
        f'"{core_name}" promoters directors shareholding India',
    ]
    if include_financials:
        queries.append(f'"{core_name}" CIN revenue profit financial India')

    def _run_serper_query(client: httpx.Client, q: str, seen_links: set) -> int:
        added = 0
        r = client.post(
            "https://google.serper.dev/search",
            headers={"X-API-KEY": serper_key, "Content-Type": "application/json"},
            json={"q": q, "gl": "in", "num": 6},
        )
        if r.status_code == 200:
            data = r.json()
            kg = data.get("knowledgeGraph")
            if isinstance(kg, dict) and kg.get("title"):
                results.append(
                    {
                        "source": "google_kg",
                        "title": kg.get("title", ""),
                        "snippet": json.dumps(kg.get("attributes", kg.get("description", ""))),
                    }
                )
                added += 1
            ab = data.get("answerBox")
            if isinstance(ab, dict) and (ab.get("snippet") or ab.get("answer")):
                results.append(
                    {
                        "source": "google_answer",
                        "title": ab.get("title", ""),
                        "snippet": ab.get("snippet") or ab.get("answer", ""),
                    }
                )
                added += 1
            for item in data.get("organic", [])[:5]:
                link = item.get("link", "google")
                if link not in seen_links:
                    seen_links.add(link)
                    results.append(
                        {
                            "source": link,
                            "title": item.get("title", ""),
                            "snippet": item.get("snippet", ""),
                        }
                    )
                    added += 1
        else:
            logger.warning(f"Serper API returned {r.status_code}: {r.text[:200]}")
        return added

    if serper_key:
        try:
            seen_links = set()
            with httpx.Client(timeout=8.0) as client:
                for q in queries:
                    _run_serper_query(client, q, seen_links)
                # Only fall back to unquoted search if exact quoted match returned fewer than 2 items
                if len(results) < 2:
                    _run_serper_query(client, f"{core_name} promoters directors India", seen_links)
            logger.info(f"Serper returned {len(results)} search items for {company_name}")
        except Exception as e:
            logger.warning(f"Serper search failed for {company_name}: {e}")
    elif tavily_key:
        try:
            with httpx.Client(timeout=8.0) as client:
                r = client.post(
                    "https://api.tavily.com/search",
                    json={"api_key": tavily_key, "query": " ".join(queries), "max_results": 8},
                )
                if r.status_code == 200:
                    for item in r.json().get("results", [])[:8]:
                        results.append(
                            {
                                "source": item.get("url", "tavily"),
                                "title": item.get("title", ""),
                                "snippet": (item.get("content") or "")[:600],
                            }
                        )
        except Exception as e:
            logger.warning(f"Tavily search failed for {company_name}: {e}")

    # 2. Wikipedia Official API (always free, zero bot-gate)
    wiki_headers = {"User-Agent": "LoanCraftAI/1.0 (https://loancraftai.vercel.app)"}

    try:
        with httpx.Client(headers=wiki_headers, timeout=6.0, follow_redirects=True) as client:
            search_resp = client.get(
                "https://en.wikipedia.org/w/api.php",
                params={
                    "action": "query",
                    "list": "search",
                    "srsearch": f"{company_name.strip()} company",
                    "format": "json",
                    "srlimit": 2,
                },
            )
            if search_resp.status_code != 200:
                return []

            hits = search_resp.json().get("query", {}).get("search", [])
            if not hits:
                return []

            title = hits[0].get("title", "")
            if not title:
                return []

            page_resp = client.get(
                "https://en.wikipedia.org/w/api.php",
                params={
                    "action": "query",
                    "prop": "extracts|revisions",
                    "exintro": "1",
                    "explaintext": "1",
                    "rvprop": "content",
                    "rvsection": "0",
                    "redirects": "1",
                    "titles": title,
                    "format": "json",
                },
            )
            if page_resp.status_code != 200:
                return []

            pages = page_resp.json().get("query", {}).get("pages", {})
            for page in pages.values():
                extract = (page.get("extract") or "").strip()
                revs = page.get("revisions") or []
                infobox_raw = revs[0].get("*", "") if revs and isinstance(revs[0], dict) else ""
                # Extract key infobox lines (founder, key_people, founded, industry, revenue, net_income, assets)
                infobox_lines = []
                for line in infobox_raw.splitlines():
                    low = line.lower().strip()
                    if any(
                        low.startswith(f"| {k}") or low.startswith(f"|{k}")
                        for k in ("name", "founder", "key_people", "founded", "industry", "revenue", "operating_income", "net_income", "assets", "equity", "hq_location", "location_city")
                    ):
                        clean_line = re.sub(r"\[\[([^|\]]+\|)?([^\]]+)\]\]", r"\2", line)
                        clean_line = re.sub(r"\{\{[^}]*\}\}", "", clean_line)
                        clean_line = re.sub(r"<[^>]+>", " ", clean_line)
                        clean_line = re.sub(r"\s+", " ", clean_line).strip(" |")
                        if clean_line:
                            infobox_lines.append(clean_line)

                if extract or infobox_lines:
                    results.append(
                        {
                            "source": "wikipedia.org",
                            "title": title,
                            "summary": extract[:1200],
                            "infobox": infobox_lines[:15],
                        }
                    )
    except Exception as e:
        logger.warning(f"Wikipedia API lookup failed for {company_name}: {e}")

    return results
