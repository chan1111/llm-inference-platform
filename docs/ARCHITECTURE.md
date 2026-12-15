# Architecture and design decisions

## Scope, honestly

Single-node, production-*style*: the components, interfaces and failure
behaviour of a shared inference platform, at a scale one person can build,
test and benchmark. It is not a multi-node cluster and does not claim to be.

```
clients ──> gateway (FastAPI)
              ├─ API-key auth, per-tenant quota / rate limit
              ├─ priority admission control (interactive > batch)
              ├─ routing: least-loaded | prefix-hash
              ├─ OpenAI-compatible API, SSE streaming passthrough
              └─ Prometheus metrics
                    │
              vLLM / SGLang backend pods (Helm chart, k3s/Kubernetes)
```

## Decisions and trade-offs

### 1. Custom gateway instead of LiteLLM

The scheduling policy is the point of the project. A proxy library would
hide exactly the decisions worth demonstrating: who gets admitted, who
waits, who gets rejected, and what that costs each traffic class.

### 2. Admission control with reserved slots

Total concurrency is capped at `CAPACITY`; `RESERVED` slots are kept for
interactive traffic, so batch load can use at most `CAPACITY - RESERVED`.
Batch requests also never jump ahead of a waiting interactive request.

- Pro: interactive tail latency is protected by construction, not by hope.
- Con: reserved slots idle when interactive traffic is absent.
- `BATCH_CAN_BORROW_RESERVED=1` trades the guarantee for utilization:
  batch may borrow reserved slots while no interactive request waits, but
  admission is non-preemptive, so an interactive request arriving mid-flight
  waits for a batch request to finish. The benchmark compares both.

Rejected work gets HTTP 429 with `Retry-After` (backpressure) instead of
unbounded queueing, which would convert overload into silent SLO failure.

Measured (mock backend, `benchmarks/mock-headline-results.md`): neither
policy dominates. With short service times and many slots, borrowing wins
on both interactive tail latency and batch throughput, because reserved
slots cap interactive burst absorption. With long service times, reserved
slots hold interactive p95 TTFT at ~215 ms / 100% goodput while borrowing
blows the 1000 ms SLO (p95 1267 ms) in exchange for +42% batch
throughput. Size `RESERVED` for interactive burst concurrency, and pick
the policy by service-time regime, not by dogma.

### 3. Routing: least-loaded vs. prefix-hash

Prefix-hash routing approximates prefix-cache-aware routing: requests
sharing a prompt prefix (system prompt, RAG context) land on the same
backend where the KV/prefix cache is warm. The risk is load imbalance, so
an overloaded hashed backend (in-flight > 2x the least-loaded) falls back
to least-loaded. Cache locality is worth something, not anything.

### 4. Mock backend for CI

`mock-backend/` simulates TTFT and per-token decode latency behind the same
OpenAI-compatible API. Gateway logic — scheduling, quotas, routing,
streaming, error mapping — is fully tested without a GPU, and the load
tester can be validated against known latencies before real benchmarks.

### 5. In-memory state, deliberately

Queues, quotas and counters live in the gateway process. For one node this
is the right complexity budget. What changes at scale:

- Multiple gateway replicas need shared quota/queue state (Redis) or
  sticky tenant routing, and admission becomes approximate.
- GPU scheduling across nodes needs a real scheduler (Kueue/Volcano),
  gang scheduling for tensor-parallel jobs, and topology awareness
  (NVLink domains). MIG vs. time-slicing becomes a real decision:
  MIG gives isolation at fixed partition sizes; time-slicing oversubscribes
  and destroys tail latency under contention.
- Autoscaling inference is limited by cold start: model load takes
  minutes, so scale-to-zero and reactive HPA mostly do not work for
  interactive SLOs; warm pools and queue-depth-based scaling do.

### 6. Open-loop load testing

`loadtest/loadtest.py` uses Poisson arrivals at a fixed offered rate.
Closed-loop testers (fixed concurrency) commit coordinated omission: when
the system slows, they offer less load and report flattering latencies.
Headline metric is goodput — fraction of interactive requests meeting the
TTFT SLO — not raw throughput.

## Failure behaviour

- Backend down / connection error: HTTP 502, slot released, error counted.
- Queue full or wait timeout: HTTP 429 with `Retry-After`.
- Invalid key: 401. Quota exceeded: 429 with a distinct error type.
- Backend readiness probe waits for the model to actually serve
  (`/health`), with a failure budget sized for first-boot weight download.
- Prompt content is never logged; usage accounting is token counts only.
