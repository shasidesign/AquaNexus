"""AquaSentinel ML: self-calibrating anomaly detection for pond water quality."""
from .engine import PondEngine
from .simulator import simulate_farm

__all__ = ["PondEngine", "simulate_farm"]
__version__ = "0.1.0"
