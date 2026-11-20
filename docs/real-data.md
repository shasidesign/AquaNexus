# Real-data evaluation (Stage 10b)

Goal: test the engine on a series that the simulator did not generate, and report it separately from the simulated results.

## Dataset
Udanor et al., "An internet of things labelled dataset for aquaponics fish pond water quality monitoring system",
Data in Brief 43 (2022) 108400, doi 10.1016/j.dib.2022.108400. Licence: CC BY 4.0.
Kaggle name: "Sensor Based Aquaponics Fish Pond Datasets" (a free Kaggle account may be needed to download).

What the paper says about it (check against the files after download):
- 12 files, IoT_pond1.csv to IoT_pond12.csv. Columns: created_at, entry_id, Temperature(C), Turbidity(NTU),
  Dissolved Oxygen(mg/l), pH, Ammonia (mg/l), Nitrate(mg/l), Length(cm), Weight(g).
- Small indoor tarpaulin aquaponics ponds (about 2 x 1 x 1 m) with African catfish, ESP32 sensors, uploaded to ThingSpeak about every 5 seconds.
- Ammonia and nitrate come from gas sensor modules suspended above the water, not from a water-chemistry probe.

Consequences for what you may claim:
- Indoor recirculating tanks have weak or no daily cycles. This is not an outdoor earthen pond. Do not generalise.
- The ammonia column is a proxy. The engine's un-ionized ammonia feature assumes total ammonia nitrogen, so treat it as indicative only.
- There are no incident labels. Alerts on the real data cannot be scored as right or wrong without inspecting them.

## What the first real file showed (IoTpond1.csv, from your own run)
- 11,153 bins of 15 minutes, 2021-06-19 to 2021-10-13 (about 116 days), but 54.6% of bins have no readings (long outages).
- Dissolved oxygen: 4.8% of bins outside 0 to 25 mg/L. pH: 0.3% outside 0 to 14.
- Ammonia: mean around 138 million, 13% outside the valid range, 2% stuck. The gas-sensor column is mostly unusable as a number.
- Files in your download: IoTpond1.csv, IoTPond2.csv to IoTPond12.csv (no pond 5). IoTPond10 is empty and IoTPond11/12 are tiny, so they are skipped.

What the code does about it:
- Readings outside the physical range are treated as sensor faults and are never used for training (engine.fit).
- Calibration and test windows are chosen from days that have usable oxygen data (at least 50% of bins), so an outage cannot become the "first 7 days".
- Pond-weeks are counted from observed days only.

## Steps
1. Download the dataset and put the CSV files in a folder called `data` in the project root. Do not commit them: `Add-Content .gitignore "data/"`.
2. Look at one file first:
   ```
   Get-Content data\IoT_pond1.csv -TotalCount 4
   ```
3. Run (from `ml`, venv active):
   ```
   python run_real.py --files "..\data\IoT_pond*.csv" --histories 1 3 7 --test-days 14
   ```
   Add `--max-days 40` if the files are very large.

## Reading the output
- Quality report per pond: share of missing, impossible and stuck readings per channel. Real sensors fail more than the simulator does; write down what you see.
- Table A (real data as-is, no labels): water alerts per pond-week for fixed thresholds vs the calibrated engine, plus sensor alerts per pond-week (how much of the stream is unusable).
  Fewer alerts is not automatically better. Plot a few alerts and decide by eye whether each looks like a real event.
- Table B (real data plus injected anomalies): recall and delay on events we injected, and "unexplained" alerts (alerts away from every injected event; they may be real incidents or noise).
  This measures sensitivity to simulator-style events on a real background, nothing more.
- Report Table A and Table B in separate tables. Never average them with the simulated results.

## Template for the decision log (fill in with your numbers, only what you measured)
```
- Stage 10b: Real data = Udanor et al. 2022 aquaponics ponds (n ponds used: __, test window 14 days, history 1/3/7 days).
  Table A: fixed thresholds __ water alerts per pond-week; calibrated engine __ (iforest) / __ (autoencoder); sensor alerts __.
  Table B (injected): recall __ (iforest) / __ (autoencoder); unexplained alerts __ per pond-week; missed critical __.
  Caveats: indoor tanks, ammonia is a gas-sensor proxy, no incident labels.
```
