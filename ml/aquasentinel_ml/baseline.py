"""The thing we have to beat: fixed-threshold alerting."""
from __future__ import annotations

import numpy as np
import pandas as pd

from .config import SpeciesProfile


def static_threshold_flags(df: pd.DataFrame, species: SpeciesProfile | None = None) -> np.ndarray:
    """df must already contain nh3_unionized (see domain.add_domain_features)."""
    s = species or SpeciesProfile()
    flag = (
        (df["dissolved_oxygen"].to_numpy(float) < s.do_warning)
        | (df["ph"].to_numpy(float) < s.ph_low)
        | (df["ph"].to_numpy(float) > s.ph_high)
        | (df["temperature"].to_numpy(float) < s.temp_low)
        | (df["temperature"].to_numpy(float) > s.temp_high)
        | (df["nh3_unionized"].to_numpy(float) > s.nh3_warning)
    )
    return np.asarray(flag, dtype=bool)