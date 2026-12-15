"""Gateway settings, from environment variables in deployment.

Environment:
  BACKENDS_JSON   [{"name": "vllm-0", "url": "http://vllm:8000", "model": "..."}]
  API_KEYS_JSON   see gateway/auth.py
  CAPACITY        max concurrent requests admitted to backends
  RESERVED        slots reserved for interactive traffic
  MAX_QUEUE       max waiting requests before 429 backpressure
  QUEUE_TIMEOUT_S max seconds a request waits for a slot
  ROUTING         least_loaded | prefix_hash
  BATCH_CAN_BORROW_RESERVED  1/0, see gateway/scheduler.py
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field

from .auth import ApiKeyStore, Tenant
from .router import Backend
from .scheduler import TrafficClass


@dataclass
class Settings:
    backends: list[Backend]
    api_keys: ApiKeyStore
    capacity: int = 16
    reserved_for_interactive: int = 4
    max_queue: int = 128
    queue_timeout_s: float = 30.0
    routing: str = "least_loaded"
    batch_can_borrow_reserved: bool = False
    backend_timeout_s: float = 300.0
    extra: dict = field(default_factory=dict)

    @classmethod
    def from_env(cls) -> "Settings":
        backends_raw = os.environ.get(
            "BACKENDS_JSON",
            '[{"name": "mock-0", "url": "http://mock-backend:9000", "model": "mock"}]',
        )
        backends = [
            Backend(name=b["name"], url=b["url"].rstrip("/"), model=b.get("model", ""))
            for b in json.loads(backends_raw)
        ]
        keys_raw = os.environ.get(
            "API_KEYS_JSON",
            json.dumps(
                {
                    "sk-demo-interactive": {
                        "tenant": "demo-interactive",
                        "traffic_class": "interactive",
                    },
                    "sk-demo-batch": {
                        "tenant": "demo-batch",
                        "traffic_class": "batch",
                    },
                }
            ),
        )
        return cls(
            backends=backends,
            api_keys=ApiKeyStore.from_json(keys_raw),
            capacity=int(os.environ.get("CAPACITY", "16")),
            reserved_for_interactive=int(os.environ.get("RESERVED", "4")),
            max_queue=int(os.environ.get("MAX_QUEUE", "128")),
            queue_timeout_s=float(os.environ.get("QUEUE_TIMEOUT_S", "30")),
            routing=os.environ.get("ROUTING", "least_loaded"),
            batch_can_borrow_reserved=os.environ.get(
                "BATCH_CAN_BORROW_RESERVED", "0"
            )
            == "1",
        )


def demo_settings(backend_url: str = "http://mock-backend:9000") -> Settings:
    """Settings for local demos and tests."""
    return Settings(
        backends=[Backend(name="mock-0", url=backend_url, model="mock")],
        api_keys=ApiKeyStore(
            {
                "sk-demo-interactive": Tenant(
                    "demo-interactive", TrafficClass.INTERACTIVE
                ),
                "sk-demo-batch": Tenant("demo-batch", TrafficClass.BATCH),
            }
        ),
        capacity=4,
        reserved_for_interactive=1,
    )
