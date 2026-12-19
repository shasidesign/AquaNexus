# Real Aquaculture Dataset Validation

## Source & License
- **Dataset**: Udanor et al., *"An internet of things labelled dataset for aquaponics fish pond water quality monitoring system"*, *Data in Brief* 43 (2022) 108400 (`doi:10.1016/j.dib.2022.108400`).
- **License**: CC BY 4.0.
- **Local files**: `data/archive/IoTpond1.csv`–`IoTPond12.csv` (11 files, no pond 5).
- **Important limits**: Small indoor tarpaulin aquaponics tanks (not earthen ponds); ammonia column is a gas-sensor proxy rather than water TAN; no ground-truth incident labels.

## Reproducible Replay Command
```powershell
.\.venv\Scripts\python.exe backend\scripts\replay_dataset.py --csv data\archive\IoTpond1.csv --max-days 7 --batch-size 96
```
Uses an isolated in-memory SQLite database by default, preserves original timestamps, flags `simulated=True` so historical replay is never mistaken for live telemetry, and reports `quality_report` metrics, ingestion outcomes, and `PondEngine` status.
For multi-pond ML evaluation, see [`docs/real-data.md`](real-data.md) (`ml/run_real.py`).
