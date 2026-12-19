# Level 6 Validation Report

- **Python environment**: `.venv\Scripts\python.exe` is `Python 3.11.9` on host; sandbox `Unable to create process` occurred only because the Windows Store base interpreter resides outside the sandbox root. — **VERIFIED**
- **Web test environment**: Host Node `v22.23.5` / npm `10.9.9` passes all 6 Vitest files (`17/17`), `tsc -b`, `oxlint`, and `vite build` with zero lockfile changes (`ERR_REQUIRE_ESM` occurred only under Node `22.11.0`, which predates default `require(esm)` in `22.12+`). — **VERIFIED**
- **Virtual sensor & MQTT pipeline**: Verified via [`virtual_sensor_simulator.py`](../backend/scripts/virtual_sensor_simulator.py), [`test_level6_validation.py`](../backend/tests/test_level6_validation.py), and live EMQX TLS 1.3 handshake (`127.0.0.1:8883`). — **VERIFIED**
- **Recorded dataset replay**: Verified via [`replay_dataset.py`](../backend/scripts/replay_dataset.py) on Udanor et al. (2022) `IoTpond1.csv` (see [`dataset-validation.md`](dataset-validation.md)). — **PARTIALLY VERIFIED** *(public unlabelled benchmark CSV)*
- **Physical sensors, live farm & external SMTP/Expo Push**: — **NOT VERIFIED**

**Decision**: `LEVEL 6 SOFTWARE-READY, PHYSICAL VALIDATION PENDING`
