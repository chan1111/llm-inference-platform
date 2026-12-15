# Benchmarks

Real-GPU results land here with raw CSVs and exact reproduction commands.
No numbers are claimed in the README before they are measured here.

Done so far:

- [Mock headline experiment](mock-headline-results.md): reserved vs.
  borrowed admission slots in two regimes (short/long service time).
  Borrowed wins when completions are frequent; reserved protects the
  interactive SLO when batch requests hold slots for seconds.

Planned runs (single RTX 4090-class GPU, 7-8B model):

1. **Reserved vs. borrowed slots** — mixed interactive/batch open-loop
   load; interactive p95 TTFT and goodput vs. batch throughput, for
   `BATCH_CAN_BORROW_RESERVED=0` and `=1`.
2. **vLLM vs. SGLang** — same model, same workload, same gateway settings.
3. **Failure drills** — backend pod kill recovery time, batch-flood
   behaviour, cold-start time with empty model cache.

Each run records: GPU, driver, engine versions, model + quantization,
gateway settings (capacity/reserved/routing), offered load, and the raw
per-request CSV from `loadtest/loadtest.py --out`.
