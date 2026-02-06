"""
Filing Analyzer Module

Takes raw filing data (text + XBRL financials) and uses Claude
to produce structured, actionable intelligence.

The key insight: we don't just summarize. We:
1. Classify the event type and urgency
2. Compare current financials to prior periods
3. Assess whether results are likely above/below consensus
4. Identify 2nd-order consequences
5. Generate a conviction score

Output is structured JSON that n8n can route and format.
"""

import json
import os
from datetime import datetime, timezone
from typing import Optional
from dataclasses import dataclass, asdict

import anthropic


@dataclass
class FilingAnalysis:
    """Structured output from AI analysis of a filing."""
    # Identification
    ticker: str
    company_name: str
    filing_type: str
    items: list[str]
    filed_date: str

    # Classification
    event_type: str  # "earnings", "material_agreement", "mgmt_change", "other"
    urgency: str  # "critical", "high", "medium", "low"

    # Analysis
    headline: str  # One-line summary, e.g., "AAPL Q3 revenue beats by 4%, guides higher"
    summary: str  # 2-3 paragraph analysis
    key_figures: dict  # Key financial figures extracted
    surprise_assessment: str  # "beat", "miss", "inline", "unclear"
    magnitude: str  # "significant", "moderate", "slight"

    # Forward-looking
    market_reaction_likely: str  # Brief assessment
    second_order_effects: list[str]  # Ripple effects on other companies/sectors
    watchlist_implications: str  # What to watch next

    # Conviction
    conviction_score: int  # 1-10 how confident in the analysis
    action_suggestion: str  # "investigate_further", "monitor", "no_action"


ANALYSIS_SYSTEM_PROMPT = """You are an elite equity research analyst at a top-tier hedge fund.
You analyze SEC filings and produce actionable intelligence.

Your analysis must be:
1. PRECISE — Specific numbers, not vague language
2. COMPARATIVE — Always compare to prior periods
3. FORWARD-LOOKING — What does this mean for the next quarter?
4. ACTIONABLE — What should a portfolio manager do with this information?

You think about second-order effects: if AAPL beats on services revenue,
what does that mean for Spotify, Netflix, and the app developer ecosystem?

You are skeptical of management guidance and look for red flags in the
language (hedging, unusual items, changes in accounting, etc.).

IMPORTANT: Respond ONLY with valid JSON matching the schema provided.
No markdown, no backticks, no explanatory text outside the JSON."""


def build_analysis_prompt(
    ticker: str,
    company_name: str,
    filing_text: str,
    xbrl_data: dict,
    items: list[str],
    filed_date: str,
) -> str:
    """Build the analysis prompt for Claude."""

    # Format XBRL data for readability
    xbrl_summary = ""
    if xbrl_data:
        xbrl_summary = "STRUCTURED FINANCIAL DATA (from XBRL):\n"
        for metric, data in xbrl_data.items():
            latest = data.get("latest")
            period = data.get("latest_period")
            unit = data.get("unit", "USD")
            priors = data.get("prior_periods", [])
            prior_str = ", ".join(
                f"{p['fp']} {p['end']}: {p['val']:,.0f}" if isinstance(p['val'], (int, float)) else f"{p['fp']}: {p['val']}"
                for p in priors[:3]
            )
            if isinstance(latest, (int, float)):
                xbrl_summary += f"  {metric}: {latest:,.0f} {unit} (period ending {period})\n"
                if prior_str:
                    xbrl_summary += f"    Prior quarters: {prior_str}\n"
            else:
                xbrl_summary += f"  {metric}: {latest} {unit} (period ending {period})\n"
    else:
        xbrl_summary = "STRUCTURED FINANCIAL DATA: Not available for this filing.\n"

    # Format item descriptions
    from .edgar import ITEM_DESCRIPTIONS
    items_desc = "\n".join(
        f"  - Item {item}: {ITEM_DESCRIPTIONS.get(item, 'Unknown')}"
        for item in items
    )

    return f"""Analyze this SEC 8-K filing and produce structured intelligence.

COMPANY: {company_name} ({ticker})
FILED: {filed_date}
ITEMS DISCLOSED:
{items_desc}

{xbrl_summary}

FILING TEXT (may be truncated):
---
{filing_text[:30000]}
---

Respond with a JSON object with these exact fields:
{{
    "event_type": "earnings" | "material_agreement" | "mgmt_change" | "acquisition" | "restructuring" | "other",
    "urgency": "critical" | "high" | "medium" | "low",
    "headline": "One-line headline suitable for a Bloomberg terminal alert",
    "summary": "2-3 paragraph analysis covering: what happened, why it matters, what to watch next",
    "key_figures": {{
        "revenue": "value or null",
        "eps": "value or null",
        "guidance": "summary of any forward guidance or null",
        "other_notable": "any other key figures"
    }},
    "surprise_assessment": "beat" | "miss" | "inline" | "unclear",
    "magnitude": "significant" | "moderate" | "slight",
    "market_reaction_likely": "Brief assessment of likely market reaction",
    "second_order_effects": ["Effect on company/sector 1", "Effect on company/sector 2"],
    "watchlist_implications": "What to monitor going forward",
    "conviction_score": 1-10,
    "action_suggestion": "investigate_further" | "monitor" | "no_action"
}}

Be precise. Use actual numbers. Think about second-order effects on the broader market and sector peers."""


async def analyze_filing(
    ticker: str,
    company_name: str,
    filing_text: str,
    xbrl_data: dict,
    items: list[str],
    filed_date: str,
    api_key: Optional[str] = None,
) -> FilingAnalysis:
    """
    Analyze a filing using Claude and return structured intelligence.

    Args:
        ticker: Company ticker symbol
        company_name: Full company name
        filing_text: Plain text content of the filing
        xbrl_data: Structured financial data from XBRL API
        items: List of 8-K item numbers
        filed_date: Filing date string
        api_key: Anthropic API key (falls back to ANTHROPIC_API_KEY env var)

    Returns:
        FilingAnalysis with structured intelligence
    """
    client = anthropic.AsyncAnthropic(api_key=api_key or os.environ.get("ANTHROPIC_API_KEY"))

    prompt = build_analysis_prompt(
        ticker=ticker,
        company_name=company_name,
        filing_text=filing_text,
        xbrl_data=xbrl_data,
        items=items,
        filed_date=filed_date,
    )

    response = await client.messages.create(
        model="claude-sonnet-4-5-20250514",  # Sonnet for speed/cost; Opus for deep analysis
        max_tokens=2000,
        system=ANALYSIS_SYSTEM_PROMPT,
        messages=[{"role": "user", "content": prompt}],
    )

    # Parse response
    response_text = response.content[0].text.strip()
    # Clean up any markdown artifacts
    if response_text.startswith("```"):
        response_text = response_text.split("\n", 1)[1]
    if response_text.endswith("```"):
        response_text = response_text.rsplit("```", 1)[0]
    response_text = response_text.strip()

    try:
        parsed = json.loads(response_text)
    except json.JSONDecodeError:
        # Fallback: try to extract JSON from response
        import re
        json_match = re.search(r'\{.*\}', response_text, re.DOTALL)
        if json_match:
            parsed = json.loads(json_match.group())
        else:
            raise ValueError(f"Failed to parse AI response as JSON: {response_text[:500]}")

    return FilingAnalysis(
        ticker=ticker,
        company_name=company_name,
        filing_type="8-K",
        items=items,
        filed_date=filed_date,
        event_type=parsed.get("event_type", "other"),
        urgency=parsed.get("urgency", "medium"),
        headline=parsed.get("headline", "Filing analysis unavailable"),
        summary=parsed.get("summary", ""),
        key_figures=parsed.get("key_figures", {}),
        surprise_assessment=parsed.get("surprise_assessment", "unclear"),
        magnitude=parsed.get("magnitude", "moderate"),
        market_reaction_likely=parsed.get("market_reaction_likely", ""),
        second_order_effects=parsed.get("second_order_effects", []),
        watchlist_implications=parsed.get("watchlist_implications", ""),
        conviction_score=parsed.get("conviction_score", 5),
        action_suggestion=parsed.get("action_suggestion", "monitor"),
    )


def format_for_discord(analysis: FilingAnalysis) -> dict:
    """
    Format analysis as a Discord webhook payload with rich embed.

    Returns a dict ready to POST to a Discord webhook URL.
    """
    # Color coding by urgency
    color_map = {
        "critical": 0xFF0000,  # Red
        "high": 0xFF8C00,      # Orange
        "medium": 0xFFD700,    # Gold
        "low": 0x00CED1,      # Teal
    }

    # Emoji for surprise assessment
    surprise_emoji = {
        "beat": "🟢",
        "miss": "🔴",
        "inline": "🟡",
        "unclear": "⚪",
    }

    # Build fields
    fields = [
        {
            "name": "📊 Event Type",
            "value": analysis.event_type.replace("_", " ").title(),
            "inline": True,
        },
        {
            "name": f"{surprise_emoji.get(analysis.surprise_assessment, '⚪')} Surprise",
            "value": f"{analysis.surprise_assessment.upper()} ({analysis.magnitude})",
            "inline": True,
        },
        {
            "name": "🎯 Conviction",
            "value": f"{'█' * analysis.conviction_score}{'░' * (10 - analysis.conviction_score)} {analysis.conviction_score}/10",
            "inline": True,
        },
    ]

    # Add key figures if present
    kf = analysis.key_figures
    if kf:
        figures_str = ""
        if kf.get("revenue"):
            figures_str += f"**Revenue:** {kf['revenue']}\n"
        if kf.get("eps"):
            figures_str += f"**EPS:** {kf['eps']}\n"
        if kf.get("guidance"):
            figures_str += f"**Guidance:** {kf['guidance']}\n"
        if kf.get("other_notable"):
            figures_str += f"**Other:** {kf['other_notable']}\n"
        if figures_str:
            fields.append({
                "name": "📈 Key Figures",
                "value": figures_str.strip(),
                "inline": False,
            })

    # Market reaction
    if analysis.market_reaction_likely:
        fields.append({
            "name": "🔮 Likely Market Reaction",
            "value": analysis.market_reaction_likely,
            "inline": False,
        })

    # Second order effects
    if analysis.second_order_effects:
        effects_str = "\n".join(f"• {e}" for e in analysis.second_order_effects)
        fields.append({
            "name": "🌊 Second-Order Effects",
            "value": effects_str,
            "inline": False,
        })

    # Watchlist
    if analysis.watchlist_implications:
        fields.append({
            "name": "👁️ Watch Next",
            "value": analysis.watchlist_implications,
            "inline": False,
        })

    embed = {
        "title": f"{'🚨' if analysis.urgency == 'critical' else '📋'} {analysis.ticker} — {analysis.headline}",
        "description": analysis.summary[:2048],  # Discord limit
        "color": color_map.get(analysis.urgency, 0x808080),
        "fields": fields,
        "footer": {
            "text": f"Filed: {analysis.filed_date} | Items: {', '.join(analysis.items)} | Action: {analysis.action_suggestion.replace('_', ' ').title()}",
        },
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }

    return {
        "embeds": [embed],
    }


def format_for_slack(analysis: FilingAnalysis) -> dict:
    """
    Format analysis as a Slack webhook payload with Block Kit.

    Returns a dict ready to POST to a Slack webhook URL.
    """
    surprise_emoji = {
        "beat": ":large_green_circle:",
        "miss": ":red_circle:",
        "inline": ":large_yellow_circle:",
        "unclear": ":white_circle:",
    }

    blocks = [
        {
            "type": "header",
            "text": {
                "type": "plain_text",
                "text": f"{'🚨' if analysis.urgency == 'critical' else '📋'} {analysis.ticker} — {analysis.headline}",
            },
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": analysis.summary[:3000],
            },
        },
        {
            "type": "section",
            "fields": [
                {"type": "mrkdwn", "text": f"*Event:* {analysis.event_type.replace('_', ' ').title()}"},
                {"type": "mrkdwn", "text": f"*Surprise:* {surprise_emoji.get(analysis.surprise_assessment, ':white_circle:')} {analysis.surprise_assessment.upper()}"},
                {"type": "mrkdwn", "text": f"*Magnitude:* {analysis.magnitude.title()}"},
                {"type": "mrkdwn", "text": f"*Conviction:* {analysis.conviction_score}/10"},
            ],
        },
    ]

    if analysis.second_order_effects:
        effects = "\n".join(f"• {e}" for e in analysis.second_order_effects)
        blocks.append({
            "type": "section",
            "text": {"type": "mrkdwn", "text": f"*🌊 Second-Order Effects:*\n{effects}"},
        })

    blocks.append({
        "type": "context",
        "elements": [
            {"type": "mrkdwn", "text": f"Filed: {analysis.filed_date} | Items: {', '.join(analysis.items)} | Action: {analysis.action_suggestion.replace('_', ' ').title()}"},
        ],
    })

    return {"blocks": blocks}
