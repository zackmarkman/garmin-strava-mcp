"""The training-call rule. Pure functions only, so the rule is easy to test.

Garmin Training Readiness makes the call; Oura can only make it more cautious:
- Oura override → easy, whatever Garmin says: temperature raised, HRV well
  below baseline, or resting heart rate raised.
- Garmin readiness below 50 → easy running only.
- Garmin 50–74 → modify (keep it controlled; no big intensity jump).
- Garmin 75+ → go, unless Oura readiness is under 70, which softens it to modify.
- Garmin missing → modify, never go: a hard day needs Garmin's confirmation.

The thresholds below are the tunable parts.
"""

from __future__ import annotations

from typing import Any

GARMIN_EASY_BELOW = 50
GARMIN_GO_FROM = 75
OURA_SOFT_READINESS_BELOW = 70
TEMP_RAISED_C = 0.5  # Oura temperature_deviation, °C above the personal baseline
HRV_WELL_BELOW_PCT = 15  # last night's HRV at least this % under its own baseline mean
RHR_RAISED_BPM = 5  # lowest sleeping HR at least this many bpm over its baseline mean
MIN_BASELINE_NIGHTS = 14


def oura_overrides(
    temperature_deviation_c: float | None,
    hrv_ms: float | None,
    hrv_baseline_mean: float | None,
    hrv_baseline_n: int,
    rhr: float | None,
    rhr_baseline_mean: float | None,
    rhr_baseline_n: int,
) -> tuple[list[str], list[str]]:
    """Return (override reasons, caveats). Each value is compared with its own baseline."""
    reasons: list[str] = []
    caveats: list[str] = []
    if temperature_deviation_c is not None and temperature_deviation_c >= TEMP_RAISED_C:
        reasons.append(
            f"Oura temperature is raised (+{temperature_deviation_c:.2f} °C, "
            f"threshold +{TEMP_RAISED_C} °C)."
        )
    if hrv_ms is not None and hrv_baseline_mean:
        if hrv_baseline_n < MIN_BASELINE_NIGHTS:
            caveats.append(f"Oura HRV baseline has only {hrv_baseline_n} nights; not applied.")
        else:
            drop = (hrv_baseline_mean - hrv_ms) / hrv_baseline_mean * 100
            if drop >= HRV_WELL_BELOW_PCT:
                reasons.append(
                    f"Oura HRV {hrv_ms:.0f} ms is {drop:.0f}% below its {hrv_baseline_n}-night "
                    f"baseline of {hrv_baseline_mean:.0f} ms."
                )
    if rhr is not None and rhr_baseline_mean:
        if rhr_baseline_n < MIN_BASELINE_NIGHTS:
            caveats.append(
                f"Oura resting HR baseline has only {rhr_baseline_n} nights; not applied."
            )
        elif rhr - rhr_baseline_mean >= RHR_RAISED_BPM:
            reasons.append(
                f"Oura resting HR {rhr:.0f} bpm is {rhr - rhr_baseline_mean:.0f} bpm above its "
                f"baseline of {rhr_baseline_mean:.0f} bpm."
            )
    return reasons, caveats


def training_call(
    garmin_readiness: int | None,
    overrides: list[str],
    oura_readiness: int | None = None,
) -> dict[str, Any]:
    reasons: list[str] = []
    if overrides:
        decision = "easy"
        reasons.extend(overrides)
        if garmin_readiness is not None:
            reasons.append(f"Oura overrides Garmin Training Readiness ({garmin_readiness}).")
    elif garmin_readiness is None:
        decision = "modify"
        reasons.append("Garmin Training Readiness is unavailable, so a hard session is not "
                       "confirmed.")
    elif garmin_readiness < GARMIN_EASY_BELOW:
        decision = "easy"
        reasons.append(f"Garmin Training Readiness {garmin_readiness} is below "
                       f"{GARMIN_EASY_BELOW}: easy running only.")
    elif garmin_readiness < GARMIN_GO_FROM:
        decision = "modify"
        reasons.append(f"Garmin Training Readiness {garmin_readiness} is moderate "
                       f"({GARMIN_EASY_BELOW}–{GARMIN_GO_FROM - 1}).")
    else:
        decision = "go"
        reasons.append(f"Garmin Training Readiness {garmin_readiness} is high.")
        if oura_readiness is not None and oura_readiness < OURA_SOFT_READINESS_BELOW:
            decision = "modify"
            reasons.append(f"Oura readiness {oura_readiness} is under "
                           f"{OURA_SOFT_READINESS_BELOW}, so keep intensity in check.")
    return {"decision": decision, "reasons": reasons}
