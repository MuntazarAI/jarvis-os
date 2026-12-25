"""llama2.c backend: local CPU-native LLM inference via compiled run binary.

Wraps Andrej Karpathy's llama2.c (single-file C inference, ~700 lines in
run.c).  No PyTorch, no GPU, no daemon -- just shells out to the compiled
``run`` binary with a checkpoint and prompt.

Ideal for CPU-only boxes (Intel i3, 8 GB RAM) where local Ollama models
take minutes per answer.

Every call returns a clear error dict -- never an exception -- so the
router can fall through the fallback chain.
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class Llama2CConfig:
    binary: str = ""            # path to compiled run binary
    tokenizer: str = ""         # path to tokenizer.bin (optional)
    default_model: str = ""     # default checkpoint .bin path
    default_temp: float = 1.0
    default_topp: float = 0.9
    default_steps: int = 256
    timeout: float = 120.0


class Llama2CClient:
    def __init__(self, config: Llama2CConfig | None = None) -> None:
        self.config = config or Llama2CConfig()

    @classmethod
    def from_spec(cls, spec: Any) -> "Llama2CClient":
        """Build a client from a backend spec (see models/backends.py).

        spec.base_url   -> path to compiled run binary
        spec.models     -> {kind: checkpoint .bin path}
        spec.headers    -> {"tokenizer": path, "temp": ..., "topp": ..., "steps": ...}
        """
        models = dict(getattr(spec, "models", {}) or {})
        headers = dict(getattr(spec, "headers", {}) or {})
        expanded_models = {
            str(kind): os.path.expanduser(str(value).strip())
            for kind, value in models.items() if str(value).strip()
        }
        config = Llama2CConfig(
            binary=os.path.expanduser(str(getattr(spec, "base_url", "") or "").strip()),
            tokenizer=os.path.expanduser(str(headers.get("tokenizer", "") or "").strip()),
            default_model=(expanded_models.get("reasoning")
                           or expanded_models.get("fast") or ""),
            default_temp=float(headers.get("temp", "1.0") or 1.0),
            default_topp=float(headers.get("topp", "0.9") or 0.9),
            default_steps=int(headers.get("steps", "256") or 256),
            timeout=float(getattr(spec, "timeout", 120.0) or 120.0),
        )
        return cls(config)

    # -- discovery / health ---------------------------------------------------

    def alive(self) -> bool:
        """True when the compiled run binary exists and is executable."""
        binary = Path(self.config.binary)
        return bool(
            self.config.binary
            and binary.exists()
            and binary.is_file()
            and bool(binary.stat().st_mode & 0o111)
        )

    def models(self) -> list[str]:
        """Configured checkpoint paths that exist on disk."""
        if not self.alive():
            return []
        present: list[str] = []
        for model_path in self.config.default_model and [self.config.default_model] or []:
            if model_path and Path(model_path).exists():
                present.append(model_path)
        for kind, model_path in models_from_spec(self.config).items():
            if model_path and Path(model_path).exists() and model_path not in present:
                present.append(model_path)
        return present

    def has(self, name: str) -> bool:
        return bool(name and Path(name).exists())

    def health(self) -> dict[str, Any]:
        return {
            "alive": self.alive(),
            "binary": self.config.binary,
            "tokenizer": self.config.tokenizer,
            "models": self.models(),
            "default_model": self.config.default_model,
        }

    # -- completion ------------------------------------------------------------

    def generate(self, prompt: str, model: str = "", system: str = "",
                 options: dict[str, Any] | None = None,
                 images: list[str] | None = None,
                 timeout: float | None = None) -> dict[str, Any]:
        """Run inference via the compiled run binary. Returns a dict."""
        if images:
            return {"ok": False, "error": "llama2.c does not support images"}
        if not self.alive():
            return {"ok": False, "error": "llama2.c run binary not available"}

        checkpoint = os.path.expanduser(model or self.config.default_model or "")
        if not checkpoint or not Path(checkpoint).exists():
            return {"ok": False, "error": f"checkpoint not found: {checkpoint or '<none>'}"}

        cmd: list[str] = [self.config.binary, checkpoint]

        if self.config.tokenizer and Path(self.config.tokenizer).exists():
            cmd += ["-z", self.config.tokenizer]
        if prompt:
            cmd += ["-i", prompt]

        opts = options or {}
        temp = float(opts.get("temperature", opts.get("temp", self.config.default_temp)))
        topp = float(opts.get("topp", self.config.default_topp))
        steps = int(opts.get("num_predict", opts.get("steps", self.config.default_steps)))
        seed = int(opts.get("seed", -1))

        if system:
            cmd += ["-m", "chat", "-y", system]
        else:
            cmd += ["-m", "generate"]
        cmd += ["-t", str(temp), "-p", str(topp), "-n", str(steps)]
        if seed >= 0:
            cmd += ["-s", str(seed)]

        try:
            result = subprocess.run(
                cmd, capture_output=True, text=True,
                timeout=timeout or self.config.timeout,
            )
        except subprocess.TimeoutExpired as exc:
            return {"ok": False,
                    "error": f"llama2.c timeout after {exc.timeout}s"}
        except OSError as exc:  # noqa: BLE001
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        # A non-zero exit or empty output is a failure, never a success:
        # ok=False lets the router fall through to the next backend.
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip()[:200]
            return {"ok": False,
                    "error": f"llama2.c exited {result.returncode}"
                             + (f": {detail}" if detail else ""),
                    "returncode": result.returncode}
        text = result.stdout.strip()
        if not text:
            return {"ok": False, "error": "llama2.c produced no output",
                    "returncode": result.returncode}
        return {
            "ok": True,
            "text": text,
            "model": checkpoint,
            "stderr": result.stderr.strip(),
            "returncode": result.returncode,
        }

    def complete(self, kind: str, prompt: str, system: str = "",
                 images: list[str] | None = None) -> dict[str, Any]:
        """Single entry point used by the model router."""
        return self.generate(prompt, system=system, images=images)

    def embed(self, text: str, model: str = "") -> dict[str, Any]:
        return {"ok": False,
                "error": "llama2.c does not support embeddings",
                "fallback": "local-stub"}

    def describe_image(self, image_path: str,
                       question: str = "Describe this image.") -> dict[str, Any]:
        return {"ok": False,
                "error": "llama2.c does not support images",
                "fallback": "local-stub"}


def models_from_spec(config: Llama2CConfig) -> dict[str, str]:
    """Return {kind: checkpoint path} from the client config."""
    # default_model is used for all kinds when nothing more specific is set.
    out: dict[str, str] = {}
    if config.default_model:
        for kind in ("fast", "reasoning", "coding"):
            out[kind] = config.default_model
    return out
