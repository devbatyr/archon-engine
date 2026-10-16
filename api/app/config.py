from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Settings:
    data_dir: Path = Path("/data")
    ollama_url: str = "http://192.168.1.20:11434"
    ollama_model: str = "gemma4:12b"
    ollama_timeout: float = 600.0
    # The local GPU serves other workloads too: never send parallel requests.
    ollama_concurrency: int = 1
    num_ctx: int = 16384
    num_predict: int = 4096
    max_research_chars: int = 20000
    max_repair_attempts: int = 2
    renderer_url: str = "http://renderer:8081"
    renderer_timeout: float = 120.0
    max_jobs_per_owner: int = 2
    api_token: str = ""  # ARCHON_API_TOKEN; empty = auth disabled

    @classmethod
    def from_env(cls) -> "Settings":
        e = os.environ
        return cls(
            data_dir=Path(e.get("DATA_DIR", "/data")),
            ollama_url=e.get("OLLAMA_URL", cls.ollama_url).rstrip("/"),
            ollama_model=e.get("OLLAMA_MODEL", cls.ollama_model),
            ollama_timeout=float(e.get("OLLAMA_TIMEOUT", cls.ollama_timeout)),
            ollama_concurrency=int(e.get("OLLAMA_CONCURRENCY", cls.ollama_concurrency)),
            num_ctx=int(e.get("OLLAMA_NUM_CTX", cls.num_ctx)),
            num_predict=int(e.get("OLLAMA_NUM_PREDICT", cls.num_predict)),
            max_research_chars=int(e.get("MAX_RESEARCH_CHARS", cls.max_research_chars)),
            max_repair_attempts=int(e.get("MAX_REPAIR_ATTEMPTS", cls.max_repair_attempts)),
            renderer_url=e.get("RENDERER_URL", cls.renderer_url).rstrip("/"),
            renderer_timeout=float(e.get("RENDERER_TIMEOUT", cls.renderer_timeout)),
            max_jobs_per_owner=int(e.get("MAX_JOBS_PER_OWNER", cls.max_jobs_per_owner)),
            api_token=e.get("ARCHON_API_TOKEN", ""),
        )
