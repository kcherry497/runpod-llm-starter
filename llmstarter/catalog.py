"""Curated Ollama models for the Deploy wizard.

Sizes are the approximate download size of the default quantization on ollama.com; min_vram_gb
leaves room for the KV cache at the model's default context. Any other Ollama tag can be entered
by hand, with its VRAM need estimated from its parameter count.
"""
from __future__ import annotations

import re
from typing import Optional

MODELS = [
    {"tag": "qwen2.5:0.5b", "name": "Qwen 2.5 0.5B", "size_gb": 0.4, "min_vram_gb": 4,
     "note": "Tiny and fast: a smoke test for the whole chain."},
    {"tag": "llama3.2:3b", "name": "Llama 3.2 3B", "size_gb": 2.0, "min_vram_gb": 8,
     "note": "Small general assistant."},
    {"tag": "qwen3:8b", "name": "Qwen 3 8B", "size_gb": 5.2, "min_vram_gb": 12,
     "note": "Strong all-rounder; a reasoning model (chat sends think:false for speed)."},
    {"tag": "llama3.1:8b", "name": "Llama 3.1 8B", "size_gb": 4.9, "min_vram_gb": 12,
     "note": "Popular general model."},
    {"tag": "gemma3:12b", "name": "Gemma 3 12B", "size_gb": 8.1, "min_vram_gb": 16,
     "note": "Good writing quality for its size."},
    {"tag": "qwen3:14b", "name": "Qwen 3 14B", "size_gb": 9.3, "min_vram_gb": 20,
     "note": "Reasoning model; a step up from 8B."},
    {"tag": "gpt-oss:20b", "name": "gpt-oss 20B", "size_gb": 14, "min_vram_gb": 24,
     "note": "OpenAI's open-weight model."},
    {"tag": "mistral-small3.2:24b", "name": "Mistral Small 3.2 24B", "size_gb": 15, "min_vram_gb": 24,
     "note": "Fast, capable mid-size model."},
    {"tag": "qwen3:32b", "name": "Qwen 3 32B", "size_gb": 20, "min_vram_gb": 40,
     "note": "Large reasoning model; needs a 48 GB card."},
    {"tag": "llama3.3:70b", "name": "Llama 3.3 70B", "size_gb": 43, "min_vram_gb": 64,
     "note": "Big model; needs an 80 GB card (A100/H100)."},
]

_PARAMS = re.compile(r":(\d+(?:\.\d+)?)b\b", re.IGNORECASE)


def find(tag: str) -> Optional[dict]:
    return next((m for m in MODELS if m["tag"] == tag), None)


def estimate(tag: str) -> dict:
    """Catalog entry for a tag, or an estimate for a custom tag (≈0.65 GB per billion params at
    the default 4-bit quantization, plus headroom). Unknown size → 24 GB, a safe middle."""
    known = find(tag)
    if known:
        return dict(known)
    match = _PARAMS.search(tag)
    if match:
        size = round(float(match.group(1)) * 0.65, 1)
        vram = max(4, int(size * 1.3 + 2.5))
    else:
        size, vram = None, 24
    return {"tag": tag, "name": tag, "size_gb": size, "min_vram_gb": vram, "note": "Custom tag (estimated)."}


def disk_plan(entry: dict) -> dict:
    """Volume sized for the model with room for one more; container disk stays small."""
    size = entry.get("size_gb") or 20
    volume = max(20, int(size * 2 + 10))
    return {"volume_gb": volume, "container_disk_gb": 20}


def valid_tag(tag: object) -> bool:
    return isinstance(tag, str) and bool(re.fullmatch(r"[a-z0-9][a-z0-9._/-]*(:[A-Za-z0-9._-]+)?", tag))
