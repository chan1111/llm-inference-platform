# Headline experiment (mock): reserved vs. borrowed slots

**Question.** When batch load saturates the node, what does reserving
admission slots for interactive traffic buy, and what does it cost?

- **reserved**: batch may use at most `CAPACITY - RESERVED` slots; the
  reserved slots are always available to interactive requests.
- **borrowed**: batch may borrow the reserved slots while no interactive
  request is waiting. Admission is non-preemptive, so an interactive
  request arriving mid-flight waits for a batch request to finish.

**Method.** Open-loop Poisson arrivals, 15% interactive / 85% batch, same
seed for both policies, mock backend. Interactive SLO: TTFT <= 1000 ms;
goodput is the fraction of offered interactive requests meeting it.
Reproduce with `python benchmarks/run_mock_experiment.py`.
Raw per-request data: `mock-{short,long}-{reserved,borrowed}.csv`;
machine-readable summary: `mock-headline-summary.json`.

> These are mock-backend numbers. They validate the scheduling mechanism
> and the measurement harness, and they map out *when* each policy wins.
> They are not GPU performance claims.

## Regime A: short service time, many slots

CAPACITY=8, RESERVED=2, mock service ~0.84 s (200 ms TTFT + 20 ms/token
x 32), offered 14 req/s for 20 s (node capacity ~9.5 req/s).

| Policy | Interactive TTFT p50 | Interactive TTFT p95 | Interactive goodput | Batch completed/s |
|---|---|---|---|---|
| reserved | 210 ms | 3080 ms | 80.6% | 5.91 |
| borrowed | 381 ms | 730 ms | 100% | 7.65 |

**Borrowed wins on both axes here.** Interactive demand averages ~1.5
concurrent requests against 2 reserved slots, so Poisson bursts regularly
exceed the reservation — and under `reserved`, a burst cannot spill into
batch slots, so it queues behind itself. Under `borrowed`, slots free up
every ~100 ms (8 slots, 0.84 s service), so the non-preemptive wait is
short, and batch throughput is higher too.

## Regime B: long service time, fewer slots

CAPACITY=6, RESERVED=2, mock service ~2.6 s (200 ms TTFT + 25 ms/token
x 96), offered 3 req/s for 40 s.

| Policy | Interactive TTFT p50 | Interactive TTFT p95 | Interactive goodput | Batch completed/s |
|---|---|---|---|---|
| reserved | 209 ms | 215 ms | 100% | 1.28 |
| borrowed | 415 ms | 1267 ms | 78.6% | 1.82 |

**Reserved wins the SLO, borrowed wins throughput (+42% batch).**
Interactive demand averages ~1.0 concurrent request, comfortably inside
the 2 reserved slots, so interactive TTFT is just the backend TTFT. Under
`borrowed`, an interactive request waits for a 2.6 s batch request to
finish, and p95 TTFT blows through the 1000 ms SLO.

## Takeaway

Reservation is insurance, and whether it pays out depends on three things:

1. **Service time vs. slot count.** Borrowing is safe when completions are
   frequent (short requests, many slots); it is dangerous when a single
   batch request holds a slot for seconds.
2. **Interactive burstiness vs. reserved size.** If interactive bursts
   exceed the reservation, `reserved` caps burst absorption and can make
   interactive tail latency *worse* than sharing. Size `RESERVED` for
   burst concurrency, not average concurrency.
3. **What you are optimizing.** `borrowed` always wins batch throughput;
   the question is whether the interactive SLO can afford the wait.

Next: repeat on a real GPU (vLLM/SGLang), where service time depends on
batch size and KV-cache pressure rather than being a constant.
