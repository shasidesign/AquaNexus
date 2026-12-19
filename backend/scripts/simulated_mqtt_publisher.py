"""Publish clearly marked local test telemetry through the gateway outbox."""
import argparse
import time

from app.gateway_client import GatewayClient, GatewayConfig


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, default=1)
    parser.add_argument("--interval", type=float, default=1.0)
    args = parser.parse_args()
    if args.count < 1 or args.interval < 0:
        parser.error("count must be positive and interval cannot be negative")

    client = GatewayClient(GatewayConfig.from_env())
    client.start()
    try:
        for sequence in range(args.count):
            client.enqueue_readings([{
                "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "temperature": 28.0,
                "dissolved_oxygen": 6.0,
                "ph": 7.7,
                "ammonia_tan": 0.4,
            }], sequence_number=sequence, simulated=True)
            time.sleep(args.interval)
        if not client.flush(timeout=60):
            raise SystemExit("Timed out waiting for MQTT publish confirmations; outbox remains persisted")
    finally:
        client.close()


if __name__ == "__main__":
    main()
