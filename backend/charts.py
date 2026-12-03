"""Matplotlib charts for the dashboard. Each function returns PNG bytes.

Uses the object-oriented Figure API (not pyplot) so it is safe inside a multi-threaded web server.
"""
import io
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import numpy as np
from matplotlib.figure import Figure
import matplotlib.dates as mdates
from matplotlib.patches import Rectangle

from . import config

TZ = ZoneInfo(config.DISPLAY_TZ)
BLUE, ORANGE, RED, GREEN, PURPLE, GREY = "#2b7de9", "#f0a020", "#d9534f", "#3aa56a", "#8e5bd6", "#8a94a6"


def _dt(ts):
    return [datetime.fromtimestamp(t, TZ) for t in ts]


def _png(fig):
    buf = io.BytesIO()
    fig.savefig(buf, format="png", bbox_inches="tight", dpi=110)
    return buf.getvalue()


def _style(ax):
    ax.grid(True, alpha=0.25)
    ax.spines["top"].set_visible(False)


def empty_chart(message="No data yet"):
    fig = Figure(figsize=(9, 3.2))
    ax = fig.subplots()
    ax.axis("off")
    ax.text(0.5, 0.5, message, ha="center", va="center", fontsize=13, color=GREY)
    return _png(fig)


def _time_axis(ax, hours):
    fmt = "%H:%M" if hours <= 36 else "%d %b"
    ax.xaxis.set_major_formatter(mdates.DateFormatter(fmt, tz=TZ))
    ax.xaxis.set_major_locator(mdates.AutoDateLocator(tz=TZ, maxticks=8))


def temp_chart(rows, weather_rows, pred, hours):
    if not rows:
        return empty_chart("No readings yet. Waiting for the ESP32 to post data.")
    x = _dt([r["ts"] for r in rows])
    y = [r["temp"] for r in rows]
    fig = Figure(figsize=(9, 3.8))
    ax = fig.subplots()
    ax.axhspan(18, config.TEMP_WARN_HIGH, color=GREEN, alpha=0.07, label="normal range")
    ax.axhline(config.TEMP_WARN_HIGH, color=ORANGE, ls="--", lw=1, label=f"warning {config.TEMP_WARN_HIGH:.0f} °C")
    ax.axhline(config.TEMP_CRIT_HIGH, color=RED, ls="--", lw=1, label=f"critical {config.TEMP_CRIT_HIGH:.0f} °C")
    ax.plot(x, y, color=BLUE, lw=1.8, label="room temperature")
    if pred and pred.get("ready"):
        t_end = x[-1] + timedelta(minutes=pred["horizon_min"])
        ax.plot([x[-1], t_end], [y[-1], pred["temp_pred"]], color=PURPLE, ls=":", marker="o", ms=4,
                label=f"forecast +{pred['horizon_min']} min")
    ax.set_ylabel("room °C")
    lo, hi = min(y + [18]), max(y + [config.TEMP_WARN_HIGH + 1])
    ax.set_ylim(lo - 0.5, hi + 1.0)
    if weather_rows:
        w = [r for r in weather_rows if r["temp"] is not None]
        if w:
            ax2 = ax.twinx()
            ax2.plot(_dt([r["ts"] for r in w]), [r["temp"] for r in w], color=GREY, lw=1.2, alpha=0.8, label="outside °C")
            ax2.set_ylabel("outside °C", color=GREY)
            ax2.grid(False)
            h1, l1 = ax.get_legend_handles_labels(); h2, l2 = ax2.get_legend_handles_labels()
            ax.legend(h1 + h2, l1 + l2, loc="upper center", bbox_to_anchor=(0.5, -0.14), fontsize=8, ncol=6, frameon=False)
    else:
        ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.14), fontsize=8, ncol=5, frameon=False)
    _style(ax); _time_axis(ax, hours)
    ax.set_title(f"Room temperature, last {hours:g} h")
    return _png(fig)


def humidity_chart(rows, hours):
    if not rows:
        return empty_chart("No readings yet.")
    x = _dt([r["ts"] for r in rows])
    rh = [r["rh"] for r in rows]
    dp = [r["dew_point"] if r["dew_point"] is not None else np.nan for r in rows]
    fig = Figure(figsize=(9, 3.4))
    ax = fig.subplots()
    ax.axhspan(40, config.RH_WARN_HIGH, color=GREEN, alpha=0.08, label="RH target 40-60 %")
    ax.plot(x, rh, color=BLUE, lw=1.6, label="relative humidity %")
    ax.set_ylabel("RH %")
    ax.set_ylim(min(rh + [20]) - 5, max(rh + [70]) + 5)
    ax2 = ax.twinx()
    ax2.plot(x, dp, color=ORANGE, lw=1.4, label="dew point °C")
    ax2.axhspan(config.DEW_LOW, config.DEW_HIGH, color=ORANGE, alpha=0.06)
    ax2.set_ylabel("dew point °C", color=ORANGE); ax2.grid(False)
    h1, l1 = ax.get_legend_handles_labels(); h2, l2 = ax2.get_legend_handles_labels()
    ax.legend(h1 + h2, l1 + l2, loc="upper left", fontsize=8, ncol=3)
    _style(ax); _time_axis(ax, hours)
    ax.set_title(f"Humidity and dew point, last {hours:g} h")
    return _png(fig)


def envelope_chart(rows):
    if not rows:
        return empty_chart("No readings yet.")
    t = np.array([r["temp"] for r in rows]); h = np.array([r["rh"] for r in rows])
    ts = np.array([r["ts"] for r in rows])
    fig = Figure(figsize=(5.4, 4.4))
    ax = fig.subplots()
    ax.add_patch(Rectangle(
        (15, 20), 17, 60, color=ORANGE, alpha=0.08, label="wider allowable range"))
    ax.add_patch(Rectangle(
        (18, 40), 9, 20, color=GREEN, alpha=0.15, label="typical target (18-27 °C, 40-60 %)"))
    sc = ax.scatter(t, h, c=(ts - ts.min()) / max(ts.max() - ts.min(), 1), cmap="viridis", s=12)
    ax.scatter([t[-1]], [h[-1]], color=RED, s=60, zorder=5, label="latest")
    ax.set_xlim(min(12, t.min() - 1), max(36, t.max() + 1)); ax.set_ylim(10, 90)
    ax.set_xlabel("temperature °C"); ax.set_ylabel("relative humidity %")
    ax.set_title("Operating envelope"); ax.legend(fontsize=7, loc="upper left")
    fig.colorbar(sc, ax=ax, label="older -> newer", ticks=[])
    _style(ax)
    return _png(fig)


def hourly_chart(rows):
    if len(rows) < 30:
        return empty_chart("Need a bit more data for an hour-of-day profile.")
    hours = np.array([datetime.fromtimestamp(r["ts"], TZ).hour for r in rows])
    t = np.array([r["temp"] for r in rows]); h = np.array([r["rh"] for r in rows])
    hs = [k for k in range(24) if (hours == k).any()]
    mean_t = [t[hours == k].mean() for k in hs]
    lo = [t[hours == k].min() for k in hs]; hi = [t[hours == k].max() for k in hs]
    mean_h = [h[hours == k].mean() for k in hs]
    fig = Figure(figsize=(5.8, 4.0))
    ax = fig.subplots()
    ax.fill_between(hs, lo, hi, color=BLUE, alpha=0.15, label="min-max")
    ax.plot(hs, mean_t, color=BLUE, marker="o", ms=3, label="mean temp °C")
    ax.set_xlabel("hour of day (local)"); ax.set_ylabel("°C"); ax.set_xticks(range(0, 24, 3))
    ax2 = ax.twinx()
    ax2.plot(hs, mean_h, color=ORANGE, marker="s", ms=3, label="mean RH %")
    ax2.set_ylabel("RH %", color=ORANGE); ax2.grid(False)
    h1, l1 = ax.get_legend_handles_labels(); h2, l2 = ax2.get_legend_handles_labels()
    ax.legend(h1 + h2, l1 + l2, fontsize=7, loc="upper left")
    ax.set_title("Typical day (all stored data)"); _style(ax)
    return _png(fig)


def forecast_chart(weather):
    if not weather or not weather.get("hourly", {}).get("ts"):
        return empty_chart("Weather forecast unavailable right now.")
    now = datetime.now(TZ).timestamp()
    hr = weather["hourly"]
    idx = [i for i, t in enumerate(hr["ts"]) if now - 3600 <= t <= now + 24 * 3600]
    if not idx:
        return empty_chart("Weather forecast unavailable right now.")
    x = _dt([hr["ts"][i] for i in idx])
    temp = [hr["temp"][i] for i in idx]
    rain = [hr["rain_prob"][i] if hr["rain_prob"] and hr["rain_prob"][i] is not None else 0 for i in idx]
    fig = Figure(figsize=(5.8, 4.0))
    ax = fig.subplots()
    ax2 = ax.twinx()
    ax2.bar(x, rain, width=0.03, color=BLUE, alpha=0.25, label="rain probability %")
    ax2.set_ylim(0, 100); ax2.set_ylabel("rain %", color=BLUE); ax2.grid(False)
    ax.plot(x, temp, color=ORANGE, lw=2, label="outside °C")
    ax.set_ylabel("°C"); ax.set_zorder(ax2.get_zorder() + 1); ax.patch.set_visible(False)
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%H:%M", tz=TZ))
    ax.xaxis.set_major_locator(mdates.AutoDateLocator(tz=TZ, maxticks=6))
    ax.set_title("Outside forecast, next 24 h (Open-Meteo)"); _style(ax)
    return _png(fig)
