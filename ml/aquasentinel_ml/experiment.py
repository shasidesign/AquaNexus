"""Learning-curve experiment: does false-alarm rate fall as the system sees more pond history?

Protocol (docs/evaluation-protocol.md): calibrate on the first H days, always test on the same
held-out final window, compare against a fixed-threshold baseline, report event-level metrics.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from .baseline import static_threshold_flags
from .config import SAMPLE_MINUTES, SpeciesProfile
from .domain import add_domain_features
from .engine import PondEngine
from .evaluation import evaluate
from .simulator import simulate_farm
from .verification import VerificationConfig, build_alerts

METHODS = {
    "static_threshold": None,
    "iforest_raw+verify": dict(engine=dict(detector="iforest", mode="raw"), verify=True),
    "cal_iforest_noverify": dict(engine=dict(detector="iforest", mode="calibrated"), verify=False),
    "cal_iforest+verify": dict(engine=dict(detector="iforest", mode="calibrated"), verify=True),
    "cal_ae+verify": dict(engine=dict(detector="autoencoder", mode="calibrated"), verify=True),
}


def run_learning_curve(readings, events, *, histories=(1, 3, 7, 14, 30), test_days=21, methods=None,
                       seed=0, quantile=0.995) -> pd.DataFrame:
    methods = methods or METHODS
    t0, t_end = readings["timestamp"].min(), readings["timestamp"].max()
    test_start = t_end - pd.Timedelta(days=test_days) + pd.Timedelta(minutes=SAMPLE_MINUTES)
    ponds = sorted(readings["pond_id"].unique())
    species, rows = SpeciesProfile(), []
    for H in histories:
        if t0 + pd.Timedelta(days=H) > test_start:
            raise ValueError(f"history {H}d overlaps the held-out test window")
        alerts = {m: [] for m in methods}
        flagged = {m: 0 for m in methods}
        for pond in ponds:
            pdf = readings[readings["pond_id"] == pond].sort_values("timestamp")
            cal = pdf[pdf["timestamp"] < t0 + pd.Timedelta(days=H)].reset_index(drop=True)
            test = pdf[pdf["timestamp"] >= test_start].reset_index(drop=True)
            for name, spec in methods.items():
                if spec is None:
                    flags = static_threshold_flags(add_domain_features(test), species)
                    a = build_alerts(test, flags, np.zeros(len(test), bool), VerificationConfig.off())
                    n_flag = int(flags.sum())
                else:
                    eng = PondEngine(**spec["engine"], seed=seed, quantile=quantile).fit(cal)
                    res = eng.process(test, verify=spec["verify"])
                    a, n_flag = res.alerts, int(res.frame["raw_flag"].sum())
                alerts[name].append(a)
                flagged[name] += n_flag
        for name in methods:
            allal = pd.concat(alerts[name], ignore_index=True) if alerts[name] else pd.DataFrame()
            m = evaluate(allal, events, window=(test_start, t_end), n_ponds=len(ponds))
            rows.append({"history_days": H, "method": name, **m, "raw_flag_samples": flagged[name]})
    return pd.DataFrame(rows)


def run_experiment(seeds=(0, 1, 2), n_ponds=6, days=60, out_dir="results", **kw):
    frames = []
    for s in seeds:
        readings, events, _ = simulate_farm(n_ponds=n_ponds, days=days, seed=s)
        r = run_learning_curve(readings, events, seed=s, **kw)
        r.insert(0, "seed", s)
        frames.append(r)
    full = pd.concat(frames, ignore_index=True)
    summary = full.drop(columns="seed").groupby(["history_days", "method"], sort=False).mean(numeric_only=True).reset_index()
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    full.to_csv(out / "learning_curve_raw.csv", index=False)
    summary.to_csv(out / "learning_curve_summary.csv", index=False)
    (out / "run_config.json").write_text(json.dumps(
        {"seeds": list(seeds), "n_ponds": n_ponds, "days": days, "data": "SIMULATED", **{k: v for k, v in kw.items() if k != "methods"}}, default=list, indent=2))
    try:
        _plot(summary, out / "learning_curve.png")
    except Exception as exc:  # plotting is optional
        print("plot skipped:", exc)
    return summary


def _plot(summary: pd.DataFrame, path: Path) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, axes = plt.subplots(1, 3, figsize=(13, 3.6))
    for ax, (col, title) in zip(axes, [("fp_per_pond_week", "False alarms / pond-week"),
                                       ("recall", "Event recall"), ("missed_critical", "Missed critical events")]):
        for name, g in summary.groupby("method", sort=False):
            ax.plot(g["history_days"], g[col], marker="o", label=name)
        ax.set_title(title); ax.set_xlabel("days of pond history"); ax.grid(alpha=0.3)
    axes[0].legend(fontsize=7)
    fig.suptitle("Learning curve on SIMULATED data (not real-farm evidence)", fontsize=9)
    fig.tight_layout(); fig.savefig(path, dpi=130); plt.close(fig)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--seeds", type=int, default=3)
    p.add_argument("--seed-start", type=int, default=100, help="seeds 0-2 were used during development; default uses fresh ones")
    p.add_argument("--ponds", type=int, default=6)
    p.add_argument("--days", type=int, default=60)
    p.add_argument("--out", default="results")
    a = p.parse_args()
    pd.set_option("display.width", 200); pd.set_option("display.max_columns", 30)
    s = run_experiment(seeds=tuple(range(a.seed_start, a.seed_start + a.seeds)), n_ponds=a.ponds, days=a.days, out_dir=a.out)
    print(s[["history_days", "method", "recall", "precision", "f1", "fp_per_pond_week", "missed_critical", "mean_delay_min"]].round(3).to_string(index=False))


if __name__ == "__main__":
    main()