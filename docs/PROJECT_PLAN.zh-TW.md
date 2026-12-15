# llm-inference-platform — Personal Project Plan

> 定位：production-style、single-node 的 on-prem LLM 推論平台。誠實標示規模，
> 用可重現的 benchmark 與設計取捨取勝，不假裝是部門級叢集。

## 為什麼做這個專案（履歷定位）

現有作品集缺平台層這一塊：

- MobileMoE vLLM upstream PR → 推論引擎內部深度
- MI300X vLLM benchmark → ROCm / AMD 硬體效能
- edge-agent-finetune → 端側部署
- medical-summary-builder → 應用層
- **llm-inference-platform → Kubernetes 平台、多租戶、SRE、可觀測性（本專案）**

合起來的故事：模型 → 引擎 → 平台 → 端側，一條完整的 inference stack。

## 核心主張（headline experiment）

不要做「又一個 vLLM Helm chart」。專案要有一個可量測的主張：

> 在單張 GPU 上，用 priority-aware admission control + queueing，
> 讓批次型 workload 灌滿系統時，互動型 workload 的 p95 TTFT 仍維持在 SLO 內，
> 同時量化付出的批次吞吐代價。

這個實驗同時展示排程、SLO 思維、負載測試方法論，是面試最能聊的部分。

## 架構

```
clients ──> gateway (FastAPI, 自己寫)
              ├─ API key 認證、per-tenant quota / rate limit
              ├─ priority queue（interactive > batch）+ admission control
              ├─ routing：least-loaded / prefix-hash（近似 prefix-cache-aware）
              ├─ OpenAI-compatible API，SSE streaming passthrough
              └─ Prometheus metrics（TTFT / TPOT / queue depth / per-tenant tokens）
                    │
              ┌─────┴─────┐
           vLLM pod     SGLang pod        ← Helm chart 部署於 k3s
           (GPU)        (GPU, 可選)
監控：Prometheus + Grafana dashboard（JSON 進 repo）
測試：mock inference backend（無 GPU 也能跑 CI）
```

### 關鍵設計決策（寫進 docs/ARCHITECTURE.md，面試素材）

1. **Gateway 自己寫，不用 LiteLLM**：排程與 admission control 是專案價值所在；
   LiteLLM 只能展示「會接 API」。FastAPI + asyncio，程式碼量可控。
2. **Mock backend**：可設定延遲分佈的假推論服務，讓 gateway 邏輯（排隊、配額、
   搶佔、路由）能在 CI 無 GPU 完整測試。這是多數個人專案缺的一步。
3. **In-memory queue 先行**：單節點不需要 Redis/Kafka；文件裡寫清楚
   scale-out 時換成什麼、為什麼現在不用。展示取捨，不是展示堆料。
4. **k3s 而非完整 K8s**：單節點真實部署；Helm chart 用 kind + `helm template`
   在 CI 驗證。GPU 資源用 device plugin 的 `nvidia.com/gpu` 宣告，
   文件說明 MIG / time-slicing 的取捨（不實作，講清楚為什麼）。
5. **Open-loop 負載測試**：Poisson arrival、固定到達率，不用 closed-loop
   （避免 coordinated omission 把延遲量假了）。量 goodput，不只量 throughput。

## Repo 結構

```
llm-inference-platform/
├── README.md                  # 架構圖、headline 結果、quickstart、benchmark 表
├── gateway/                   # FastAPI gateway（核心自寫程式碼）
│   ├── app.py
│   ├── scheduler.py           # priority queue + admission control
│   ├── router.py              # least-loaded / prefix-hash routing
│   ├── auth.py                # API key + quota
│   └── metrics.py             # Prometheus 指標
├── mock-backend/              # 無 GPU 測試用假推論服務
├── charts/llm-platform/       # Helm chart（gateway + vLLM/SGLang + monitoring）
├── loadtest/                  # open-loop 負載產生器 + 結果繪圖
├── benchmarks/                # 真實 GPU benchmark 腳本與結果（CSV + 圖）
├── dashboards/                # Grafana dashboard JSON + 截圖
├── docs/
│   ├── ARCHITECTURE.md        # 設計決策與取捨
│   └── RUNBOOK.md             # 部署、故障演練（kill pod 恢復時間等）
└── tests/                     # gateway 邏輯單元/整合測試（CI 全綠）
```

## 里程碑（每週約 3 小時）

| 階段 | 內容 | 完成定義 |
|---|---|---|
| 1（週 1–2） | Gateway + mock backend + 測試 + docker compose | 本機一鍵起、CI 綠、排程邏輯有測試覆蓋 |
| 2（週 3） | Helm chart + k3s 部署 + Prometheus/Grafana | chart 可部署、dashboard 有圖 |
| 3（週 4） | Load tester + mock 上跑 headline experiment | 產出第一張延遲/吞吐取捨圖 |
| 4（週 5） | 真實 GPU benchmark：RTX 4090 上 vLLM vs SGLang、同 workload 對照 | 結果 CSV + 圖進 repo，成本 < US$5 |
| 5（週 6） | README、架構文件、故障演練紀錄、履歷 bullet 定版 | 陌生人 5 分鐘能看懂價值並重現 |

Stretch（有時間才做，不要先做）：prefix-cache-aware routing 實測、
KEDA autoscaling、multi-LoRA serving、MI300X/ROCm 版本對照、
disaggregated prefill/decode 概念驗證。

## 硬體與成本

- 開發與 CI：CPU + mock backend，免費。
- 真實 benchmark：RunPod RTX 4090 數小時，預算 US$5 內（現有餘額足夠）。
  注意 RunPod pod 是容器、跑 k3s 不順；K8s 部署驗證與 GPU benchmark 分開做，
  README 誠實說明哪部分在哪驗證。
- 模型：可設定，預設 7–8B 等級開源模型（24GB VRAM 可跑 FP8/AWQ）。

## README 必須有的東西（決定專案成敗）

1. 第一屏：架構圖 + headline 結果數字（p95 TTFT、goodput、取捨曲線圖）。
2. Quickstart：三個指令內本機跑起來（mock 模式）。
3. Benchmark 方法論：workload 定義、arrival process、量測指標、硬體與版本。
4. 設計取捨連結（ARCHITECTURE.md）。
5. 誠實的規模聲明：single-node、production-style、不是部門叢集。

## 履歷 bullet 模板（數字等實測後填）

- Built a production-style on-prem LLM inference platform (Kubernetes/Helm,
  vLLM/SGLang, FastAPI gateway) with multi-tenant API-key auth, per-tenant
  quotas, and priority-aware admission control.
- Designed an open-loop load-testing harness measuring TTFT/TPOT/goodput;
  showed interactive p95 TTFT stays under [X] ms while batch workloads
  saturate a single GPU, at a [Y]% batch-throughput cost.
- Benchmarked vLLM vs SGLang on [GPU] under mixed interactive/batch workloads;
  published reproducible scripts, raw CSVs, and Grafana dashboards.

## 不要做的事

- 不要宣稱 B300/H100 叢集或部門 production 經驗——面試一追問就穿幫，
  而且你的其他專案已經證明你不需要灌水。
- 不要先做 stretch 功能；MVP 完整且有數字，勝過十個半成品功能。
- 不要只有 Helm chart 沒有自寫程式碼——那是 tutorial，不是作品。
- 不要沒有測試就 push；CI 綠燈是平台工程師的基本訊號。
