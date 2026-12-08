# Garmin to Claude connector

A small personal server that lets Claude read your Garmin Connect data (activities, sleep, HRV, training readiness, training status, race predictions) from any device, phone included.

Read-only. It can't change anything in your Garmin account.

## Tools Claude gets

| Tool | What it does |
|---|---|
| `weekly_summary` | Hours, km and load per sport per week (up to 26 weeks) |
| `list_activities` | Every session in a date range, with pace, HR, load and training effect |
| `activity_detail` | One session: laps, splits, HR time in zones |
| `daily_wellness` | One day: sleep, HRV, readiness, resting HR, stress, body battery |
| `wellness_range` | Up to 31 days of bedtime, sleep, HRV, readiness and resting HR |
| `training_status` | Training status, load, VO2max, endurance score |
| `race_predictions` | Garmin's 5K to marathon predictions |
| `garmin_raw` | Any other read-only `get_*` call (FTP, lactate threshold, PRs...) |

## Setup (about 20 minutes, on a laptop)

### 1. Get your Garmin tokens (once)

```bash
pip install garminconnect==0.3.22
python setup_tokens.py
```

Enter your Garmin email, password and MFA code if asked. It prints one long line of JSON. That's your `GARMINTOKENS`. Treat it like a password. It lasts about a year, then you run this again.

### 2. Make a secret

```bash
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

That's your `MCP_SECRET`. The server only answers at `/<MCP_SECRET>/mcp`, so nobody can find your data without it.

### 3. Put the code on GitHub

Make a **private** repo and push this folder to it.

### 4. Deploy (Render, free)

1. Sign in at render.com with GitHub, then **New > Web Service** and pick the repo.
2. Runtime: **Docker**. Instance type: **Free**.
3. Add environment variables `GARMINTOKENS` and `MCP_SECRET`.
4. Deploy. When it's live, open `https://<your-app>.onrender.com/health` and it should say `ok`.

The free tier sleeps after 15 minutes of no traffic, so the first request after a break takes 30 to 60 seconds. If Claude times out, ask again. For an always-on server, use Render's $7 tier, Railway or Fly.io. The same Dockerfile works on all of them.

### 5. Add it to Claude

claude.ai, then **Settings > Connectors > Add custom connector**:

- Name: `Garmin`
- URL: `https://<your-app>.onrender.com/<MCP_SECRET>/mcp`

It then shows up in Claude on web and mobile.

## Try it

- "How did my training volume look over the last 8 weeks?"
- "Compare my sleep and readiness this week to last week."
- "Break down Sunday's run by lap."

## Notes

- This uses the unofficial `garminconnect` library, which logs in the way the Garmin Connect app does. It's widely used but not an official Garmin API. It can break when Garmin changes things (update the version in `requirements.txt`), and very heavy use could get your account rate-limited.
- If calls start failing with auth errors, rerun `setup_tokens.py` and update `GARMINTOKENS`.
- Never commit your tokens or secret to the repo.

## Run locally

```bash
pip install -r requirements.txt
GARMINTOKENS='<blob>' MCP_SECRET='<secret>' python server.py
# MCP endpoint: http://localhost:8000/<secret>/mcp
```
