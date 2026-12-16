"""Open-loop load tester for the gateway.

Arrivals follow a Poisson process at a fixed offered rate, independent of
completions (open loop). Closed-loop testers (fixed concurrency) hide
queueing delay when the system slows down -- coordinated omission -- and
flatter exactly the tail latency this project cares about.

Measures per request: time to first *content* token (streaming; role-only
chunks do not count), end-to-end latency, status, prompt size. Reports
percentiles per traffic class plus goodput: the fraction of interactive
requests whose TTFT meets the SLO.

Workload realism notes (learned before the first real-GPU run):
- Every request gets a unique random prompt of a controllable approximate
  length. Reusing one prompt would let prefix caching hit on every request
  and flatter TTFT while hiding prefill pressure.
- Interactive and batch classes have separate prompt lengths and output
  lengths, because their service-time difference is the phenomenon under
  study. ``ignore_eos`` (vLLM/SGLang) pins output length so service time
  is controlled instead of depending on when the model feels like stopping.

Example (mock demo):
  python loadtest/loadtest.py --rate 20 --duration 60 \
      --interactive-fraction 0.3 --slo-ttft-ms 1000 --out results.csv

Example (real engine behind the gateway):
  python loadtest/loadtest.py --model Qwen/Qwen3-8B --rate 3 --duration 90 \
      --interactive-fraction 0.15 \
      --interactive-prompt-tokens 256 --batch-prompt-tokens 1024 \
      --interactive-max-tokens 32 --batch-max-tokens 256 \
      --slo-ttft-ms 1000 --out gpu-results.csv
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import random
import statistics
import time
from dataclasses import dataclass

import httpx

# Small vocabulary for synthetic prompts. Word count approximates token
# count well enough for workload shaping; exact tokenization is the
# engine's business and is recorded via prompt_chars in the CSV.
_VOCAB = (
    "system network latency throughput cache memory bandwidth kernel "
    "scheduler queue tenant request token context window batch decode "
    "prefill attention layer tensor vector matrix cluster node replica "
    "gateway routing quota priority deadline budget profile trace metric "
    "signal noise sample window average percentile tail median variance "
    "storage volume snapshot backup restore deploy release version config "
    "policy limit threshold capacity reserve borrow admit reject retry "
    "timeout failure recovery health probe monitor alert dashboard report"
).split()


def make_prompt(rng: random.Random, target_tokens: int) -> str:
    """Unique random prompt of approximately ``target_tokens`` tokens.

    Random words start immediately so requests share no meaningful prefix
    for a prefix cache to hit on.
    """
    words = [rng.choice(_VOCAB) for _ in range(max(1, target_tokens))]
    return " ".join(words)


def build_body(
    model: str,
    prompt: str,
    max_tokens: int,
    ignore_eos: bool = True,
) -> dict:
    body = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": max_tokens,
        "stream": True,
        # Ask the engine to stream usage in the final chunk when supported.
        "stream_options": {"include_usage": True},
    }
    if ignore_eos:
        # vLLM/SGLang extension; harmless extra field for the mock backend.
        body["ignore_eos"] = True
    return body


def sse_line_has_content(line: str) -> bool:
    """True if an SSE ``data:`` line carries actual generated content.

    Real engines often send a first chunk containing only the assistant
    role; counting that as TTFT understates time to first token.
    """
    line = line.strip()
    if not line.startswith("data:"):
        return False
    payload = line[len("data:"):].strip()
    if not payload or payload == "[DONE]":
        return False
    try:
        obj = json.loads(payload)
    except json.JSONDecodeError:
        return False
    for choice in obj.get("choices") or []:
        delta = choice.get("delta") or {}
        if delta.get("content"):
            return True
        if choice.get("text"):
            return True
    return False


@dataclass
class Result:
    traffic_class: str
    status: int
    ttft_ms: float | None
    latency_ms: float
    prompt_target_tokens: int = 0
    prompt_chars: int = 0
    max_tokens: int = 0


async def one_request(
    client: httpx.AsyncClient,
    url: str,
    api_key: str,
    traffic_class: str,
    *,
    model: str,
    prompt: str,
    prompt_target_tokens: int,
    max_tokens: int,
    ignore_eos: bool = True,
) -> Result:
    body = build_body(model, prompt, max_tokens, ignore_eos=ignore_eos)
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
            buffer = ""
            async for chunk in resp.aiter_bytes():
                if ttft_ms is not None:
                    continue
                buffer += chunk.decode("utf-8", "ignore")
                while "\n" in buffer:
                    line, buffer = buffer.split("\n", 1)
                    if sse_line_has_content(line):
                        ttft_ms = (time.monotonic() - start) * 1000
                        break
    except httpx.HTTPError:
        status = 0
    return Result(
        traffic_class=traffic_class,
        status=status,
        ttft_ms=ttft_ms,
        latency_ms=(time.monotonic() - start) * 1000,
        prompt_target_tokens=prompt_target_tokens,
        prompt_chars=len(prompt),
        max_tokens=max_tokens,
    )


async def run(args: argparse.Namespace) -> list[Result]:
    rng = random.Random(args.seed)
    url = args.base_url.rstrip("/") + "/v1/chat/completions"
    tasks: list[asyncio.Task] = []
    index = 0
    async with httpx.AsyncClient(timeout=300, trust_env=False) as client:
        deadline = time.monotonic() + args.duration
        while time.monotonic() < deadline:
            # Poisson arrivals: exponential inter-arrival times.
            await asyncio.sleep(rng.expovariate(args.rate))
            cls = (
                "interactive"
                if rng.random() < args.interactive_fraction
                else "batch"
            )
            if cls == "interactive":
                key = args.interactive_key
                prompt_tokens = args.interactive_prompt_tokens
                max_tokens = args.interactive_max_tokens
            else:
                key = args.batch_key
                prompt_tokens = args.batch_prompt_tokens
                max_tokens = args.batch_max_tokens
            # Per-request prompt RNG: unique prompts without perturbing
            # the arrival-process RNG sequence.
            prompt_rng = random.Random(args.seed * 1_000_003 + index)
            prompt = make_prompt(prompt_rng, prompt_tokens)
            index += 1
            tasks.append(
                asyncio.create_task(
                    one_request(
                        client,
                        url,
                        key,
                        cls,
                        model=args.model,
                        prompt=prompt,
                        prompt_target_tokens=prompt_tokens,
                        max_tokens=max_tokens,
                        ignore_eos=args.ignore_eos,
                    )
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


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://localhost:8080")
    parser.add_argument("--model", default="mock",
                        help="model name sent to the backend")
    parser.add_argument("--rate", type=float, default=10.0, help="offered req/s")
    parser.add_argument("--duration", type=float, default=30.0, help="seconds")
    parser.add_argument("--interactive-fraction", type=float, default=0.3)
    parser.add_argument("--interactive-key", default="sk-demo-interactive")
    parser.add_argument("--batch-key", default="sk-demo-batch")
    parser.add_argument("--max-tokens", type=int, default=32,
                        help="fallback output length for both classes")
    parser.add_argument("--interactive-max-tokens", type=int, default=None,
                        help="interactive output length (default: --max-tokens)")
    parser.add_argument("--batch-max-tokens", type=int, default=None,
                        help="batch output length (default: --max-tokens)")
    parser.add_argument("--interactive-prompt-tokens", type=int, default=256,
                        help="approximate interactive prompt length")
    parser.add_argument("--batch-prompt-tokens", type=int, default=1024,
                        help="approximate batch prompt length")
    parser.add_argument("--ignore-eos", action=argparse.BooleanOptionalAction,
                        default=True,
                        help="pin output length via ignore_eos (vLLM/SGLang)")
    parser.add_argument("--slo-ttft-ms", type=float, default=1000.0)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--out", default="", help="optional CSV output path")
    args = parser.parse_args(argv)
    if args.interactive_max_tokens is None:
        args.interactive_max_tokens = args.max_tokens
    if args.batch_max_tokens is None:
        args.batch_max_tokens = args.max_tokens
    return args


def main() -> None:
    args = parse_args()
    results = asyncio.run(run(args))
    summarize(results, args.slo_ttft_ms)
    if args.out:
        with open(args.out, "w", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(
                ["traffic_class", "status", "ttft_ms", "latency_ms",
                 "prompt_target_tokens", "prompt_chars", "max_tokens"]
            )
            for r in results:
                writer.writerow(
                    [r.traffic_class, r.status,
                     None if r.ttft_ms is None else round(r.ttft_ms, 1),
                     round(r.latency_ms, 1),
                     r.prompt_target_tokens, r.prompt_chars, r.max_tokens]
                )
        print(f"wrote {len(results)} rows to {args.out}")


if __name__ == "__main__":
    main()
