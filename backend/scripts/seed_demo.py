"""Seed a demo farm through the public HTTP API (so it exercises auth, validation and the engine).

    python scripts/seed_demo.py --url http://localhost:8000

Uploads simulated history, trains each pond's engine, then streams the remaining days so alerts appear.
All rows are flagged is_simulated=true.
"""
import argparse

import httpx
import pandas as pd
from aquasentinel_ml.simulator import simulate_farm


def rows(df):
    return [{"ts": t.isoformat() + "Z", "temperature": None if pd.isna(a) else float(a),
             "dissolved_oxygen": None if pd.isna(b) else float(b), "ph": None if pd.isna(c) else float(c),
             "ammonia_tan": None if pd.isna(d) else float(d)}
            for t, a, b, c, d in zip(df.timestamp, df.temperature, df.dissolved_oxygen, df.ph, df.ammonia_tan)]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://localhost:8000")
    ap.add_argument("--email", default="admin@aquasentinel.local")
    ap.add_argument("--password", default="change-me-please")
    ap.add_argument("--ponds", type=int, default=3)
    ap.add_argument("--days", type=int, default=14)
    ap.add_argument("--history-days", type=int, default=10)
    ap.add_argument("--seed", type=int, default=7)
    a = ap.parse_args()

    c = httpx.Client(base_url=a.url, timeout=120)
    c.post("/auth/register", json={"email": a.email, "password": a.password})  # 201 on first run, 403 afterwards
    r = c.post("/auth/login", data={"username": a.email, "password": a.password})
    r.raise_for_status()
    h = {"Authorization": f"Bearer {r.json()['access_token']}"}

    farm = c.post("/farms", json={"name": "Demo Farm (simulated)"}, headers=h).json()
    readings, events, _ = simulate_farm(n_ponds=a.ponds, days=a.days, seed=a.seed)
    cut = readings["timestamp"].min() + pd.Timedelta(days=a.history_days)
    created = 0
    for sim_id, g in readings.groupby("pond_id"):
        pond = c.post("/ponds", json={"farm_id": farm["id"], "name": f"Pond {sim_id[-2:]}"}, headers=h).json()
        hist, live = g[g.timestamp < cut], g[g.timestamp >= cut]
        for i in range(0, len(hist), 192):
            c.post(f"/ponds/{pond['id']}/readings", json={"readings": rows(hist.iloc[i : i + 192]), "is_simulated": True}, headers=h).raise_for_status()
        c.post(f"/ponds/{pond['id']}/retrain", headers=h)
        for i in range(0, len(live), 96):
            res = c.post(f"/ponds/{pond['id']}/readings", json={"readings": rows(live.iloc[i : i + 96]), "is_simulated": True}, headers=h).json()
            created += res.get("alerts_created", 0)
        print(f"{pond['name']}: {len(hist)} history + {len(live)} live readings")
    print(f"done: {created} alert(s) raised; {int((events.kind == 'anomaly').sum())} true anomalies were injected")


if __name__ == "__main__":
    main()
