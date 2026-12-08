"""Personal Garmin Connect MCP server.

Exposes your Garmin data (activities, sleep, HRV, readiness, training status)
as read-only tools that Claude can call through a custom connector.

Env vars:
  GARMINTOKENS   Token JSON from setup_tokens.py (or a path to a token folder)
  MCP_SECRET     Long random string. The server only answers at /<MCP_SECRET>/mcp
  PORT           Port to listen on (most hosts set this for you). Default 8000
"""

from __future__ import annotations

import datetime as dt
import json
import os
import threading
from typing import Any

import anyio
import uvicorn
from garminconnect import Garmin
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import PlainTextResponse

MAX_CHARS = 25_000  # keep tool results small enough for Claude to read comfortably

# ---------------------------------------------------------------- Garmin client

_client: Garmin | None = None
_lock = threading.Lock()


def _login() -> Garmin:
    tokens = os.environ.get("GARMINTOKENS")
    if not tokens:
        raise RuntimeError("GARMINTOKENS is not set. Run setup_tokens.py and add its output to your host.")
    g = Garmin()
    g.login(tokens)
    return g


def garmin() -> Garmin:
    global _client
    with _lock:
        if _client is None:
            _client = _login()
        return _client


def _call(method: str, *args: Any, **kwargs: Any) -> Any:
    """Call a Garmin method, logging in again once if the session went stale."""
    global _client
    try:
        return getattr(garmin(), method)(*args, **kwargs)
    except Exception as e:  # stale session or token refresh problem: retry once
        if "auth" not in type(e).__name__.lower() and "401" not in str(e):
            raise
        with _lock:
            _client = None
        return getattr(garmin(), method)(*args, **kwargs)


async def call(method: str, *args: Any, **kwargs: Any) -> Any:
    return await anyio.to_thread.run_sync(lambda: _call(method, *args, **kwargs))


async def safe(method: str, *args: Any, **kwargs: Any) -> Any:
    """Like call(), but returns an error note instead of failing the whole tool."""
    try:
        return await call(method, *args, **kwargs)
    except Exception as e:
        return {"error": f"{type(e).__name__}: {e}"}


# ---------------------------------------------------------------- helpers


def today() -> str:
    return dt.date.today().isoformat()


def parse_date(s: str | None) -> dt.date:
    return dt.date.fromisoformat(s) if s else dt.date.today()


def dump(obj: Any) -> str:
    text = json.dumps(obj, default=str, separators=(",", ":"))
    if len(text) > MAX_CHARS:
        text = text[:MAX_CHARS] + f'... [truncated, {len(text)} chars total; ask for a shorter date range]'
    return text


def pick(d: dict | None, *keys: str) -> dict:
    if not isinstance(d, dict):
        return {}
    return {k: d[k] for k in keys if d.get(k) is not None}


def mins(seconds: Any) -> float | None:
    return round(seconds / 60, 1) if isinstance(seconds, (int, float)) else None


def hrs(seconds: Any) -> float | None:
    return round(seconds / 3600, 2) if isinstance(seconds, (int, float)) else None


def pace_per_km(speed_mps: Any) -> str | None:
    if not isinstance(speed_mps, (int, float)) or speed_mps <= 0:
        return None
    s = 1000 / speed_mps
    return f"{int(s // 60)}:{int(s % 60):02d}/km"


def pace_per_100m(speed_mps: Any) -> str | None:
    if not isinstance(speed_mps, (int, float)) or speed_mps <= 0:
        return None
    s = 100 / speed_mps
    return f"{int(s // 60)}:{int(s % 60):02d}/100m"


def slim_activity(a: dict) -> dict:
    sport = (a.get("activityType") or {}).get("typeKey")
    speed = a.get("averageSpeed")
    out = {
        "id": a.get("activityId"),
        "name": a.get("activityName"),
        "sport": sport,
        "start_local": a.get("startTimeLocal"),
        "duration_min": mins(a.get("duration")),
        "moving_min": mins(a.get("movingDuration")),
        "distance_km": round(a["distance"] / 1000, 2) if a.get("distance") else None,
        "avg_hr": a.get("averageHR"),
        "max_hr": a.get("maxHR"),
        "training_load": round(a["activityTrainingLoad"]) if a.get("activityTrainingLoad") else None,
        "aerobic_te": a.get("aerobicTrainingEffect"),
        "anaerobic_te": a.get("anaerobicTrainingEffect"),
        "te_label": a.get("trainingEffectLabel"),
        "avg_power": a.get("avgPower"),
        "norm_power": a.get("normPower"),
        "elev_gain_m": a.get("elevationGain"),
        "calories": a.get("calories"),
    }
    if sport and "swim" in sport:
        out["pace"] = pace_per_100m(speed)
    elif sport and ("run" in sport or "walk" in sport or "hik" in sport):
        out["pace"] = pace_per_km(speed)
    elif isinstance(speed, (int, float)):
        out["speed_kmh"] = round(speed * 3.6, 1)
    return {k: v for k, v in out.items() if v is not None}


# ---------------------------------------------------------------- server

SECRET = os.environ.get("MCP_SECRET", "")

mcp = MCPServer(
    name="garmin",
    instructions=(
        "Read-only access to the owner's Garmin Connect data. Dates are YYYY-MM-DD in the "
        "owner's local time. Start with list_activities or wellness_range for overviews, "
        "then drill into one activity or day. Distances are km, durations minutes."
    ),
)


@mcp.tool()
async def list_activities(start_date: str, end_date: str | None = None, sport: str | None = None) -> str:
    """List activities between two dates (inclusive). sport filters by Garmin type,
    e.g. running, cycling, virtual_ride, lap_swimming, strength_training."""
    acts = await call("get_activities_by_date", start_date, end_date or today(), sport)
    return dump([slim_activity(a) for a in acts])


@mcp.tool()
async def activity_detail(activity_id: str) -> str:
    """Full detail for one activity: summary, laps/splits, HR time in zones."""
    summary = await safe("get_activity", activity_id)
    splits = await safe("get_activity_splits", activity_id)
    zones = await safe("get_activity_hr_in_timezones", activity_id)
    laps = []
    for lap in (splits or {}).get("lapDTOs", []) if isinstance(splits, dict) else []:
        laps.append(pick(lap, "lapIndex", "distance", "duration", "movingDuration", "averageSpeed",
                         "averageHR", "maxHR", "averagePower", "averageRunCadence", "elevationGain"))
    s = (summary or {}).get("summaryDTO", {}) if isinstance(summary, dict) else {}
    return dump({
        "name": (summary or {}).get("activityName") if isinstance(summary, dict) else None,
        "sport": ((summary or {}).get("activityTypeDTO") or {}).get("typeKey") if isinstance(summary, dict) else None,
        "summary": s,
        "laps": laps,
        "hr_time_in_zones": zones,
    })


@mcp.tool()
async def daily_wellness(date: str | None = None) -> str:
    """One day's recovery picture: sleep, HRV, training readiness, resting HR,
    stress, body battery and steps. Defaults to today."""
    d = date or today()
    sleep = await safe("get_sleep_data", d)
    hrv = await safe("get_hrv_data", d)
    ready = await safe("get_training_readiness", d)
    stats = await safe("get_stats", d)

    dto = (sleep or {}).get("dailySleepDTO", {}) if isinstance(sleep, dict) else {}
    scores = dto.get("sleepScores") or {}
    r = ready[0] if isinstance(ready, list) and ready else {}
    return dump({
        "date": d,
        "sleep": {
            "start_local": dto.get("sleepStartTimestampLocal"),
            "end_local": dto.get("sleepEndTimestampLocal"),
            "total_h": hrs(dto.get("sleepTimeSeconds")),
            "deep_h": hrs(dto.get("deepSleepSeconds")),
            "rem_h": hrs(dto.get("remSleepSeconds")),
            "awake_min": mins(dto.get("awakeSleepSeconds")),
            "score": (scores.get("overall") or {}).get("value"),
            "feedback": dto.get("sleepScoreFeedback"),
        },
        "hrv": pick((hrv or {}).get("hrvSummary") if isinstance(hrv, dict) else None,
                    "lastNightAvg", "weeklyAvg", "status", "baseline"),
        "training_readiness": pick(r, "score", "level", "feedbackShort", "recoveryTime",
                                   "sleepScoreFactorFeedback", "hrvFactorFeedback", "acwrFactorFeedback"),
        "day": pick(stats if isinstance(stats, dict) else None, "restingHeartRate", "averageStressLevel",
                    "bodyBatteryHighestValue", "bodyBatteryLowestValue", "bodyBatteryMostRecentValue",
                    "totalSteps", "moderateIntensityMinutes", "vigorousIntensityMinutes"),
    })


@mcp.tool()
async def wellness_range(start_date: str, end_date: str | None = None) -> str:
    """Compact day-by-day table (max 31 days): bedtime, sleep hours and score,
    HRV, readiness, resting HR. Use this for sleep and recovery trends."""
    start, end = parse_date(start_date), parse_date(end_date)
    if (end - start).days > 30:
        start = end - dt.timedelta(days=30)
    rows = []
    day = start
    while day <= end:
        d = day.isoformat()
        sleep = await safe("get_sleep_data", d)
        hrv = await safe("get_hrv_data", d)
        ready = await safe("get_training_readiness", d)
        rhr = await safe("get_rhr_day", d)
        dto = (sleep or {}).get("dailySleepDTO", {}) if isinstance(sleep, dict) else {}
        r = ready[0] if isinstance(ready, list) and ready else {}
        rhr_val = None
        try:
            rhr_val = rhr["allMetrics"]["metricsMap"]["WELLNESS_RESTING_HEART_RATE"][0]["value"]
        except Exception:
            pass
        start_ms = dto.get("sleepStartTimestampLocal")
        rows.append({
            "date": d,
            "bedtime": dt.datetime.fromtimestamp(start_ms / 1000, dt.timezone.utc).strftime("%H:%M") if start_ms else None,
            "sleep_h": hrs(dto.get("sleepTimeSeconds")),
            "sleep_score": ((dto.get("sleepScores") or {}).get("overall") or {}).get("value"),
            "hrv_ms": ((hrv or {}).get("hrvSummary") or {}).get("lastNightAvg") if isinstance(hrv, dict) else None,
            "readiness": r.get("score"),
            "rhr": rhr_val,
        })
        day += dt.timedelta(days=1)
    return dump(rows)


@mcp.tool()
async def training_status(date: str | None = None) -> str:
    """Training status, acute/chronic load, load balance, VO2max and endurance
    score as of a date (defaults to today)."""
    d = date or today()
    start = (parse_date(d) - dt.timedelta(days=28)).isoformat()
    return dump({
        "date": d,
        "training_status": await safe("get_training_status", d),
        "max_metrics_vo2max": await safe("get_max_metrics", d),
        "endurance_score_4wk": await safe("get_endurance_score", start, d),
    })


@mcp.tool()
async def race_predictions() -> str:
    """Garmin's current 5K / 10K / half / marathon predictions."""
    return dump(await call("get_race_predictions"))


@mcp.tool()
async def weekly_summary(weeks: int = 8) -> str:
    """Hours, distance and load per week per sport for the last N weeks (max 26).
    Best tool for spotting consistency and volume trends."""
    weeks = max(1, min(weeks, 26))
    end = dt.date.today()
    start = end - dt.timedelta(days=end.weekday() + 7 * (weeks - 1))
    acts = await call("get_activities_by_date", start.isoformat(), end.isoformat())
    table: dict[str, dict[str, dict[str, float]]] = {}
    for a in acts:
        day = dt.date.fromisoformat(a["startTimeLocal"][:10])
        wk = (day - dt.timedelta(days=day.weekday())).isoformat()
        sport = (a.get("activityType") or {}).get("typeKey", "other")
        cell = table.setdefault(wk, {}).setdefault(sport, {"sessions": 0, "hours": 0.0, "km": 0.0, "load": 0.0})
        cell["sessions"] += 1
        cell["hours"] = round(cell["hours"] + (a.get("duration") or 0) / 3600, 2)
        cell["km"] = round(cell["km"] + (a.get("distance") or 0) / 1000, 2)
        cell["load"] = round(cell["load"] + (a.get("activityTrainingLoad") or 0))
    out = []
    for wk in sorted(table):
        total = round(sum(c["hours"] for c in table[wk].values()), 2)
        out.append({"week_of": wk, "total_hours": total, "by_sport": table[wk]})
    return dump(out)


@mcp.tool()
async def garmin_raw(method: str, args: list[str] | None = None) -> str:
    """Escape hatch: call any read-only garminconnect method whose name starts with
    'get_' (e.g. get_hrv_data_range, get_lactate_threshold, get_cycling_ftp,
    get_personal_record, get_body_composition). args are positional strings,
    dates as YYYY-MM-DD."""
    if not method.startswith("get_") or not hasattr(Garmin, method):
        return dump({"error": "Only existing get_* methods are allowed."})
    return dump(await call(method, *(args or [])))


@mcp.custom_route("/health", methods=["GET"])
async def health(_: Request) -> PlainTextResponse:
    return PlainTextResponse("ok")


def main() -> None:
    if len(SECRET) < 24:
        raise SystemExit("Set MCP_SECRET to a random string of at least 24 characters.")
    app = mcp.streamable_http_app(
        streamable_http_path=f"/{SECRET}/mcp",
        stateless_http=True,
        json_response=True,
        host="0.0.0.0",
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", "8000")))


if __name__ == "__main__":
    main()
