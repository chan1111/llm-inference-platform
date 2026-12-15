"""Open-loop load tester for the gateway.

Arrivals follow a Poisson process at a fixed offered rate, independent of
completions (open loop). Closed-loop testers (fixed concurrency) hide
queueing delay when the system slows down -- coordinated omission -- and
flatter exactly the tail latency this project cares about.

Measures per request: time to first token (streaming), end-to-end latency,
status. Reports percentiles per traffic class plus goodput: the fraction of
interactive requests whose TTFT meets the SLO.

Example:
  python loadtest/loadtest.py --rate 20 --duration 60 \
      --interactive-fraction 0.3 --slo-ttft-ms 1000 --out results.csv
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import random
import statistics
import time
from dataclasses import dataclass

import httpx


@dataclass
class Result:
    traffic_class: str
    status: int
    ttft_ms: float | None
    latency_ms: float


async def one_request(
    client: httpx.AsyncClient,
    url: str,
    api_key: str,
    traffic_class: str,
    max_tokens: int,
) -> Result:
    body = {
        "model": "mock",
        "messages": [{"role": "user", "content": "Summarize this document. " * 20}],
        "max_tokens": max_tokens,
        "stream": True,
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "X-Traffic-Class": traffic_class,
    }
    start = time.monotonic()
    ttft_ms = None
    status = 0
    try:
        async with client.stream("POST", url, json=body, headers=headers) as resp:
            status = resp.status_code
            async for chunk in resp.aiter_bytes():
                if ttft_ms is None and chunk:
                    ttft_ms = (time.monotonic() - start) * 1000
    except httpx.HTTPError:
        status = 0
    return Result(traffic_class, status, ttft_ms, (time.monotonic() - start) * 1000)


async def run(args: argparse.Namespace) -> list[Result]:
    rng = random.Random(args.seed)
    url = args.base_url.rstrip("/") + "/v1/chat/completions"
    tasks: list[asyncio.Task] = []
    async with httpx.AsyncClient(timeout=120, trust_env=False) as client:
        deadline = time.monotonic() + args.duration
        while time.monotonic() < deadline:
            # Poisson arrivals: exponential inter-arrival times.
            await asyncio.sleep(rng.expovariate(args.rate))
            cls = (
                "interactive"
                if rng.random() < args.interactive_fraction
                else "batch"
            )
            key = (
                args.interactive_key if cls == "interactive" else args.batch_key
            )
            tasks.append(
                asyncio.create_task(
                    one_request(client, url, key, cls, args.max_tokens)
                )
            )
        return list(await asyncio.gather(*tasks))


def percentile(values: list[float], pct: float) -> float:
    if not values:
        return float("nan")
    values = sorted(values)
    idx = min(len(values) - 1, int(round(pct / 100 * (len(values) - 1))))
    return values[idx]


def summarize(results: list[Result], slo_ttft_ms: float) -> None:
    for cls in ("interactive", "batch"):
        rows = [r for r in results if r.traffic_class == cls]
        if not rows:
            continue
        ok = [r for r in rows if r.status == 200 and r.ttft_ms is not None]
        ttfts = [r.ttft_ms for r in ok if r.ttft_ms is not None]
        lat = [r.latency_ms for r in ok]
        goodput = (
            sum(1 for t in ttfts if t <= slo_ttft_ms) / len(rows) if rows else 0
        )
        print(
            f"{cls:>11}: n={len(rows)} ok={len(ok)} "
            f"ttft_ms p50={percentile(ttfts, 50):.0f} "
            f"p95={percentile(ttfts, 95):.0f} p99={percentile(ttfts, 99):.0f} "
            f"latency_ms p95={percentile(lat, 95):.0f} "
            f"goodput(ttft<={slo_ttft_ms:.0f}ms)={goodput:.1%} "
            f"errors={len(rows) - len(ok)}"
        )
    if results:
        print(f"mean latency: {statistics.mean(r.latency_ms for r in results):.0f} ms")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://localhost:8080")
    parser.add_argument("--rate", type=float, default=10.0, help="offered req/s")
    parser.add_argument("--duration", type=float, default=30.0, help="seconds")
    parser.add_argument("--interactive-fraction", type=float, default=0.3)
    parser.add_argument("--interactive-key", default="sk-demo-interactive")
    parser.add_argument("--batch-key", default="sk-demo-batch")
    parser.add_argument("--max-tokens", type=int, default=32)
    parser.add_argument("--slo-ttft-ms", type=float, default=1000.0)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--out", default="", help="optional CSV output path")
    args = parser.parse_args()

    results = asyncio.run(run(args))
    summarize(results, args.slo_ttft_ms)
    if args.out:
        with open(args.out, "w", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(["traffic_class", "status", "ttft_ms", "latency_ms"])
            for r in results:
                writer.writerow(
                    [r.traffic_class, r.status, r.ttft_ms, round(r.latency_ms, 1)]
                )
        print(f"wrote {len(results)} rows to {args.out}")


if __name__ == "__main__":
    main()
