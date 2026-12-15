# llm-inference-platform

A production-style, single-node on-prem LLM inference platform: a custom
OpenAI-compatible gateway with multi-tenant auth, per-tenant quotas and
**priority-aware admission control**, in front of vLLM/SGLang backends on
Kubernetes.

> Scope, honestly: this is the component set and failure behaviour of a
> shared inference platform at a scale one person can build, test and
> benchmark — not a multi-node cluster. Design trade-offs and what changes
> at scale are documented in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## The question this project answers

When batch workloads (offline eval, synthetic data) share a GPU with
interactive workloads (RAG, agents), how do you protect interactive tail
latency without wasting the GPU?

Approach: cap total admitted concurrency, reserve slots for interactive
traffic, never let batch jump a waiting interactive request, and reject
excess load with 429 backpressure instead of unbounded queueing. The
load tester is **open-loop** (Poisson arrivals) and reports **goodput**
(interactive requests meeting the TTFT SLO), because closed-loop testers
hide exactly the queueing delay that matters.

First results (mock backend, mechanism validation):
[benchmarks/mock-headline-results.md](benchmarks/mock-headline-results.md)
— borrowed slots win when requests are short and completions frequent;
reserved slots protect the interactive SLO when batch requests hold a
slot for seconds. Real-GPU numbers land in [benchmarks/](benchmarks/)
with raw CSVs; nothing is claimed before it is measured.

## Architecture

```
clients ──> gateway (FastAPI, this repo)
              ├─ API-key auth, per-tenant quota / rate limit
              ├─ priority admission control (interactive > batch)
              ├─ routing: least-loaded | prefix-hash (cache-aware approx.)
              ├─ OpenAI-compatible API, SSE streaming passthrough
              └─ Prometheus metrics ──> Grafana dashboard (dashboards/)
                    │
              vLLM / SGLang pods (Helm chart in charts/, GPU via device plugin)
```

A mock inference backend (`mock-backend/`) simulates TTFT + decode latency
behind the same API, so all gateway logic is CI-tested without a GPU.

## Quickstart (no GPU)

```bash
docker compose up --build

curl localhost:8080/v1/chat/completions \
  -H 'Authorization: Bearer sk-demo-interactive' \
  -H 'Content-Type: application/json' \
  -d '{"model":"mock","messages":[{"role":"user","content":"hi"}]}'

# Open-loop load test: 30% interactive, 70% batch
python loadtest/loadtest.py --rate 20 --duration 60 \
  --interactive-fraction 0.3 --slo-ttft-ms 1000
```

## Tests

```bash
pip install -r requirements-dev.txt
pytest -q
```

Covers scheduler priority/reservation/backpressure, routing, auth/quotas,
and the gateway API (including streaming and backend-error mapping) via a
mock transport.

## Kubernetes

```bash
helm install llm charts/llm-platform \
  --set gateway.image=<your-registry>/llm-gateway \
  --set backend.model=Qwen/Qwen3-8B \
  --set backend.gpu=1
```

See [docs/RUNBOOK.md](docs/RUNBOOK.md) for SGLang, failure drills and
tuning knobs.

## Layout

| Path | What |
|---|---|
| `gateway/` | FastAPI gateway: scheduler, router, auth, metrics |
| `mock-backend/` | Latency-simulating OpenAI-compatible backend for CI/dev |
| `charts/llm-platform/` | Helm chart: gateway + vLLM/SGLang backend + model cache PVC |
| `loadtest/` | Open-loop load tester with goodput reporting |
| `dashboards/` | Grafana dashboard JSON |
| `benchmarks/` | Real-GPU benchmark scripts, raw data and results |
| `docs/` | Architecture decisions, runbook |

## Roadmap

- [x] Gateway: auth, quotas, priority admission, routing, metrics
- [x] Mock backend + test suite + docker-compose demo
- [x] Helm chart (vLLM/SGLang), Grafana dashboard
- [x] Open-loop load tester
- [x] Mock headline experiment: reserved vs. borrowed slots, two regimes
- [ ] Real-GPU benchmark: vLLM vs SGLang, reserved vs. borrowed slots
- [ ] Failure-drill results (backend kill, batch flood, cold start)
- [ ] Prefix-cache routing measurement with shared-prefix workloads
