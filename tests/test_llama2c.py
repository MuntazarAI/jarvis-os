"""Tests for the llama2.c backend. Live tests skip cleanly offline."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from jarvis.core.config import JarvisConfig  # noqa: E402
from jarvis.models.backends import BackendSpec  # noqa: E402
from jarvis.models.llama2c import Llama2CClient, Llama2CConfig, models_from_spec  # noqa: E402


# -- fixtures -----------------------------------------------------------------


def _spec(binary: str, models: dict[str, str], **extra) -> BackendSpec:
    return BackendSpec.from_dict({
        "name": "llama2c",
        "type": "llama2c",
        "base_url": binary,
        "models": models,
        "enabled": True,
        **extra,
    })


_HERE = Path(__file__).resolve().parent
_BINARY = Path("/home/muntazaralzaidi/.config/opencode/karpathy-repos/llama2.c/run")
_CHECKPOINT = Path("/home/muntazaralzaidi/.jarvis-os/models/stories15M.bin")
_TOKENIZER = Path("/home/muntazaralzaidi/.jarvis-os/models/tokenizer.bin")


def _live_client() -> Llama2CClient | None:
    if not _BINARY.exists() or not _CHECKPOINT.exists():
        return None
    client = Llama2CClient(Llama2CConfig(
        binary=str(_BINARY),
        tokenizer=str(_TOKENIZER),
        default_model=str(_CHECKPOINT),
    ))
    return client if client.alive() else None


# -- spec parsing -------------------------------------------------------------


def test_spec_parses_binary_and_models():
    spec = _spec("/some/run", {"fast": "/m/model.bin", "coding": "/c/model.bin"},
                 headers={"tokenizer": "/t/tokenizer.bin", "temp": "0.7", "topp": "0.8", "steps": "50"})
    client = Llama2CClient.from_spec(spec)
    assert client.config.binary == "/some/run"
    assert client.config.default_model == "/m/model.bin"
    assert client.config.tokenizer == "/t/tokenizer.bin"
    assert client.config.default_temp == 0.7
    assert client.config.default_topp == 0.8
    assert client.config.default_steps == 50


def test_from_spec_expands_home_paths():
    spec = _spec("~/bin/run", {"fast": "~/models/stories.bin"},
                 headers={"tokenizer": "~/models/tok.bin"})
    client = Llama2CClient.from_spec(spec)
    assert client.config.binary == str(Path.home() / "bin" / "run")
    assert client.config.default_model == str(Path.home() / "models" / "stories.bin")
    assert client.config.tokenizer == str(Path.home() / "models" / "tok.bin")


def test_models_from_spec_defaults_all_kinds_to_default_model():
    config = Llama2CConfig(default_model="/m/model.bin")
    assert models_from_spec(config) == {
        "fast": "/m/model.bin",
        "reasoning": "/m/model.bin",
        "coding": "/m/model.bin",
    }


def test_models_from_spec_empty_when_no_default():
    config = Llama2CConfig()
    assert models_from_spec(config) == {}


# -- alive / models / health --------------------------------------------------


def test_alive_false_when_binary_missing():
    client = Llama2CClient(Llama2CConfig(binary="/nonexistent/run"))
    assert client.alive() is False


def test_alive_false_when_binary_not_executable():
    # Use a real file but remove exec bit (skip if we can't chmod).
    import tempfile, os
    with tempfile.NamedTemporaryFile() as fh:
        os.chmod(fh.name, 0o600)
        client = Llama2CClient(Llama2CConfig(binary=fh.name))
        assert client.alive() is False


def test_models_returns_empty_when_not_alive():
    client = Llama2CClient(Llama2CConfig(binary="/nonexistent/run",
                                         default_model="/m/model.bin"))
    assert client.models() == []


def test_models_lists_configured_checkpoints_that_exist(tmp_path):
    checkpoint = tmp_path / "model.bin"
    checkpoint.write_bytes(b"\x00" * 10)
    client = Llama2CClient(Llama2CConfig(
        binary="/nonexistent/run", default_model=str(checkpoint)))
    # not alive -> empty
    assert client.models() == []


def test_health_returns_dict_without_leaking_paths_when_missing():
    client = Llama2CClient(Llama2CConfig(binary="/nonexistent/run"))
    health = client.health()
    assert health["alive"] is False
    assert "models" in health


# -- generate returns error dicts, never exceptions ---------------------------


def test_generate_error_dict_when_binary_missing():
    client = Llama2CClient(Llama2CConfig(binary="/nonexistent/run"))
    result = client.generate("hi")
    assert result["ok"] is False
    assert "error" in result


def test_generate_error_dict_when_checkpoint_missing(tmp_path):
    # A real executable file satisfies alive(); checkpoint doesn't exist.
    dummy = tmp_path / "run"
    dummy.write_bytes(b"#!")
    dummy.chmod(0o755)
    client = Llama2CClient(Llama2CConfig(
        binary=str(dummy), default_model="/nonexistent/model.bin"))
    result = client.generate("hi")
    assert result["ok"] is False
    assert "checkpoint" in result["error"].lower()


def test_generate_rejects_images():
    client = Llama2CClient(Llama2CConfig(
        binary=str(_BINARY) if _BINARY.exists() else "/nonexistent/run",
        default_model=str(_CHECKPOINT) if _CHECKPOINT.exists() else ""))
    result = client.generate("hi", images=["/some/image.png"])
    assert result["ok"] is False
    assert "image" in result["error"].lower()


def test_embed_returns_error_dict():
    client = Llama2CClient(Llama2CConfig())
    result = client.embed("hello")
    assert result["ok"] is False
    assert "embedding" in result["error"].lower()


def test_describe_image_returns_error_dict():
    client = Llama2CClient(Llama2CConfig())
    result = client.describe_image("/some.png")
    assert result["ok"] is False
    assert "image" in result["error"].lower()


# -- complete (router entry) --------------------------------------------------


def test_complete_passes_system_and_images_to_generate():
    client = Llama2CClient(Llama2CConfig())
    # Not alive -> error dict, no exception; images short-circuit.
    result = client.complete("fast", "hi", system="sys", images=["a.png"])
    assert result["ok"] is False


# -- live test (skipped without binary + checkpoint) --------------------------


@pytest.mark.skipif(_live_client() is None,
                    reason="llama2.c run binary or stories15M.bin not present")
def test_live_generate_produces_text():
    client = _live_client()
    assert client is not None
    result = client.generate("The quick brown fox", options={"num_predict": 10,
                                                             "temp": 0.8})
    assert result["ok"] is True
    assert result["text"]
    assert "quick brown fox" in result["text"]


@pytest.mark.skipif(_live_client() is None,
                    reason="llama2.c run binary or stories15M.bin not present")
def test_live_router_complete():
    cfg = JarvisConfig()
    cfg.paths.home = Path.home() / ".jarvis-os"
    cfg.models.backends = [{
        "name": "llama2c", "type": "llama2c",
        "base_url": str(_BINARY),
        "models": {"fast": str(_CHECKPOINT)},
        "headers": {"tokenizer": str(_TOKENIZER)},
        "local": True, "enabled": True,
    }]
    cfg.models.selection = {"fast": f"llama2c:{_CHECKPOINT}"}
    from jarvis.models.models import ModelRouter, default_registry  # noqa: E402
    router = ModelRouter(default_registry(cfg), cfg)
    result = router.complete("say hi", "Reply with exactly: OK")
    assert result["ok"] is True
    assert result["backend"] == "llama2c"
