# Evaluation protocol

Question: does the false-alarm rate fall as the system sees more of a pond's history, without missed critical events?

1. Simulate N ponds for D days. Each pond has its own normal.
2. Hold out the final 21 days as the test window.
3. Calibrate each pond on its first H days (H = 1, 3, 7, 14, 30). Same test window for every H.
4. Compare: fixed thresholds, raw detector, calibrated detector, calibrated detector with verification.
5. Metrics are event-level: event recall, alert precision, false alarms per pond-week, missed critical events, detection delay.
6. Average over seeds. Develop on seeds 0 to 2. Report on fresh seeds.
7. Never change the simulator or thresholds to improve a plot. If something looks wrong, find the cause and write it in decisions.md.
8. Report simulated and real-data results in separate tables.