"""Synthetic server-room data, so the models can be trained before real data exists.

The simulation is a simple physical story, not real measurements:
  * an AC unit cools the room and switches on/off around a setpoint (sawtooth temperature)
  * the IT load is higher in working hours, with random batch-job spikes
  * occasional COOLING FAILURES (AC off, temperature ramps up) and PARTIAL failures (weak AC)
  * humidity follows the outside humidity and drops while the AC runs
Say clearly in your report that this data is synthetic and how it was generated.
Run directly:  python ml/generate_synthetic_data.py
"""
import pathlib

import numpy as np
import pandas as pd

ROOT = pathlib.Path(__file__).resolve().parents[1]


def generate(days=120, seed=42, start="2025-01-06 00:00"):
    rng = np.random.default_rng(seed)
    n = days * 1440
    idx = pd.date_range(start, periods=n, freq="min")
    hour = idx.hour.values + idx.minute.values / 60.0
    weekday = idx.weekday.values
    day = np.arange(n) // 1440

    # Outside weather: daily cycle + slow seasonal swing + day-to-day offset
    day_off = rng.normal(0, 2.5, days)
    season = 4.0 * np.sin(2 * np.pi * np.arange(days) / 120.0)
    out_t = 27 + 7 * np.sin(2 * np.pi * (hour - 9) / 24) + day_off[day] + season[day] + rng.normal(0, 0.2, n)
    out_rh = np.clip(60 - 1.8 * (out_t - 27) + rng.normal(0, 3, days)[day] + rng.normal(0, 1, n), 15, 98)

    # IT load
    work = ((hour >= 9) & (hour < 19) & (weekday < 5)).astype(float)
    load = 0.9 + 0.3 * work + rng.normal(0, 0.03, n)

    # Event schedule
    ac_factor = np.ones(n)     # 1 = healthy AC, 0 = off, between = weak
    extra = np.zeros(n)        # extra heat (deg C per minute)
    event = np.zeros(n, dtype=int)  # 0 none, 1 partial failure, 2 full failure, 3 load spike
    for d in range(days):
        base = d * 1440
        if rng.random() < 0.5:                       # full cooling failure
            dur = int(rng.integers(30, 81))
            s = base + int(rng.integers(0, 1440 - dur))
            ac_factor[s:s + dur] = 0.0
            extra[s:s + dur] += rng.uniform(0.03, 0.09)
            event[s:s + dur] = 2
        if rng.random() < 0.25:                      # partial failure
            dur = int(rng.integers(40, 121))
            s = base + int(rng.integers(0, 1440 - dur))
            ac_factor[s:s + dur] = np.minimum(ac_factor[s:s + dur], rng.uniform(0.3, 0.6))
            extra[s:s + dur] += rng.uniform(0.0, 0.03)
            event[s:s + dur] = np.where(event[s:s + dur] == 2, 2, 1)
        for _ in range(rng.poisson(3)):              # harmless load spikes
            dur = int(rng.integers(10, 31))
            s = base + int(rng.integers(0, 1440 - dur))
            extra[s:s + dur] += rng.uniform(0.02, 0.05)
            event[s:s + dur] = np.where(event[s:s + dur] == 0, 3, event[s:s + dur])

    # Room simulation
    T, ac, rh_s = 23.2, False, 48.0
    temp = np.empty(n)
    rh = np.empty(n)
    ac_on = np.zeros(n, dtype=bool)
    proc = rng.normal(0, 0.02, n)
    rh_noise = rng.normal(0, 0.15, n)
    for i in range(n):
        heat = 0.035 * load[i] + 0.003 * (out_t[i] - T) + extra[i]
        if ac_factor[i] == 0.0:
            ac = False
        elif T > 24.0:
            ac = True
        elif T < 22.2:
            ac = False
        cool = 0.14 * ac_factor[i] if ac else 0.0
        T = min(T + heat - cool + proc[i], 45.0)
        target_rh = 46 + 0.18 * (out_rh[i] - 55) - 1.0 * (T - 23) - (2.5 if ac else 0.0)
        rh_s += (target_rh - rh_s) * 0.04 + rh_noise[i]
        temp[i] = T
        rh[i] = rh_s
        ac_on[i] = ac

    df = pd.DataFrame({
        "ts": idx,
        "hour": hour,
        "weekday": weekday,
        "temp": temp + rng.normal(0, 0.08, n),            # sensor noise
        "rh": np.clip(rh + rng.normal(0, 0.4, n), 10, 90),
        "outside_temp": out_t,
        "outside_rh": out_rh,
        "ac_on": ac_on,
        "event": event,
    })
    return df


if __name__ == "__main__":
    out = ROOT / "ml" / "data"
    out.mkdir(parents=True, exist_ok=True)
    d = generate()
    d.to_csv(out / "synthetic.csv", index=False)
    print(f"wrote {len(d):,} rows to {out / 'synthetic.csv'}")
