"""Aquaculture domain features: toxic ammonia, oxygen saturation, rates of change."""
from __future__ import annotations

import numpy as np
import pandas as pd

ROC_LAG = 4  # samples = 1 hour at 15-minute sampling


def do_saturation_mg_l(temp_c):
    """Freshwater DO saturation at sea level (mg/L). Altitude and salinity ignored."""
    t = np.asarray(temp_c, dtype=float)
    return 14.652 - 0.41022 * t + 0.0079910 * t**2 - 0.000077774 * t**3


def unionized_ammonia_fraction(ph, temp_c):
    """Fraction of total ammonia nitrogen present as toxic NH3 (Emerson et al., 1975)."""
    ph = np.asarray(ph, dtype=float)
    t = np.asarray(temp_c, dtype=float)
    pka = 0.09018 + 2729.92 / (t + 273.15)
    return 1.0 / (1.0 + 10.0 ** (pka - ph))


def add_domain_features(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    t = out["temperature"].to_numpy(float)
    out["nh3_unionized"] = out["ammonia_tan"].to_numpy(float) * unionized_ammonia_fraction(out["ph"].to_numpy(float), t)
    out["do_sat_pct"] = 100.0 * out["dissolved_oxygen"].to_numpy(float) / do_saturation_mg_l(t)
    if "pond_id" in out.columns:
        g = out.groupby("pond_id", sort=False)
        out["do_roc_1h"] = g["dissolved_oxygen"].diff(ROC_LAG)
        out["temp_roc_1h"] = g["temperature"].diff(ROC_LAG)
    else:
        out["do_roc_1h"] = out["dissolved_oxygen"].diff(ROC_LAG)
        out["temp_roc_1h"] = out["temperature"].diff(ROC_LAG)
    out[["do_roc_1h", "temp_roc_1h"]] = out[["do_roc_1h", "temp_roc_1h"]].fillna(0.0)
    return out