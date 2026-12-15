# Runbook

## Local demo (no GPU)

```bash
docker compose up --build
curl localhost:8080/v1/chat/completions \
  -H 'Authorization: Bearer sk-demo-interactive' \
  -H 'Content-Type: application/json' \
  -d '{"model":"mock","messages":[{"role":"user","content":"hi"}]}'
```

## Load test against the demo

```bash
python loadtest/loadtest.py --rate 20 --duration 60 \
  --interactive-fraction 0.3 --slo-ttft-ms 1000 --out /tmp/results.csv
```

Try it twice: once with `BATCH_CAN_BORROW_RESERVED=0` (default in
docker-compose via gateway env) and once with `=1`, and compare interactive
p95 TTFT and goodput. That comparison is the headline experiment.

## Kubernetes (k3s or any cluster with a GPU node)

Prerequisites: NVIDIA GPU Operator or device plugin so pods can request
`nvidia.com/gpu`.

```bash
# Build and push the gateway image first, then:
helm install llm charts/llm-platform \
  --set gateway.image=<your-registry>/llm-gateway \
  --set backend.model=Qwen/Qwen3-8B \
  --set backend.gpu=1
kubectl port-forward svc/llm-gateway 8080:8080
```

For SGLang instead of vLLM:

```bash
helm install llm charts/llm-platform \
  --set backend.engine=sglang \
  --set backend.image=lmsysorg/sglang:latest
```

## Failure drills (record results in benchmarks/)

1. **Kill the backend pod** during load: measure time to readiness and
   error rate seen by clients.
2. **Batch flood**: offer batch load at 3x capacity with a steady
   interactive stream; verify interactive p95 TTFT stays within SLO and
   excess batch gets 429s, not timeouts.
3. **Bad tenant**: exhaust one tenant's rate limit; verify other tenants
   are unaffected.
4. **Cold start**: fresh node, empty model cache; measure time from pod
   creation to first successful completion.

## Tuning knobs

| Env / value | Meaning |
|---|---|
| `CAPACITY` | Max concurrent requests admitted; size to the GPU's useful batch |
| `RESERVED` | Slots protected for interactive traffic |
| `MAX_QUEUE` / `QUEUE_TIMEOUT_S` | Backpressure limits before 429 |
| `ROUTING` | `least_loaded` or `prefix_hash` |
| `BATCH_CAN_BORROW_RESERVED` | Utilization vs. latency-guarantee trade-off |
