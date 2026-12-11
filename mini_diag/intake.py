"""Closed capture schedules and time alignment of standard OBD intake samples."""
from __future__ import annotations

from bisect import bisect_left
from math import isfinite
from statistics import correlation, median, quantiles

GUIDED = ("keyon", "cold", "maf", "idle", "warm")
PROFILES = {"keyon": 30, "cold": 180, "idle": 120, "drive": 900, "maf": 60, "warm": 120}
CORE = (0x10, 0x0C, 0x10, 0x0B, 0x10, 0x45)
CONTEXT = {"cold": (0x05, 0x0F, 0x33, 0x2C), "idle": (0x05, 0x33, 0x0D, 0x2C, 0x2D),
           "drive": (0x0D, 0x04, 0x05, 0x33), "maf": (),
           "keyon": (0x33, 0x05, 0x42, 0x0F), "warm": (0x05, 0x0F, 0x33, 0x0D, 0x2C, 0x2D)}
ALIGN_SECONDS = 2.5


def schedule(profile, supported):
    if profile == "maf":
        return (0x10,)
    base = tuple(pid for pid in CORE if pid in supported)
    if 0x45 not in supported and 0x11 in supported:
        base += (0x11,)
    return base * 2 + tuple(pid for pid in CONTEXT[profile] if pid in supported)


def overview(samples):
    if not samples:
        return None
    values = [value for _, value in samples]
    duration = samples[-1][0] - samples[0][0]
    return {"count": len(samples), "min": min(values), "max": max(values), "median": median(values),
            "hz": (len(samples) - 1) / duration if duration > 0 else None}


def align(series, tolerance=ALIGN_SECONDS):
    """Nearest independent observations of the same ECU; leave gaps unfilled."""
    maf = series.get("10", ())
    throttle = "45" if series.get("45") else "11"
    targets = ("0B", "0C", throttle, *(pid for pid in ("05", "0F", "2C", "2D") if series.get(pid)))
    prepared = {key: (series.get(key, ()), [t for t, _ in series.get(key, ())]) for key in targets}
    pairs = {key: [] for key in targets}
    rows = []
    for when, airflow in maf:
        row = {"t": when, "10": airflow, "dt_s": {}}
        for key, (samples, stamps) in prepared.items():
            idx = bisect_left(stamps, when)
            choices = samples[max(0, idx-1):idx+1]
            if not choices:
                continue
            stamp, value = min(choices, key=lambda p: abs(p[0]-when))
            if abs(stamp - when) <= tolerance:
                row[key], row["dt_s"][key] = value, round(stamp-when, 3)
                pairs[key].append((airflow, value))
        rows.append(row)
    coefficients = {}
    for key, observations in pairs.items():
        coefficient = None
        if len(observations) >= 3:
            x, y = zip(*observations)
            if min(x) < max(x) and min(y) < max(y):
                coefficient = correlation(x, y)
        coefficients[key] = {"pairs": len(observations), "pearson": coefficient}
    extrema = {"min": min(rows, key=lambda row: row["10"]),
               "max": max(rows, key=lambda row: row["10"])} if rows else {}
    return {"tolerance_s": tolerance, "throttle_pid": throttle, "pairs": coefficients,
            "extrema": extrema, "rows": rows}


def maf_variability(samples):
    """Describe the observed cadence and candidate events. No interpolation."""
    if len(samples) < 3:
        return None
    gap = [b[0]-a[0] for a, b in zip(samples, samples[1:])]
    steps = [abs(b[1]-a[1]) for a, b in zip(samples, samples[1:])]
    cadence = median(gap)
    limit = max(2.0, 4 * median(steps))
    adjacent = [{"t": b[0], "delta_g_s": round(b[1]-a[1], 3), "dt_s": round(dt, 3)}
                for a, b, dt in zip(samples, samples[1:], gap) if 0 < dt <= 2 * cadence]
    jumps = [event for event in adjacent if abs(event["delta_g_s"]) >= limit]
    spikes = [{"t": b[0], "g_s": b[1]} for a, b, c in zip(samples, samples[1:], samples[2:])
              if 0 < b[0]-a[0] <= 2*cadence and 0 < c[0]-b[0] <= 2*cadence and
              abs(b[1]-a[1]) >= limit and abs(b[1]-c[1]) >= limit and abs(c[1]-a[1]) < limit/2]
    p95 = quantiles(gap, n=20, method="inclusive")[-1]
    period = None
    reason = "Nessun picco di autocorrelazione sopra 0,60."
    # Do not infer regular periodicity from sparse or irregular times. All compared
    # pairs must have elapsed times within half a sample of the nominal lag.
    if len(samples) < 30 or cadence <= 0 or p95 > 1.5 * cadence:
        reason = "Campioni insufficienti o cadenza irregolare."
    elif min(v for _, v in samples) == max(v for _, v in samples):
        reason = "Serie costante."
    else:
        # Bound the cost even at the maximum replay size.
        lags = {}
        for lag in range(2, min(len(samples)//3, 240) + 1):
            elapsed = cadence * lag
            stride = max(1, (len(samples) - lag)//1200)
            pairs = [(samples[i][1], samples[i+lag][1]) for i in range(0, len(samples)-lag, stride)
                     if abs(samples[i+lag][0]-samples[i][0]-elapsed) <= cadence/2]
            if len(pairs) < max(20, (len(samples)-lag)*.6/stride):
                continue
            x, y = zip(*pairs)
            if min(x) < max(x) and min(y) < max(y):
                lags[lag] = correlation(x, y)
        peaks = [(lag, value) for lag, value in lags.items()
                 if value >= .60 and lag-1 in lags and lag+1 in lags and
                 lags[lag-1] < value >= lags[lag+1]]
        if peaks:
            floor = max(value for _, value in peaks) * .9
            lag, value = next((lag, value) for lag, value in peaks if value >= floor)
            period = {"seconds": cadence*lag, "correlation": value}
            reason = "Periodo candidato da confermare in una seconda acquisizione comparabile."
    return {"interval_median_s": cadence, "interval_p95_s": p95,
            "gaps_over_2x": sum(dt > 2*cadence for dt in gap), "jump_threshold_g_s": limit,
            "jump_count": len(jumps), "spike_count": len(spikes), "jumps": jumps[:30],
            "largest_steps": sorted(adjacent, key=lambda event: abs(event["delta_g_s"]), reverse=True)[:5],
            "spikes": spikes[:30], "candidate_period": period, "period_note": reason}


def voltage_disagreement(adapter, ecu_voltage, max_gap=2.0):
    if adapter is None or ecu_voltage is None or not isfinite(adapter) or not isfinite(ecu_voltage):
        return False
    # Triage threshold, not a vehicle limit. Inputs must be temporally adjacent.
    return abs(adapter - ecu_voltage) > max_gap
