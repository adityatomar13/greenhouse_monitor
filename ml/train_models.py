"""Train the two models and save metrics + matplotlib charts.

  Linear regression   : how much will the temperature change in the next 15 minutes?
  Logistic regression : will the room cross the warning temperature within 15 minutes?

Run from the project root:  python ml/train_models.py
Outputs:
  backend/models/model_bundle.joblib   (models + threshold + fill values)
  backend/models/metrics.json
  backend/static/model/*.png           (charts shown on the /model page)
"""
import json
import pathlib
import sys
from datetime import datetime, timezone

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import joblib
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import sklearn
from sklearn.linear_model import LinearRegression, LogisticRegression
from sklearn.metrics import (average_precision_score, confusion_matrix, f1_score, mean_absolute_error,
                             mean_squared_error, precision_recall_curve, precision_score, r2_score,
                             recall_score, roc_auc_score, roc_curve)
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

from backend.features import FEATURES, HORIZON_MIN, WARN_HIGH_C, dew_point, time_features
from ml.generate_synthetic_data import generate

MODEL_DIR = ROOT / "backend" / "models"
CHART_DIR = ROOT / "backend" / "static" / "model"
MODEL_DIR.mkdir(parents=True, exist_ok=True)
CHART_DIR.mkdir(parents=True, exist_ok=True)

plt.rcParams.update({"figure.dpi": 110, "axes.grid": True, "grid.alpha": 0.25,
                     "axes.spines.top": False, "axes.spines.right": False})


def build_frame(df):
    t = df["temp"]
    f = pd.DataFrame(index=df.index)
    f["temp"] = t
    f["rh"] = df["rh"]
    f["dew_point"] = dew_point(t.values, df["rh"].values)
    f["slope_5m"] = (t - t.shift(5)) / 5.0
    f["slope_15m"] = (t - t.shift(15)) / 15.0
    f["outside_temp"] = df["outside_temp"]
    f["outside_rh"] = df["outside_rh"]
    f["delta_out"] = df["outside_temp"] - t
    hs, hc, wk = time_features(df["hour"].values, df["weekday"].values)
    f["hour_sin"], f["hour_cos"], f["is_weekend"] = hs, hc, wk
    # Targets come from the FUTURE (used only as labels, never as features)
    fwd_max = t.iloc[::-1].rolling(HORIZON_MIN, min_periods=HORIZON_MIN).max().iloc[::-1].shift(-1)
    f["y_temp"] = t.shift(-HORIZON_MIN)
    f["y_delta"] = f["y_temp"] - t
    f["y_over"] = (fwd_max > WARN_HIGH_C).astype(float).where(fwd_max.notna())
    f["event"] = df["event"].values
    return f.dropna()


def main():
    print("Generating synthetic data ...")
    df = generate()
    f = build_frame(df)
    n = len(f)
    i1, i2 = int(0.70 * n), int(0.85 * n)      # time-based split, no shuffling
    tr, va, te = f.iloc[:i1], f.iloc[i1:i2], f.iloc[i2:]
    print(f"rows: train {len(tr):,}  val {len(va):,}  test {len(te):,}")

    # ---------------- Linear regression: change in temperature over the next 15 min ------------
    lin = Pipeline([("scale", StandardScaler()), ("lr", LinearRegression())])
    lin.fit(tr[FEATURES].values, tr["y_delta"].values)
    d_pred = lin.predict(te[FEATURES].values)
    y_true = te["y_temp"].values
    y_pred = te["temp"].values + d_pred
    y_persist = te["temp"].values                           # baseline 1: "no change"
    y_trend = te["temp"].values + HORIZON_MIN * te["slope_5m"].values   # baseline 2: extrapolate trend
    rmse = lambda a, b: float(np.sqrt(mean_squared_error(a, b)))
    lin_metrics = {
        "mae": float(mean_absolute_error(y_true, y_pred)),
        "rmse": rmse(y_true, y_pred),
        "r2": float(r2_score(y_true, y_pred)),
        "baseline_persistence_mae": float(mean_absolute_error(y_true, y_persist)),
        "baseline_trend_mae": float(mean_absolute_error(y_true, y_trend)),
    }
    # Same comparison restricted to failure events, where early warning matters most
    fail = te["event"].values >= 1
    if fail.sum() > 50:
        lin_metrics["mae_during_failures"] = float(mean_absolute_error(y_true[fail], y_pred[fail]))
        lin_metrics["baseline_persistence_mae_during_failures"] = float(mean_absolute_error(y_true[fail], y_persist[fail]))
    print("linear:", {k: round(v, 3) for k, v in lin_metrics.items()})

    # ---------------- Logistic regression: will it cross WARN_HIGH_C within 15 min? ---------------
    # Train only on rows that are currently below the threshold: the question is "will it cross?"
    mtr, mva, mte = tr["temp"] <= WARN_HIGH_C, va["temp"] <= WARN_HIGH_C, te["temp"] <= WARN_HIGH_C
    Xtr, ytr = tr.loc[mtr, FEATURES].values, tr.loc[mtr, "y_over"].values
    Xva, yva = va.loc[mva, FEATURES].values, va.loc[mva, "y_over"].values
    Xte, yte = te.loc[mte, FEATURES].values, te.loc[mte, "y_over"].values
    log = Pipeline([("scale", StandardScaler()),
                    ("lr", LogisticRegression(class_weight="balanced", max_iter=2000))])
    log.fit(Xtr, ytr)

    pva = log.predict_proba(Xva)[:, 1]
    prec, rec, thr = precision_recall_curve(yva, pva)
    f1s = 2 * prec[:-1] * rec[:-1] / np.clip(prec[:-1] + rec[:-1], 1e-9, None)
    best = int(np.argmax(f1s))
    threshold = float(thr[best])                            # chosen on validation data only

    pte = log.predict_proba(Xte)[:, 1]
    yhat = (pte >= threshold).astype(int)
    cm = confusion_matrix(yte, yhat, labels=[0, 1])

    # Baseline: simple rate-of-rise rule, threshold also tuned on validation
    sl_va, sl_te = va.loc[mva, "slope_5m"].values, te.loc[mte, "slope_5m"].values
    grid = np.linspace(0.005, 0.2, 80)
    best_s = max(grid, key=lambda s: f1_score(yva, (sl_va > s).astype(int), zero_division=0))
    rule = (sl_te > best_s).astype(int)

    log_metrics = {
        "threshold": threshold,
        "positives_in_test": int(yte.sum()),
        "rows_in_test": int(len(yte)),
        "precision": float(precision_score(yte, yhat, zero_division=0)),
        "recall": float(recall_score(yte, yhat, zero_division=0)),
        "f1": float(f1_score(yte, yhat, zero_division=0)),
        "roc_auc": float(roc_auc_score(yte, pte)),
        "pr_auc": float(average_precision_score(yte, pte)),
        "confusion": cm.tolist(),
        "baseline_rule_slope_threshold": float(best_s),
        "baseline_rule_precision": float(precision_score(yte, rule, zero_division=0)),
        "baseline_rule_recall": float(recall_score(yte, rule, zero_division=0)),
        "baseline_rule_f1": float(f1_score(yte, rule, zero_division=0)),
    }
    print("logistic:", {k: (round(v, 3) if isinstance(v, float) else v) for k, v in log_metrics.items()})

    # ---------------- Save ------------------------------------------------------------------------
    bundle = {
        "features": FEATURES,
        "linreg": lin,
        "logreg": log,
        "threshold": threshold,
        "horizon": HORIZON_MIN,
        "warn_c": WARN_HIGH_C,
        "fill": {"outside_temp": float(f["outside_temp"].median()), "outside_rh": float(f["outside_rh"].median())},
        "trained_at": datetime.now(timezone.utc).isoformat(),
        "sklearn": sklearn.__version__,
    }
    joblib.dump(bundle, MODEL_DIR / "model_bundle.joblib")
    metrics = {"linear": lin_metrics, "logistic": log_metrics, "rows": int(n),
               "trained_at": bundle["trained_at"], "data": "synthetic (simulated server room, 120 days at 1-minute steps)"}
    (MODEL_DIR / "metrics.json").write_text(json.dumps(metrics, indent=2))

    # ---------------- Charts ----------------------------------------------------------------------
    # 1. A failure case from the test period
    cross = np.where((te["event"].values == 2) & (te["temp"].values > WARN_HIGH_C))[0]
    if len(cross):
        c = int(cross[len(cross) // 3])            # a failure that really crossed the warning level
        lo, hi = max(0, c - 100), min(len(te), c + 40)
        seg = te.iloc[lo:hi]
        fig, ax = plt.subplots(figsize=(9, 3.6))
        ax.plot(range(len(seg)), seg["temp"].values, label="temperature")
        ax.axhline(WARN_HIGH_C, color="orange", ls="--", label=f"warning {WARN_HIGH_C:.0f} °C")
        sel = (seg["event"].values == 2)
        ax.fill_between(range(len(seg)), seg["temp"].min(), seg["temp"].max(), where=sel, alpha=0.15,
                        color="red", label="cooling failure")
        pr_seg = np.where(seg["temp"].values <= WARN_HIGH_C,
                          log.predict_proba(seg[FEATURES].values)[:, 1], 1.0)
        ax2 = ax.twinx()
        ax2.plot(range(len(seg)), pr_seg, color="purple", alpha=0.7, label="overheat probability")
        ax2.axhline(threshold, color="purple", ls=":", lw=1)
        ax2.set_ylim(0, 1.05); ax2.set_ylabel("probability"); ax2.grid(False)
        ax.set_xlabel("minutes"); ax.set_ylabel("°C"); ax.set_title("Cooling failure case study (test period)")
        h1, l1 = ax.get_legend_handles_labels(); h2, l2 = ax2.get_legend_handles_labels()
        ax.legend(h1 + h2, l1 + l2, loc="upper left", fontsize=8)
        fig.savefig(CHART_DIR / "case_study.png", bbox_inches="tight"); plt.close(fig)

    # 2. Predicted vs actual
    fig, ax = plt.subplots(figsize=(5.2, 4.6))
    s = np.random.default_rng(0).choice(len(y_true), size=min(4000, len(y_true)), replace=False)
    ax.scatter(y_true[s], y_pred[s], s=5, alpha=0.35)
    lim = [min(y_true.min(), y_pred.min()), max(y_true.max(), y_pred.max())]
    ax.plot(lim, lim, "r--", lw=1, label="perfect")
    ax.set_xlabel(f"actual temperature in {HORIZON_MIN} min (°C)"); ax.set_ylabel("predicted (°C)")
    ax.set_title(f"Linear regression: R² = {lin_metrics['r2']:.3f}"); ax.legend()
    fig.savefig(CHART_DIR / "pred_vs_actual.png", bbox_inches="tight"); plt.close(fig)

    # 3. Residuals vs baseline
    fig, ax = plt.subplots(figsize=(6, 3.8))
    bins = np.linspace(-4, 4, 80)
    ax.hist(y_true - y_pred, bins=bins, alpha=0.65, label=f"linear model (MAE {lin_metrics['mae']:.2f})")
    ax.hist(y_true - y_persist, bins=bins, alpha=0.45, label=f"no-change baseline (MAE {lin_metrics['baseline_persistence_mae']:.2f})")
    ax.set_xlabel("error (°C)"); ax.set_ylabel("count"); ax.set_title("Forecast error vs baseline"); ax.legend(fontsize=8)
    fig.savefig(CHART_DIR / "residuals.png", bbox_inches="tight"); plt.close(fig)

    # 4. Confusion matrix
    fig, ax = plt.subplots(figsize=(4.4, 4))
    ax.imshow(cm, cmap="Blues"); ax.grid(False)
    for (i, j), v in np.ndenumerate(cm):
        ax.text(j, i, f"{v:,}", ha="center", va="center", color="white" if v > cm.max() / 2 else "black")
    ax.set_xticks([0, 1]); ax.set_yticks([0, 1])
    ax.set_xticklabels(["no warning", "warning"]); ax.set_yticklabels(["stays OK", "will overheat"])
    ax.set_xlabel("model says"); ax.set_ylabel("reality"); ax.set_title(f"Confusion matrix (threshold {threshold:.2f})")
    fig.savefig(CHART_DIR / "confusion.png", bbox_inches="tight"); plt.close(fig)

    # 5. ROC + PR
    fig, (a1, a2) = plt.subplots(1, 2, figsize=(9, 3.8))
    fpr, tpr, _ = roc_curve(yte, pte)
    a1.plot(fpr, tpr, label=f"AUC {log_metrics['roc_auc']:.3f}"); a1.plot([0, 1], [0, 1], "k--", lw=1)
    a1.set_xlabel("false positive rate"); a1.set_ylabel("recall"); a1.set_title("ROC curve"); a1.legend()
    p_, r_, _ = precision_recall_curve(yte, pte)
    a2.plot(r_, p_, label=f"AP {log_metrics['pr_auc']:.3f}")
    a2.set_xlabel("recall"); a2.set_ylabel("precision"); a2.set_title("Precision-recall curve"); a2.legend()
    fig.savefig(CHART_DIR / "roc_pr.png", bbox_inches="tight"); plt.close(fig)

    # 6. Coefficients (standardised features, so sizes are comparable)
    fig, (a1, a2) = plt.subplots(1, 2, figsize=(10, 4))
    for ax, model, title in ((a1, lin, "Linear: change in 15 min"), (a2, log, "Logistic: overheat risk")):
        coef = model[-1].coef_.ravel()
        order = np.argsort(np.abs(coef))
        ax.barh(np.array(FEATURES)[order], coef[order], color=["#d9534f" if c < 0 else "#2b7de9" for c in coef[order]])
        ax.set_title(title); ax.set_xlabel("standardised coefficient")
    fig.savefig(CHART_DIR / "coefficients.png", bbox_inches="tight"); plt.close(fig)

    # 7. Sigmoid: probability vs temperature trend (other features at their typical values)
    med = f.loc[f["temp"] <= WARN_HIGH_C, FEATURES].median()
    xs = np.linspace(-0.05, 0.25, 120)
    fig, ax = plt.subplots(figsize=(6.4, 3.8))
    for t0 in (24.0, 25.5, 26.5):
        base = np.tile(med.values, (len(xs), 1))
        base[:, FEATURES.index("temp")] = t0
        base[:, FEATURES.index("slope_5m")] = xs
        base[:, FEATURES.index("slope_15m")] = xs
        base[:, FEATURES.index("delta_out")] = med["outside_temp"] - t0
        ax.plot(xs, log.predict_proba(base)[:, 1], label=f"room at {t0} °C")
    ax.axhline(threshold, color="gray", ls=":", lw=1)
    ax.set_xlabel("temperature trend (°C per minute)"); ax.set_ylabel("P(overheat in 15 min)")
    ax.set_title("Logistic regression sigmoid"); ax.legend(fontsize=8)
    fig.savefig(CHART_DIR / "sigmoid.png", bbox_inches="tight"); plt.close(fig)

    print(f"saved model to {MODEL_DIR / 'model_bundle.joblib'} and charts to {CHART_DIR}")


if __name__ == "__main__":
    main()
