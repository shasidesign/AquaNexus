"""Run the engine on real pond CSV files. See docs/real-data.md.

    python run_real.py --files "data/IoT_pond*.csv" --histories 1 3 7 --test-days 14

Table A (real data as-is, NO labels): water alerts per pond-week and sensor alerts per pond-week.
Table B (real data + injected anomalies): recall, unexplained alerts per pond-week, missed critical events.
These are different questions and are never merged into one number.
"""
import argparse
import glob
import zlib
from pathlib import Path

import numpy as np
import pandas as pd

from aquasentinel_ml.baseline import static_threshold_flags
from aquasentinel_ml.config import SAMPLE_MINUTES, SpeciesProfile
from aquasentinel_ml.domain import add_domain_features
from aquasentinel_ml.engine import PondEngine
from aquasentinel_ml.evaluation import evaluate
from aquasentinel_ml.realdata import inject_events, load_sensor_csv, quality_report, select_windows
from aquasentinel_ml.verification import VerificationConfig, build_alerts

METHODS = {
    "static_threshold": None,
    "cal_iforest+verify": dict(detector="iforest"),
    "cal_ae+verify": dict(detector="autoencoder"),
}


def alerts_for(name, spec, cal, test, seed, engines):
    if spec is None:
        flags = static_threshold_flags(add_domain_features(test), SpeciesProfile())
        return build_alerts(test, flags, np.zeros(len(test), bool), VerificationConfig.off())
    if name not in engines:
        engines[name] = PondEngine(**spec, seed=seed).fit(cal)
    return engines[name].process(test, verify=True).alerts


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--files", nargs="+", required=True, help="CSV paths or wildcard patterns")
    ap.add_argument("--histories", nargs="+", type=int, default=[1, 3, 7])
    ap.add_argument("--test-days", type=int, default=14)
    ap.add_argument("--max-days", type=float, default=None, help="use only the first N days of each file")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--out", default="../results")
    a = ap.parse_args()
    pd.set_option("display.width", 220)
    pd.set_option("display.max_columns", 30)

    files = sorted({f for pat in a.files for f in glob.glob(pat)})
    if not files:
        raise SystemExit("No files matched. Check the path and the wildcard.")
    ponds = []
    for f in files:
        try:
            df = load_sensor_csv(f, max_days=a.max_days)
        except (ValueError, pd.errors.EmptyDataError) as exc:
            print(f"\nSKIP {Path(f).name}: {exc}")
            continue
        valid = df.dropna(subset=["dissolved_oxygen"])
        days = (df["timestamp"].max() - df["timestamp"].min()).total_seconds() / 86400
        print(f"\n{Path(f).name}: {len(df)} bins of {SAMPLE_MINUTES} min, {days:.1f} days, {len(valid)} with oxygen data")
        print(quality_report(df).to_string(index=False))
        ponds.append(df)

    rows_a, rows_b = [], []
    for H in a.histories:
        acc = {m: dict(water=0, sensor=0, weeks=0.0, ev=[]) for m in METHODS}
        for df in ponds:
            win = select_windows(df, H, a.test_days)
            if win is None:
                print(f"skip {df['pond_id'].iloc[0]} at H={H}: fewer than {H + a.test_days} days with usable oxygen data")
                continue
            cal, test, test_start, t_end = win
            rng = np.random.default_rng([a.seed, H, zlib.crc32(str(df["pond_id"].iloc[0]).encode())])  # stable across runs
            test_inj, events = inject_events(test, test_start, rng)
            engines = {}
            for name, spec in METHODS.items():
                try:
                    real = alerts_for(name, spec, cal, test, a.seed, engines)
                    inj = alerts_for(name, spec, cal, test_inj, a.seed, engines)
                except ValueError as exc:
                    print(f"skip {df['pond_id'].iloc[0]} / {name} at H={H}: {exc}")
                    continue
                weeks = a.test_days / 7
                acc[name]["water"] += int((real["kind"] == "water").sum())
                acc[name]["sensor"] += int((real["kind"] == "sensor").sum())
                acc[name]["weeks"] += weeks
                acc[name]["ev"].append(evaluate(inj, events, window=(test_start, t_end), n_ponds=1))
        for name, v in acc.items():
            if v["weeks"] == 0:
                continue
            rows_a.append({"history_days": H, "method": name, "ponds": len(v["ev"]),
                           "water_alerts_per_pond_week": round(v["water"] / v["weeks"], 2),
                           "sensor_alerts_per_pond_week": round(v["sensor"] / v["weeks"], 2)})
            ev = pd.DataFrame(v["ev"])
            rows_b.append({"history_days": H, "method": name, "injected_events": int(ev["n_events"].sum()),
                           "recall": round(ev["detected"].sum() / max(1, ev["n_events"].sum()), 3),
                           "unexplained_alerts_per_pond_week": round(ev["false_alarms"].sum() / v["weeks"], 2),
                           "missed_critical": int(ev["missed_critical"].sum()),
                           "median_delay_min": round(float(ev["median_delay_min"].median()), 1)})
    A, B = pd.DataFrame(rows_a), pd.DataFrame(rows_b)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    A.to_csv(out / "real_unlabeled.csv", index=False)
    B.to_csv(out / "real_injected.csv", index=False)
    print("\nTABLE A: real data as-is (no labels; fewer alerts is not automatically better)")
    print(A.to_string(index=False))
    print("\nTABLE B: real data + injected anomalies (unexplained = alerts away from every injected event)")
    print(B.to_string(index=False))
    print(f"\nSaved to {out.resolve()}")


if __name__ == "__main__":
    main()
