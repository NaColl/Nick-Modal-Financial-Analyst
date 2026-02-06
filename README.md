# SEC Filing Brain — S&P 500 8-K Earnings Monitor

An automated system that monitors SEC EDGAR for new 8-K filings from S&P 500 companies, runs AI-powered analysis with Gemini, and delivers actionable intelligence to Slack in real-time.

## Architecture

```
┌─────────────────────────────────────────────────────────┐
│                     n8n Workflow                         │
│                                                         │
│  ┌────────────┐   ┌───────────────┐   ┌──────────────┐ │
│  │ CRON       │──▶│ HTTP Request  │──▶│ IF has       │ │
│  │ (5 min)    │   │ to Modal      │   │ filings?     │ │
│  └────────────┘   └───────────────┘   └──────┬───────┘ │
│                                         Yes  │  No     │
│  ┌────────────┐   ┌───────────────┐   ┌──────▼───────┐ │
│  │ Webhook    │──▶│ Single ticker │   │ Split items  │ │
│  │ (manual)   │   │ analysis      │   │ → Slack      │ │
│  └────────────┘   └───────────────┘   └──────────────┘ │
└─────────────────────────┬───────────────────────────────┘
                          │
                          ▼
┌─────────────────────────────────────────────────────────┐
│              Modal Python Brain (Serverless)             │
│                                                         │
│  1. Poll EDGAR RSS → new 8-K filings                    │
│  2. Filter to S&P 500 companies only                    │
│  3. Fetch full filing text (free, no API key)           │
│  4. Pull XBRL structured financials (revenue, EPS, etc) │
│  5. Gemini Flash analysis → structured intelligence     │
│  6. Return JSON + formatted Slack webhook payloads      │
└─────────────────────────────────────────────────────────┘
```

## What You Get

Every time an S&P 500 company files an 8-K with material content (earnings, acquisitions, management changes), you receive a Slack alert with:

- **Headline**: Bloomberg-terminal-style one-liner
- **Surprise Assessment**: Beat / Miss / Inline with magnitude
- **Key Figures**: Revenue, EPS, guidance extracted and compared to priors
- **Market Reaction Assessment**: What the AI expects to happen
- **Second-Order Effects**: Ripple effects on other companies/sectors
- **Conviction Score**: 1-10 confidence level
- **Action Suggestion**: Investigate / Monitor / No Action

## Prerequisites

- [Modal](https://modal.com) account (free tier: $30/month credits)
- [Google AI Studio API key](https://aistudio.google.com/apikey) (for Gemini analysis)
- [n8n](https://n8n.io) instance (self-hosted or cloud)
- Slack incoming webhook URL

## Setup Guide

### Step 1: Modal Setup

```bash
# Install Modal CLI
pip install modal

# Authenticate
modal token set --token-id <YOUR_TOKEN_ID> --token-secret <YOUR_TOKEN_SECRET>

# Create the Gemini API key secret in Modal
modal secret create gemini-api-key GEMINI_API_KEY=your-gemini-key-here

# Generate a secure Bearer token for endpoint authentication
openssl rand -hex 32
# Copy the output, then create the Modal secret:
modal secret create api-auth-token API_AUTH_TOKEN=<your-generated-token>
```

### Step 2: Deploy the Brain

```bash
# Clone this project
cd sec-brain

# Deploy to Modal (creates serverless endpoints)
modal deploy app.py

# Note the URLs printed — you'll need these for n8n:
# ✓ https://YOUR_USERNAME--sec-filing-brain-analyze-filings.modal.run
# ✓ https://YOUR_USERNAME--sec-filing-brain-analyze-single.modal.run
# ✓ https://YOUR_USERNAME--sec-filing-brain-health.modal.run
```

### Step 3: Test the Brain

All endpoints require Bearer token authentication. Replace `YOUR_TOKEN` with the token you generated in Step 1.

```bash
# Health check
curl https://YOUR_USERNAME--sec-filing-brain-health.modal.run \
  -H "Authorization: Bearer YOUR_TOKEN"

# Test polling (looks for recent 8-K filings)
curl -X POST https://YOUR_USERNAME--sec-filing-brain-analyze-filings.modal.run \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer YOUR_TOKEN" \
  -d '{"minutes_back": 1440, "webhook_format": "slack"}'

# Test single ticker analysis
curl -X POST https://YOUR_USERNAME--sec-filing-brain-analyze-single.modal.run \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer YOUR_TOKEN" \
  -d '{"ticker": "AAPL", "webhook_format": "slack"}'
```

### Step 4: Slack Webhook Setup

1. Go to [Slack API: Incoming Webhooks](https://api.slack.com/messaging/webhooks)
2. Create a new Slack app (or use existing) → Enable Incoming Webhooks
3. Add a webhook to your desired channel
4. Copy the webhook URL (looks like `https://hooks.slack.com/services/T.../B.../xxx`)

### Step 5: n8n Workflow Setup

1. Import `n8n-workflow.json` into your n8n instance
2. Set environment variables in n8n:
   - `MODAL_BRAIN_URL` = your Modal `analyze_filings` endpoint URL
   - `MODAL_BRAIN_URL_SINGLE` = your Modal `analyze_single` endpoint URL
   - `MODAL_AUTH_TOKEN` = the Bearer token you generated in Step 1
   - `SLACK_WEBHOOK_URL` = your Slack incoming webhook URL
3. Activate the workflow

### Step 6: Verify

The workflow runs every 5 minutes. To test immediately:
- Trigger the workflow manually in n8n
- Or POST to the manual webhook: `curl -X POST https://your-n8n/webhook/sec-analyze -d '{"ticker": "AAPL"}'`

## Project Structure

```
sec-brain/
├── app.py                  # Modal app — HTTP endpoints (with Bearer auth)
├── src/
│   ├── __init__.py
│   ├── sp500.py            # S&P 500 ticker ↔ CIK lookup
│   ├── edgar.py            # SEC EDGAR API interactions
│   └── analyzer.py         # Gemini AI analysis + webhook formatting
├── n8n-workflow.json        # Importable n8n workflow (with auth headers)
├── .env.example             # Template for local environment variables
├── .gitignore
└── README.md
```

## Free APIs Used

| API | Purpose | Rate Limit | Key Required |
|-----|---------|------------|--------------|
| SEC EDGAR RSS | New filing discovery | 10 req/sec | No (User-Agent only) |
| SEC EDGAR Submissions | Company filing history | 10 req/sec | No |
| SEC XBRL CompanyFacts | Structured financials | 10 req/sec | No |
| SEC EFTS | Full-text search | 10 req/sec | No |

## Cost Estimate

- **Modal**: ~$0.002-0.01 per invocation (free tier covers ~3000 invocations/month)
- **Gemini API**: ~$0.01-0.03 per filing analyzed (Flash pricing)
- **Estimated monthly cost**: $3-10 during earnings season, ~$1 otherwise

## Customization

### Change the watchlist
POST body to the brain endpoint:
```json
{
  "minutes_back": 10,
  "webhook_format": "slack",
  "watchlist": ["AAPL", "MSFT", "NVDA", "TSLA"]
}
```

### Switch to Discord
Change `webhook_format` to `"discord"` and set `DISCORD_WEBHOOK_URL` in n8n instead of `SLACK_WEBHOOK_URL`.

### Expand beyond 8-K earnings
Edit `edgar.py` to monitor additional filing types:
- **10-Q/10-K**: Quarterly/annual reports (deeper analysis, less time-sensitive)
- **SC 13D**: Activist investor stakes (high alpha signal)
- **Form 4**: Insider trading (moderate signal)
- **DEF 14A**: Proxy statements (governance changes)

## Troubleshooting

- **401/403 errors**: Missing or invalid Bearer token. Ensure `api-auth-token` Modal secret is set and `MODAL_AUTH_TOKEN` n8n env var matches.
- **No filings returned**: Outside market hours / no recent S&P 500 8-Ks filed. Test with `minutes_back: 1440` (24 hours).
- **SEC rate limiting**: The code includes 120ms delays between requests. If you still hit limits, increase `RATE_LIMIT_DELAY` in `edgar.py`.
- **Modal timeout**: Complex filings may take longer. Increase the `timeout` in `app.py`.
- **XBRL data missing**: Not all companies file XBRL. The analyzer handles this gracefully.

## Next Steps (V2)

- [ ] Add deduplication (track analyzed filings in Modal Dict or SQLite)
- [ ] Add 13D/SC 13D monitoring for activist investor signals
- [ ] Add Form 4 insider trading detection
- [ ] Historical filing comparison (diff this 10-Q vs last 10-Q)
- [ ] Integrate with macro regime detector (Automation #2)
