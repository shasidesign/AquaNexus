"""Shared constants and species configuration."""
from __future__ import annotations

from dataclasses import dataclass, field

SAMPLE_MINUTES = 15
SAMPLES_PER_DAY = 24 * 60 // SAMPLE_MINUTES

RAW_CHANNELS = ["temperature", "dissolved_oxygen", "ph", "ammonia_tan"]
DERIVED_CHANNELS = ["nh3_unionized", "do_sat_pct"]
MODEL_CHANNELS = RAW_CHANNELS + DERIVED_CHANNELS

# Hour of day at which each channel's daily sine wave crosses zero going up (peak = +6 h).
DIEL_PHASE_H = {
    "temperature": 9.5,
    "dissolved_oxygen": 10.5,
    "ph": 10.5,
    "do_sat_pct": 10.5,
    "nh3_unionized": 10.0,
}

# Physically plausible sensor ranges. Outside = invalid reading (sensor fault, not water).
VALID_RANGE = {
    "temperature": (0.0, 50.0),
    "dissolved_oxygen": (0.0, 25.0),
    "ph": (0.0, 14.0),
    "ammonia_tan": (0.0, 20.0),
}


@dataclass(frozen=True)
class ChannelPrior:
    """Generic species-level expectation, deliberately wide. Replaced by pond data as it arrives."""

    mean: float
    amp: float    # nominal daily amplitude
    sigma: float  # prior spread (wide on purpose)
    floor: float  # minimum empirical sigma


def _default_priors() -> dict:
    return {
        "temperature": ChannelPrior(28.0, 2.2, 2.0, 0.15),
        "dissolved_oxygen": ChannelPrior(6.0, 1.7, 1.5, 0.20),
        "ph": ChannelPrior(7.8, 0.4, 0.5, 0.04),
        "ammonia_tan": ChannelPrior(0.45, 0.0, 0.4, 0.04),
        "nh3_unionized": ChannelPrior(0.02, 0.008, 0.03, 0.003),
        "do_sat_pct": ChannelPrior(78.0, 22.0, 25.0, 2.5),
    }


@dataclass(frozen=True)
class SpeciesProfile:
    """Species/system limits. Everything species-specific lives here, not in code."""

    name: str = "generic_warm_water_freshwater"
    do_critical: float = 2.0   # mg/L -> immediate alert
    do_warning: float = 4.0    # mg/L
    ph_low: float = 6.5
    ph_high: float = 9.0
    temp_low: float = 20.0
    temp_high: float = 34.0
    nh3_warning: float = 0.05  # mg/L un-ionized
    priors: dict = field(default_factory=_default_priors)