"""Run the Level 2 simulated acceptance comparison with explicit parameters."""
from __future__ import annotations

import argparse

import pandas as pd

from aquasentinel_ml.experiment import run_experiment


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seeds", nargs="+", type=int, default=[2026, 2027, 2028])
    parser.add_argument("--ponds", type=int, default=4)
    parser.add_argument("--days", type=int, default=45)
    parser.add_argument("--histories", nargs="+", type=int, default=[1, 3, 7, 14])
    parser.add_argument("--test-days", type=int, default=21)
    parser.add_argument("--out", default="results/level2-evaluation")
    args = parser.parse_args()
    methods = {
        "static_threshold": None,
        "cal_iforest+verify": {"engine": {"detector": "iforest", "mode": "calibrated"}, "verify": True},
        "cal_ae+verify": {"engine": {"detector": "autoencoder", "mode": "calibrated"}, "verify": True},
    }
    summary = run_experiment(seeds=tuple(args.seeds), n_ponds=args.ponds, days=args.days,
                             out_dir=args.out, histories=tuple(args.histories),
                             test_days=args.test_days, methods=methods)
    columns = ["history_days", "method", "recall", "precision", "fp_per_pond_week",
               "missed_critical", "mean_delay_min", "median_delay_min"]
    pd.set_option("display.max_columns", len(columns))
    print(summary[columns].round(3).to_string(index=False))


if __name__ == "__main__":
    main()
