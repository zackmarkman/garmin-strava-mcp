"""Unofficial Garmin Connect route (``garminconnect`` login), now deliberately narrow.

Used ONLY for what the official Personal API does not offer: Training Readiness,
Training Status, acute and chronic load, load focus, race predictor and recovery
time. Everything else lives in ``official.py``. If this login breaks, only these
tools fail, each with the "Garmin session expired" message; the Personal API
tools keep working.

Session token blob is stored encrypted via src.storage. On each call we lazily
restore the session, let `garminconnect` handle DI-token refresh, and re-persist
the (potentially refreshed) blob.
"""

from __future__ import annotations

import threading
from datetime import date
from typing import Any

from garminconnect import Garmin, GarminConnectAuthenticationError

from .. import storage
from .official import latest, pick, summarize_activity

TOKENS_KEY = "garmin"
_AUTH_MSG = "Garmin session expired — re-run scripts/setup_garmin_auth.py to reconnect."

_lock = threading.Lock()
_client: Garmin | None = None


class GarminAuthError(RuntimeError):
    """Raised when Garmin tokens are missing, expired, or refresh fails."""


def _load_client() -> Garmin:
    global _client
    if _client is not None:
        return _client
    tokens = storage.load_tokens(TOKENS_KEY)
    if not tokens or not tokens.get("session"):
        raise GarminAuthError(
            "Garmin not connected — run scripts/setup_garmin_auth.py to authorize."
        )
    g = Garmin()
    try:
        g.login(tokenstore=tokens["session"])
    except Exception as exc:  # noqa: BLE001 - any login failure means re-auth
        raise GarminAuthError(_AUTH_MSG) from exc
    _client = g
    return g


def _persist_session() -> None:
    if _client is None:
        return
    tokens = storage.load_tokens(TOKENS_KEY) or {}
    tokens["session"] = _client.client.dumps()
    storage.save_tokens(TOKENS_KEY, tokens)


def _call(fn, *args, **kwargs):
    with _lock:
        g = _load_client()
        try:
            result = fn(g, *args, **kwargs)
        except GarminConnectAuthenticationError as exc:
            global _client
            _client = None
            raise GarminAuthError(_AUTH_MSG) from exc
        _persist_session()
        return result


def _safe(fn) -> Any:
    """Call through the session; data errors become {} but auth errors propagate."""
    try:
        return _call(fn)
    except GarminAuthError:
        raise
    except Exception:  # noqa: BLE001
        return {}


def _first(data: Any) -> Any:
    return data[0] if isinstance(data, list) and data else data


# ----- training readiness -------------------------------------------------------


def _shape_readiness(day: date, data: Any) -> dict[str, Any]:
    data = _first(data)
    if not isinstance(data, dict) or data.get("score") is None:
        return {"date": day.isoformat(), "score": None}
    recovery_min = data.get("recoveryTime")
    return {
        "date": day.isoformat(),
        "score": data.get("score"),
        "level": data.get("level"),
        "feedback": data.get("feedbackLong") or data.get("feedbackShort"),
        # recoveryTime is in MINUTES (not body battery, not hours).
        "recovery_hours": round(recovery_min / 60, 1) if recovery_min is not None else None,
        "sleep_score": data.get("sleepScore"),
        "hrv_weekly_avg_ms": data.get("hrvWeeklyAverage"),
        "acute_load": data.get("acuteLoad"),
        "factor_feedback": {
            "sleep": data.get("sleepScoreFactorFeedback"),
            "recovery_time": data.get("recoveryTimeFactorFeedback"),
            "hrv": data.get("hrvFactorFeedback"),
            "stress_history": data.get("stressHistoryFactorFeedback"),
            "acwr": data.get("acwrFactorFeedback"),
        },
    }


def _readiness_for(day: date) -> dict[str, Any]:
    iso = day.isoformat()
    return _shape_readiness(day, _safe(lambda g: g.get_training_readiness(iso)))


def training_readiness(date_: str | None = None) -> dict[str, Any]:
    return latest(_readiness_for, lambda r: r["score"] is not None, date_)


def recovery_time(date_: str | None = None) -> dict[str, Any]:
    """Hours until recovered, from Training Readiness ``recoveryTime`` (minutes)."""
    r = training_readiness(date_)
    latest_raw = _safe(lambda g: g.get_activities(0, 1))
    return {
        "requested_date": r["requested_date"],
        "data_date": r["data_date"],
        "stale": r["stale"],
        "hours_until_recovered": r.get("recovery_hours"),
        "fully_recovered": (r["recovery_hours"] <= 0) if r.get("recovery_hours") is not None
        else None,
        "from_activity": summarize_activity(latest_raw[0])
        if isinstance(latest_raw, list) and latest_raw
        else None,
        **({"note": r["note"]} if r.get("note") else {}),
    }


# ----- training status, load, load focus -----------------------------------------


def _shape_status(day: date, data: Any) -> dict[str, Any]:
    data = data if isinstance(data, dict) else {}
    status_map = pick(data, "mostRecentTrainingStatus.latestTrainingStatusData") or {}
    entries = [e for e in status_map.values() if isinstance(e, dict)] if isinstance(
        status_map, dict
    ) else []
    primary = next((e for e in entries if e.get("primaryTrainingDevice")), entries[0] if entries
                   else {})
    acute = primary.get("acuteTrainingLoadDTO") or {}
    balance_map = pick(data, "mostRecentTrainingLoadBalance.metricsTrainingLoadBalanceDTOMap") or {}
    balances = [b for b in balance_map.values() if isinstance(b, dict)] if isinstance(
        balance_map, dict
    ) else []
    focus = next((b for b in balances if b.get("primaryTrainingDevice")), balances[0] if balances
                 else {})
    return {
        "date": day.isoformat(),
        "training_status": primary.get("trainingStatus"),
        "status_feedback": primary.get("trainingStatusFeedbackPhrase"),
        "fitness_trend": primary.get("fitnessTrend"),
        "acute_load": acute.get("dailyTrainingLoadAcute"),
        "chronic_load": acute.get("dailyTrainingLoadChronic"),
        "acwr": acute.get("dailyAcuteChronicWorkloadRatio"),
        "acwr_status": acute.get("acwrStatus"),
        "load_focus": {
            "aerobic_low": focus.get("monthlyLoadAerobicLow"),
            "aerobic_low_target": [focus.get("monthlyLoadAerobicLowTargetMin"),
                                   focus.get("monthlyLoadAerobicLowTargetMax")],
            "aerobic_high": focus.get("monthlyLoadAerobicHigh"),
            "aerobic_high_target": [focus.get("monthlyLoadAerobicHighTargetMin"),
                                    focus.get("monthlyLoadAerobicHighTargetMax")],
            "anaerobic": focus.get("monthlyLoadAnaerobic"),
            "anaerobic_target": [focus.get("monthlyLoadAnaerobicTargetMin"),
                                 focus.get("monthlyLoadAnaerobicTargetMax")],
            "feedback": focus.get("trainingBalanceFeedbackPhrase"),
        }
        if focus
        else None,
    }


def training_load(date_: str | None = None) -> dict[str, Any]:
    """Training status, acute/chronic load + ACWR, and 4-week load focus."""
    return latest(
        _status_for,
        lambda r: r["training_status"] is not None or r["acute_load"] is not None,
        date_,
    )


def _status_for(day: date) -> dict[str, Any]:
    iso = day.isoformat()
    return _shape_status(day, _safe(lambda g: g.get_training_status(iso)))


# ----- race predictor --------------------------------------------------------------


def race_predictor() -> dict[str, Any]:
    data = _first(_safe(lambda g: g.get_race_predictions()))
    data = data if isinstance(data, dict) else {}
    return {
        "date": str(data.get("calendarDate") or "")[:10] or None,
        "predicted_s": {
            "5k": data.get("time5K"),
            "10k": data.get("time10K"),
            "half_marathon": data.get("timeHalfMarathon"),
            "marathon": data.get("timeMarathon"),
        },
        "note": "Garmin's road-race predictions from VO2 max and recent training. They do "
        "not model trail or ultra efforts.",
    }
