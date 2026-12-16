"""Headline experiment, mock edition: reserved vs. borrowed slots.

Question: when batch load saturates the node, what does reserving
admission slots for interactive traffic buy, and what does it cost?

Policies compared (CAPACITY=8, RESERVED=2):
  reserved  batch may use at most 6 slots; 2 are always kept for
            interactive requests.
  borrowed  batch may borrow the reserved slots while no interactive
            request is waiting; an interactive request arriving mid-flight
            waits for a batch request to finish (non-preemptive).

Two regimes, because the answer depends on service time and slot count:

  short  CAPACITY=8 RESERVED=2, mock service ~0.84 s (200 ms TTFT +
         20 ms/token x 32), offered 14 req/s for 20 s, 15% interactive.
  long   CAPACITY=6 RESERVED=2, mock service ~2.6 s (200 ms TTFT +
         25 ms/token x 96), offered 3 req/s for 40 s, 15% interactive.

Batch saturates the node in both. Same seed for both policies.

These are mock-backend numbers: they validate the scheduling mechanism and
the measurement harness, not GPU performance. Real-GPU runs land in this
directory with raw CSVs.

Usage: python benchmarks/run_mock_experiment.py [--out-dir DIR]
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INTERACTIVE_FRACTION = 0.15
SLO_TTFT_MS = 1000.0
SEED = 42

REGIMES = {
    "short": {"capacity": 8, "reserved": 2, "rate": 14.0, "duration": 20.0,
              "ttft_ms": 200, "token_ms": 20, "output_tokens": 32},
    "long": {"capacity": 6, "reserved": 2, "rate": 3.0, "duration": 40.0,
             "ttft_ms": 200, "token_ms": 25, "output_tokens": 96},
}


def wait_healthy(url: str, timeout: float = 15.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2) as resp:
                if resp.status == 200:
                    return
        except Exception:
            time.sleep(0.25)
    raise RuntimeError(f"not healthy: {url}")


def percentile(values: list[float], pct: float) -> float:
    if not values:
        return float("nan")
    values = sorted(values)
    idx = min(len(values) - 1, int(round(pct / 100 * (len(values) - 1))))
    return values[idx]


def run_policy(regime_name: str, cfg: dict, borrow: bool, out_dir: Path) -> dict:
    env = dict(os.environ)
    env.pop("http_proxy", None)
    env.pop("https_proxy", None)
    env.pop("HTTP_PROXY", None)
    env.pop("HTTPS_PROXY", None)
    mock = subprocess.Popen(
        [sys.executable, str(ROOT / "mock-backend" / "app.py")],
        env={**env, "MOCK_TTFT_MS": str(cfg["ttft_ms"]),
             "MOCK_TOKEN_MS": str(cfg["token_ms"]),
             "MOCK_OUTPUT_TOKENS": str(cfg["output_tokens"])},
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    gw_env = {
        **env,
        "BACKENDS_JSON": '[{"name":"mock-0","url":"http://localhost:9000","model":"mock"}]',
        "CAPACITY": str(cfg["capacity"]),
        "RESERVED": str(cfg["reserved"]),
        "BATCH_CAN_BORROW_RESERVED": "1" if borrow else "0",
    }
    gateway = subprocess.Popen(
        [sys.executable, "-m", "gateway.app"],
        cwd=ROOT, env=gw_env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        wait_healthy("http://localhost:9000/healthz")
        wait_healthy("http://localhost:8080/healthz")
        csv_path = out_dir / f"mock-{regime_name}-{'borrowed' if borrow else 'reserved'}.csv"
        start = time.monotonic()
        subprocess.run(
            [
                sys.executable, str(ROOT / "loadtest" / "loadtest.py"),
                "--rate", str(cfg["rate"]), "--duration", str(cfg["duration"]),
                "--interactive-fraction", str(INTERACTIVE_FRACTION),
                "--slo-ttft-ms", str(SLO_TTFT_MS),
                "--seed", str(SEED), "--model", "mock",
                "--interactive-max-tokens", str(cfg["output_tokens"]),
                "--batch-max-tokens", str(cfg["output_tokens"]),
                "--interactive-prompt-tokens", "64",
                "--batch-prompt-tokens", "64",
                "--out", str(csv_path),
            ],
            check=True, env=env, capture_output=True, text=True,
        )
        wall = time.monotonic() - start
    finally:
        gateway.terminate()
        mock.terminate()
        gateway.wait(timeout=10)
        mock.wait(timeout=10)

    rows = list(csv.DictReader(open(csv_path)))
    summary: dict = {"regime": regime_name, "config": cfg,
                     "policy": "borrowed" if borrow else "reserved",
                     "wall_seconds": round(wall, 1)}
    for cls in ("interactive", "batch"):
        cls_rows = [r for r in rows if r["traffic_class"] == cls]
        ok = [r for r in cls_rows if r["status"] == "200" and r["ttft_ms"]]
        ttfts = [float(r["ttft_ms"]) for r in ok]
        summary[cls] = {
            "offered": len(cls_rows),
            "ok": len(ok),
            "rejected_or_error": len(cls_rows) - len(ok),
            "ttft_p50_ms": round(percentile(ttfts, 50)),
            "ttft_p95_ms": round(percentile(ttfts, 95)),
            "goodput": round(
                sum(1 for t in ttfts if t <= SLO_TTFT_MS) / len(cls_rows), 3
            ) if cls_rows else None,
            "completed_per_second": round(len(ok) / wall, 2),
        }
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", default=str(ROOT / "benchmarks"))
    parser.add_argument("--regime", choices=["short", "long", "both"],
                        default="both")
    args = parser.parse_args()
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    names = list(REGIMES) if args.regime == "both" else [args.regime]
    results = [
        run_policy(name, REGIMES[name], borrow, out_dir)
        for name in names for borrow in (False, True)
    ]
    print(json.dumps(results, indent=2))
    (out_dir / "mock-headline-summary.json").write_text(
        json.dumps(results, indent=2) + "\n"
    )


if __name__ == "__main__":
    main()
