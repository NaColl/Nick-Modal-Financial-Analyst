"""
SEC EDGAR Data Module

Handles all interactions with SEC EDGAR:
1. RSS feed polling for new 8-K filings
2. Full filing text retrieval
3. XBRL structured financial data extraction
4. Filing type classification (Item 2.02, etc.)

All endpoints are free, no API key required.
Rate limit: 10 requests/second (SEC fair use policy).
Must include User-Agent header with contact info.

Key EDGAR APIs used:
- RSS Feed: https://efts.sec.gov/LATEST/search-index?q=...
- Filing Search: https://efts.sec.gov/LATEST/search-index?...
- Company Facts (XBRL): https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json
- Submissions: https://data.sec.gov/submissions/CIK{cik}.json
"""

import httpx
import asyncio
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from typing import Optional
from dataclasses import dataclass, field


# SEC requires a descriptive User-Agent
SEC_HEADERS = {
    "User-Agent": "AlphaEngine/1.0 research@example.com",
    "Accept-Encoding": "gzip, deflate",
}

# Rate limiting: SEC allows 10 req/sec
RATE_LIMIT_DELAY = 0.12  # seconds between requests


@dataclass
class Filing:
    """Represents a single SEC filing."""
    cik: str
    company_name: str
    ticker: Optional[str]  # Resolved from SP500Lookup
    form_type: str  # e.g., "8-K", "10-Q"
    filed_date: str  # YYYY-MM-DD
    accession_number: str  # e.g., "0000320193-24-000081"
    filing_url: str  # URL to the filing index page
    items: list[str] = field(default_factory=list)  # 8-K items, e.g., ["2.02", "9.01"]
    full_text: Optional[str] = None
    xbrl_data: Optional[dict] = None


@dataclass
class FilingBatch:
    """A batch of new filings from a polling cycle."""
    timestamp: str
    filings: list[Filing]
    total_found: int
    sp500_filtered: int


async def _rate_limited_get(client: httpx.AsyncClient, url: str, **kwargs) -> httpx.Response:
    """Make a rate-limited GET request to SEC."""
    await asyncio.sleep(RATE_LIMIT_DELAY)
    return await client.get(url, headers=SEC_HEADERS, timeout=30, **kwargs)


async def poll_recent_8k_filings(
    minutes_back: int = 10,
) -> list[dict]:
    """
    Poll EDGAR full-text search for 8-K filings filed recently.

    Uses the EFTS (EDGAR Full-Text Search) API which is the fastest
    way to find new filings. Returns basic filing metadata.

    Args:
        minutes_back: How many minutes back to look (default 10 for overlap safety)

    Returns:
        List of filing metadata dicts from EDGAR search
    """
    # EFTS search endpoint — free, no key needed
    base_url = "https://efts.sec.gov/LATEST/search-index"

    # Calculate date range
    now = datetime.now(timezone.utc)
    start = now - timedelta(minutes=minutes_back)

    # Format dates for EDGAR: YYYY-MM-DD
    date_from = start.strftime("%Y-%m-%d")
    date_to = now.strftime("%Y-%m-%d")

    params = {
        "q": '"Item 2.02"',  # Results of Operations and Financial Condition
        "dateRange": "custom",
        "startdt": date_from,
        "enddt": date_to,
        "forms": "8-K",
        "_source": "file_date,period_of_report,file_num,film_num,entity_name,file_type,file_description",
    }

    async with httpx.AsyncClient() as client:
        resp = await _rate_limited_get(client, base_url, params=params)
        resp.raise_for_status()
        data = resp.json()

    return data.get("hits", {}).get("hits", [])


async def fetch_recent_filings_rss(form_type: str = "8-K", count: int = 40) -> list[dict]:
    """
    Fetch recent filings from EDGAR RSS feed.

    This is an alternative/complement to EFTS search. The RSS feed
    provides the most recent filings across all companies.

    Args:
        form_type: Filing type to filter for
        count: Number of recent filings to fetch

    Returns:
        List of parsed filing entries
    """
    url = f"https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type={form_type}&dateb=&owner=include&count={count}&search_text=&start=0&output=atom"

    async with httpx.AsyncClient() as client:
        resp = await _rate_limited_get(client, url)
        resp.raise_for_status()

    # Parse Atom XML feed
    root = ET.fromstring(resp.text)
    ns = {"atom": "http://www.w3.org/2005/Atom"}

    entries = []
    for entry in root.findall("atom:entry", ns):
        title = entry.find("atom:title", ns)
        link = entry.find("atom:link", ns)
        summary = entry.find("atom:summary", ns)
        updated = entry.find("atom:updated", ns)

        if title is not None:
            # Parse CIK from title: "8-K - Company Name (0001234567) (Filer)"
            title_text = title.text or ""
            cik_match = re.search(r'\((\d{10})\)', title_text)
            company_match = re.search(r'8-K\s*-\s*(.+?)\s*\(', title_text)

            entries.append({
                "title": title_text,
                "link": link.get("href") if link is not None else None,
                "summary": summary.text if summary is not None else None,
                "updated": updated.text if updated is not None else None,
                "cik": cik_match.group(1) if cik_match else None,
                "company_name": company_match.group(1).strip() if company_match else None,
            })

    return entries


async def get_company_filings(cik: str, form_type: str = "8-K") -> list[dict]:
    """
    Get recent filings for a specific company using the submissions API.

    Args:
        cik: Zero-padded 10-digit CIK
        form_type: Filter by form type

    Returns:
        List of recent filing metadata
    """
    url = f"https://data.sec.gov/submissions/CIK{cik}.json"

    async with httpx.AsyncClient() as client:
        resp = await _rate_limited_get(client, url)
        resp.raise_for_status()
        data = resp.json()

    recent = data.get("filings", {}).get("recent", {})
    forms = recent.get("form", [])
    dates = recent.get("filingDate", [])
    accessions = recent.get("accessionNumber", [])
    primary_docs = recent.get("primaryDocument", [])

    filings = []
    for i, form in enumerate(forms):
        if form == form_type:
            acc = accessions[i].replace("-", "")
            filings.append({
                "form": form,
                "date": dates[i],
                "accession": accessions[i],
                "primary_doc": primary_docs[i],
                "url": f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc}/{primary_docs[i]}",
                "index_url": f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc}/",
            })

    return filings


async def fetch_filing_text(filing_url: str, max_chars: int = 50000) -> str:
    """
    Fetch the full text of a filing document.

    Args:
        filing_url: Direct URL to the filing document (HTML or TXT)
        max_chars: Maximum characters to return (filings can be huge)

    Returns:
        Plain text content of the filing, truncated if necessary
    """
    async with httpx.AsyncClient() as client:
        resp = await _rate_limited_get(client, filing_url)
        resp.raise_for_status()

    text = resp.text

    # Strip HTML tags for cleaner text (basic approach)
    text = re.sub(r'<style[^>]*>.*?</style>', '', text, flags=re.DOTALL)
    text = re.sub(r'<script[^>]*>.*?</script>', '', text, flags=re.DOTALL)
    text = re.sub(r'<[^>]+>', ' ', text)
    text = re.sub(r'&nbsp;', ' ', text)
    text = re.sub(r'&amp;', '&', text)
    text = re.sub(r'&lt;', '<', text)
    text = re.sub(r'&gt;', '>', text)
    text = re.sub(r'\s+', ' ', text).strip()

    if len(text) > max_chars:
        text = text[:max_chars] + "\n\n[TRUNCATED — filing exceeds size limit]"

    return text


async def get_xbrl_financials(cik: str) -> dict:
    """
    Fetch structured financial data from the XBRL companion API.

    This API provides machine-readable financial facts (revenue, net income,
    EPS, etc.) extracted from filed XBRL documents. Far more reliable than
    parsing text.

    Args:
        cik: Zero-padded 10-digit CIK

    Returns:
        Dict of financial metrics with their most recent values
    """
    url = f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"

    async with httpx.AsyncClient() as client:
        resp = await _rate_limited_get(client, url)
        resp.raise_for_status()
        data = resp.json()

    # Extract key financial metrics
    facts = data.get("facts", {})
    us_gaap = facts.get("us-gaap", {})

    # Key metrics we care about for earnings analysis
    target_metrics = {
        "Revenues": "revenue",
        "RevenueFromContractWithCustomerExcludingAssessedTax": "revenue",
        "NetIncomeLoss": "net_income",
        "EarningsPerShareDiluted": "eps_diluted",
        "EarningsPerShareBasic": "eps_basic",
        "OperatingIncomeLoss": "operating_income",
        "GrossProfit": "gross_profit",
        "CostOfRevenue": "cost_of_revenue",
        "OperatingExpenses": "operating_expenses",
        "CashAndCashEquivalentsAtCarryingValue": "cash",
        "LongTermDebt": "long_term_debt",
    }

    result = {}
    for xbrl_tag, friendly_name in target_metrics.items():
        if xbrl_tag in us_gaap:
            units = us_gaap[xbrl_tag].get("units", {})
            # Get USD values (or USD/shares for EPS)
            for unit_type, values in units.items():
                if unit_type in ("USD", "USD/shares"):
                    # Sort by end date, get most recent quarterly values
                    sorted_vals = sorted(values, key=lambda x: x.get("end", ""), reverse=True)
                    # Get last 8 quarters for comparison
                    quarterly = [
                        v for v in sorted_vals
                        if v.get("form") in ("10-Q", "10-K")
                        and v.get("fp") in ("Q1", "Q2", "Q3", "Q4", "FY")
                    ][:8]

                    if quarterly:
                        result[friendly_name] = {
                            "latest": quarterly[0].get("val"),
                            "latest_period": quarterly[0].get("end"),
                            "latest_form": quarterly[0].get("form"),
                            "prior_periods": [
                                {"val": q.get("val"), "end": q.get("end"), "fp": q.get("fp")}
                                for q in quarterly[1:5]
                            ],
                            "unit": unit_type,
                        }
                    break  # Only take first matching unit type

    return result


def extract_8k_items(text: str) -> list[str]:
    """
    Extract Item numbers from an 8-K filing text.

    8-K Item numbers tell you what the filing is about:
    - 1.01: Entry into a Material Agreement
    - 1.02: Termination of a Material Agreement
    - 2.01: Completion of Acquisition or Disposition
    - 2.02: Results of Operations and Financial Condition (EARNINGS)
    - 2.05: Costs Associated with Exit/Disposal Activities
    - 2.06: Material Impairments
    - 4.01: Changes in Registrant's Certifying Accountant
    - 4.02: Non-Reliance on Previously Issued Financial Statements
    - 5.02: Departure/Election of Directors or Officers
    - 7.01: Regulation FD Disclosure
    - 8.01: Other Events
    - 9.01: Financial Statements and Exhibits

    Returns:
        List of item numbers found, e.g., ["2.02", "9.01"]
    """
    # Match "Item X.XX" patterns
    items = re.findall(r'Item\s+(\d+\.\d+)', text, re.IGNORECASE)
    # Deduplicate while preserving order
    seen = set()
    unique_items = []
    for item in items:
        if item not in seen:
            seen.add(item)
            unique_items.append(item)
    return unique_items


# Item descriptions for human-readable output
ITEM_DESCRIPTIONS = {
    "1.01": "Entry into Material Agreement",
    "1.02": "Termination of Material Agreement",
    "1.03": "Bankruptcy or Receivership",
    "2.01": "Completion of Acquisition/Disposition",
    "2.02": "Results of Operations (EARNINGS)",
    "2.03": "Creation of Direct Financial Obligation",
    "2.04": "Triggering Events (Acceleration of Obligation)",
    "2.05": "Exit/Disposal Activities",
    "2.06": "Material Impairments",
    "3.01": "Delisting or Transfer of Listing",
    "3.02": "Unregistered Sales of Equity Securities",
    "3.03": "Material Modification of Securities",
    "4.01": "Change in Certifying Accountant",
    "4.02": "Non-Reliance on Prior Financial Statements",
    "5.01": "Change in Control",
    "5.02": "Departure/Election of Directors/Officers",
    "5.03": "Amendments to Articles/Bylaws",
    "5.07": "Submission of Matters to Shareholder Vote",
    "7.01": "Regulation FD Disclosure",
    "8.01": "Other Events",
    "9.01": "Financial Statements and Exhibits",
}
