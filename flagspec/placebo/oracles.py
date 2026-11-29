from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any


def _gammaincc(a: float, x: float) -> float:
    """Upper regularized incomplete gamma Q(a, x) in pure stdlib (for exact chi2 p-values)."""
    if x <= 0.0:
        return 1.0
    if x < a + 1.0:
        # Series representation for P(a, x), return 1 - P
        ap = a
        term = 1.0 / a
        total = term
        for _ in range(1, 300):
            ap += 1.0
            term *= x / ap
            total += term
            if abs(term) < abs(total) * 1e-13:
                break
        p = total * math.exp(-x + a * math.log(x) - math.lgamma(a))
        return max(0.0, min(1.0, 1.0 - p))

    # Lentz continued fraction for Q(a, x)
    b = x + 1.0 - a
    c = 1.0 / 1e-30
    d = 1.0 / b if b != 0 else 1e30
    h = d
    for i in range(1, 300):
        an = -i * (i - a)
        b += 2.0
        d = an * d + b
        if abs(d) < 1e-30:
            d = 1e-30
        c = b + an / c
        if abs(c) < 1e-30:
            c = 1e-30
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 1e-13:
            break
    return max(0.0, min(1.0, math.exp(-x + a * math.log(x) - math.lgamma(a)) * h))


def chi2_p_value(chi2_stat: float, df: int) -> float:
    if df <= 0 or chi2_stat <= 0:
        return 1.0
    return _gammaincc(df / 2.0, chi2_stat / 2.0)


@dataclass
class SRMOracleResult:
    observed: dict[str, int]
    expected_shares: dict[str, float]
    chi2: float
    p_value: float
    flagged: bool
    flagsmith_reported_srm: float | None


@dataclass
class ConservationResult:
    sent_exposures: int
    stored_exposures: int
    sent_conversions: int
    stored_conversions: int
    exposure_conservation_pct: float
    conversion_conservation_pct: float


def evaluate_srm(
    observed: dict[str, int],
    expected_shares: dict[str, float],
    flagsmith_reported_srm: float | None = None,
    alpha: float = 0.001,
) -> SRMOracleResult:
    total = sum(observed.values())
    total_share = sum(expected_shares.values()) or 1.0
    norm_shares = {k: v / total_share for k, v in expected_shares.items() if v > 0}
    chi2 = 0.0
    if total > 0:
        for key, share in norm_shares.items():
            exp_cnt = total * share
            obs_cnt = observed.get(key, 0)
            if exp_cnt > 0:
                chi2 += ((obs_cnt - exp_cnt) ** 2) / exp_cnt
    df = max(1, len(norm_shares) - 1)
    p_val = chi2_p_value(chi2, df)
    return SRMOracleResult(
        observed=observed,
        expected_shares=norm_shares,
        chi2=round(chi2, 4),
        p_value=p_val,
        flagged=(p_val < alpha and total >= 30),
        flagsmith_reported_srm=flagsmith_reported_srm,
    )


def parse_flagsmith_results(results: dict[str, Any], exposures: dict[str, Any]) -> dict[str, Any]:
    """Normalizes Flagsmith's experiment /results/ & /exposures/ payloads across minor versions."""
    variant_exposures: dict[str, int] = {}
    variant_conversions: dict[str, int] = {}
    chance_to_win: dict[str, float] = {}
    lifts: dict[str, float] = {}

    result_data = results.get("results", results)
    if isinstance(result_data, dict):
        result_data = result_data.get("payload", result_data)
    if not isinstance(result_data, dict):
        result_data = {}

    exposure_data = exposures.get("exposures", exposures)
    if isinstance(exposure_data, dict):
        exposure_data = exposure_data.get("payload", exposure_data)
    if not isinstance(exposure_data, dict):
        exposure_data = {}

    # Parse exposures endpoint
    for item in exposure_data.get(
        "variations", exposure_data.get("results", [])
    ) or []:
        key = str(
            item.get("variation_key") or item.get("value") or item.get("key") or "control"
        )
        cnt = int(item.get("exposures", item.get("count", item.get("total", 0))) or 0)
        variant_exposures[key] = max(variant_exposures.get(key, 0), cnt)

    # Parse metrics -> variations from /results/
    exposure_points = exposure_data.get("timeseries", {}).get("points", [])
    result_exposure_points = result_data.get("exposures_timeseries", {}).get(
        "points", []
    )
    for points in (exposure_points, result_exposure_points):
        time_series_counts: dict[str, int] = {}
        for point in points:
            identities = point.get("new_identities", {})
            if isinstance(identities, dict):
                for key, count in identities.items():
                    time_series_counts[key] = time_series_counts.get(key, 0) + int(count or 0)
        for key, count in time_series_counts.items():
            variant_exposures[key] = max(variant_exposures.get(key, 0), count)

    metrics_list = result_data.get("metrics", [])
    if not metrics_list and isinstance(results.get("results"), list):
        metrics_list = results["results"]

    for m in metrics_list:
        variants = m.get("variants")
        if isinstance(variants, dict):
            variations = [
                {
                    "variation_key": key,
                    "exposures": value.get("n"),
                    "sum": value.get("sum"),
                }
                for key, value in variants.items()
                if isinstance(value, dict)
            ]
        else:
            variations = m.get("variations", []) or []
        for v in variations:
            key = str(v.get("variation_key") or v.get("value") or v.get("key") or "control")
            if "exposures" in v or "sample_size" in v or "denominator" in v:
                exp_n = int(
                    v.get("exposures")
                    or v.get("sample_size")
                    or v.get("denominator")
                    or 0
                )
                variant_exposures[key] = max(variant_exposures.get(key, 0), exp_n)
            conv_n = int(
                v.get("conversions")
                or v.get("numerator")
                or v.get("count")
                or v.get("sum")
                or 0
            )
            variant_conversions[key] = conv_n
            if v.get("chance_to_win") is not None:
                chance_to_win[key] = float(v["chance_to_win"])
            elif v.get("probability_to_beat_control") is not None:
                chance_to_win[key] = float(v["probability_to_beat_control"])
            if v.get("lift") is not None:
                lifts[key] = float(v["lift"])
            elif v.get("relative_lift") is not None:
                lifts[key] = float(v["relative_lift"])

    return {
        "variant_exposures": variant_exposures,
        "variant_conversions": variant_conversions,
        "chance_to_win": chance_to_win,
        "lifts": lifts,
        "srm_p_value": result_data.get("srm_p_value", results.get("srm_p_value")),
    }


def evaluate_conservation(
    sent_exposures: int,
    sent_conversions: int,
    parsed: dict[str, Any],
) -> ConservationResult:
    stored_exp = sum(parsed["variant_exposures"].values())
    stored_conv = sum(parsed["variant_conversions"].values())
    exp_pct = (stored_exp / sent_exposures * 100.0) if sent_exposures else 100.0
    conv_pct = (stored_conv / sent_conversions * 100.0) if sent_conversions else 100.0
    return ConservationResult(
        sent_exposures=sent_exposures,
        stored_exposures=stored_exp,
        sent_conversions=sent_conversions,
        stored_conversions=stored_conv,
        exposure_conservation_pct=round(exp_pct, 2),
        conversion_conservation_pct=round(conv_pct, 2),
    )