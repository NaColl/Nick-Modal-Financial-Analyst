"""
SEC Filing Brain — Modal HTTP Endpoint

This is the "brain" that n8n triggers. A single HTTP POST kicks off:
1. Poll EDGAR for new 8-K filings
2. Filter to S&P 500 companies only
3. Fetch full filing text + XBRL data
4. Run AI analysis on each filing
5. Return structured JSON (analyses + webhook payloads)

Deploy: modal deploy app.py
Test locally: modal serve app.py

The endpoint accepts POST requests with optional JSON body:
{
    "minutes_back": 10,           // How far back to look (default: 10)
    "webhook_format": "discord",  // "discord" or "slack"
    "watchlist": ["AAPL", "MSFT"] // Optional: override S&P 500 filter
}

Returns JSON:
{
    "status": "ok",
    "timestamp": "2025-...",
    "filings_found": 3,
    "filings_analyzed": 2,
    "analyses": [...],
    "webhook_payloads": [...]
}
"""

import modal
import json
import asyncio
from datetime import datetime, timezone

# Define the Modal app and image
image = (
    modal.Image.debian_slim(python_version="3.12")
    .pip_install(
        "httpx>=0.27",
        "anthropic>=0.40",
    )
)

app = modal.App("sec-filing-brain", image=image)

# Mount our source code
src_mount = modal.Mount.from_local_dir("src", remote_path="/root/src")


@app.function(
    mounts=[src_mount],
    secrets=[modal.Secret.from_name("anthropic-api-key")],
    timeout=120,  # 2 minutes max per invocation
)
@modal.web_endpoint(method="POST")
async def analyze_filings(request: dict = {}):
    """
    Main endpoint — poll EDGAR, filter, analyze, return.

    This is what n8n calls every 5 minutes.
    """
    import sys
    sys.path.insert(0, "/root")

    from src.sp500 import SP500Lookup
    from src.edgar import (
        fetch_recent_filings_rss,
        get_company_filings,
        fetch_filing_text,
        get_xbrl_financials,
        extract_8k_items,
    )
    from src.analyzer import (
        analyze_filing,
        format_for_discord,
        format_for_slack,
        FilingAnalysis,
    )
    from dataclasses import asdict

    # Parse request parameters
    minutes_back = request.get("minutes_back", 10)
    webhook_format = request.get("webhook_format", "discord")
    custom_watchlist = request.get("watchlist", None)

    # Initialize S&P 500 lookup
    lookup = SP500Lookup()
    try:
        await lookup.initialize()
    except Exception as e:
        return {
            "status": "error",
            "error": f"Failed to initialize S&P 500 lookup: {str(e)}",
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

    # Step 1: Fetch recent 8-K filings from RSS
    try:
        rss_entries = await fetch_recent_filings_rss(form_type="8-K", count=40)
    except Exception as e:
        return {
            "status": "error",
            "error": f"Failed to fetch EDGAR RSS: {str(e)}",
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

    # Step 2: Filter to S&P 500 (or custom watchlist)
    sp500_filings = []
    for entry in rss_entries:
        cik = entry.get("cik")
        if not cik:
            continue

        ticker = lookup.get_ticker(cik)
        if not ticker:
            continue

        if custom_watchlist:
            if ticker not in [t.upper() for t in custom_watchlist]:
                continue
        else:
            if not lookup.is_sp500(ticker):
                continue

        entry["ticker"] = ticker
        sp500_filings.append(entry)

    if not sp500_filings:
        return {
            "status": "ok",
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "filings_found": len(rss_entries),
            "filings_sp500": 0,
            "filings_analyzed": 0,
            "analyses": [],
            "webhook_payloads": [],
            "message": "No new S&P 500 8-K filings found in this polling cycle.",
        }

    # Step 3: For each S&P 500 filing, fetch details and analyze
    analyses = []
    webhook_payloads = []
    errors = []

    for filing_entry in sp500_filings[:5]:  # Limit to 5 per cycle to manage costs/time
        ticker = filing_entry["ticker"]
        cik = filing_entry["cik"]
        company_name = filing_entry.get("company_name", "Unknown")
        filing_url = filing_entry.get("link", "")

        try:
            # Fetch filing text
            if filing_url:
                filing_text = await fetch_filing_text(filing_url, max_chars=40000)
            else:
                filing_text = "Filing text unavailable"

            # Extract 8-K items
            items = extract_8k_items(filing_text)

            # Only analyze if it contains Item 2.02 (earnings) or other high-value items
            high_value_items = {"2.02", "1.01", "2.01", "5.02", "4.02"}
            if not any(item in high_value_items for item in items):
                # Skip low-value filings (9.01-only, 8.01-only)
                continue

            # Fetch XBRL financials
            try:
                xbrl_data = await get_xbrl_financials(cik)
            except Exception:
                xbrl_data = {}

            # Run AI analysis
            analysis = await analyze_filing(
                ticker=ticker,
                company_name=company_name,
                filing_text=filing_text,
                xbrl_data=xbrl_data,
                items=items,
                filed_date=filing_entry.get("updated", "unknown"),
            )

            analyses.append(asdict(analysis))

            # Format webhook payload
            if webhook_format == "discord":
                webhook_payloads.append(format_for_discord(analysis))
            else:
                webhook_payloads.append(format_for_slack(analysis))

        except Exception as e:
            errors.append({
                "ticker": ticker,
                "error": str(e),
            })

    return {
        "status": "ok",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "filings_found": len(rss_entries),
        "filings_sp500": len(sp500_filings),
        "filings_analyzed": len(analyses),
        "analyses": analyses,
        "webhook_payloads": webhook_payloads,
        "errors": errors if errors else None,
    }


@app.function(
    mounts=[src_mount],
    secrets=[modal.Secret.from_name("anthropic-api-key")],
    timeout=60,
)
@modal.web_endpoint(method="POST")
async def analyze_single(request: dict = {}):
    """
    Analyze a single filing by ticker + accession number.

    Useful for on-demand analysis triggered by n8n webhook.

    POST body:
    {
        "ticker": "AAPL",
        "accession": "0000320193-24-000081",  // Optional — uses most recent if omitted
        "webhook_format": "discord"
    }
    """
    import sys
    sys.path.insert(0, "/root")

    from src.sp500 import SP500Lookup
    from src.edgar import (
        get_company_filings,
        fetch_filing_text,
        get_xbrl_financials,
        extract_8k_items,
    )
    from src.analyzer import (
        analyze_filing,
        format_for_discord,
        format_for_slack,
    )
    from dataclasses import asdict

    ticker = request.get("ticker", "").upper()
    webhook_format = request.get("webhook_format", "discord")

    if not ticker:
        return {"status": "error", "error": "ticker is required"}

    # Resolve CIK
    lookup = SP500Lookup()
    await lookup.initialize()
    cik = lookup.get_cik(ticker)

    if not cik:
        return {"status": "error", "error": f"Could not resolve CIK for {ticker}"}

    # Get most recent 8-K filing
    filings = await get_company_filings(cik, form_type="8-K")
    if not filings:
        return {"status": "error", "error": f"No 8-K filings found for {ticker}"}

    target = filings[0]  # Most recent

    # Fetch filing text
    filing_text = await fetch_filing_text(target["url"], max_chars=40000)
    items = extract_8k_items(filing_text)

    # Fetch XBRL
    try:
        xbrl_data = await get_xbrl_financials(cik)
    except Exception:
        xbrl_data = {}

    # Analyze
    analysis = await analyze_filing(
        ticker=ticker,
        company_name=ticker,  # Will be enriched by the analyzer
        filing_text=filing_text,
        xbrl_data=xbrl_data,
        items=items,
        filed_date=target["date"],
    )

    result = asdict(analysis)

    if webhook_format == "discord":
        result["webhook_payload"] = format_for_discord(analysis)
    else:
        result["webhook_payload"] = format_for_slack(analysis)

    return {"status": "ok", **result}


# Health check endpoint
@app.function()
@modal.web_endpoint(method="GET")
async def health():
    return {
        "status": "healthy",
        "service": "sec-filing-brain",
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
