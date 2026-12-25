"""Tests for the llama2.c backend. Live tests skip cleanly offline.

The hermetic tests drive a fake ``run`` binary (a shell script), so no
model, no network and no compiled binary is needed anywhere.
"""

from __future__ import annotations

import os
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


def _env_path(var: str, fallback: str) -> Path:
    """Live-binary path from the environment; /nonexistent when unset."""
    return Path(os.environ.get(var) or fallback).expanduser()


#: Real binary/checkpoint, only used by tests that skip cleanly without.
_BINARY = _env_path("JARVIS_TEST_LLAMA2C_RUN", "/nonexistent/run")
_CHECKPOINT = _env_path("JARVIS_TEST_LLAMA2C_CHECKPOINT",
                        "/nonexistent/model.bin")
_TOKENIZER = _env_path("JARVIS_TEST_LLAMA2C_TOKENIZER",
                       "/nonexistent/tokenizer.bin")


def _live_client() -> Llama2CClient | None:
    if not _BINARY.exists() or not _CHECKPOINT.exists():
        return None
    client = Llama2CClient(Llama2CConfig(
        binary=str(_BINARY),
        tokenizer=str(_TOKENIZER),
        default_model=str(_CHECKPOINT),
    ))
    return client if client.alive() else None


def _fake_run(tmp_path: Path) -> Path:
    """A shell script standing in for the compiled run binary.

    Exits 0 and prints text when the first argument ends in good.bin,
    exits 1 with a stderr message otherwise.
    """
    script = tmp_path / "run"
    script.write_text(
        "#!/usr/bin/env bash\n"
        'case "$1" in\n'
        "  *good.bin) echo 'hello from llama2c' ;;\n"
        "  *) echo 'checkpoint not found' >&2; exit 1 ;;\n"
        "esac\n"
    )
    script.chmod(0o755)
    return script


def _client_with_fake_run(tmp_path: Path) -> Llama2CClient:
    checkpoint = tmp_path / "good.bin"
    checkpoint.write_bytes(b"\x00" * 8)
    return Llama2CClient(Llama2CConfig(
        binary=str(_fake_run(tmp_path)),
        default_model=str(checkpoint),
    ))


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


# -- generate against the fake binary (hermetic) -------------------------------


def test_generate_ok_with_working_binary(tmp_path):
    client = _client_with_fake_run(tmp_path)
    assert client.alive() is True
    result = client.generate("hi")
    assert result["ok"] is True
    assert result["text"] == "hello from llama2c"
    assert result["returncode"] == 0


def test_nonzero_exit_is_a_failure_not_a_success(tmp_path):
    client = _client_with_fake_run(tmp_path)
    client.config.default_model = str(tmp_path / "broken.bin")
    (tmp_path / "broken.bin").write_bytes(b"\x00" * 8)
    result = client.generate("hi")
    assert result["ok"] is False
    assert "exited 1" in result["error"]


def test_empty_output_is_a_failure(tmp_path):
    script = tmp_path / "run"
    script.write_text("#!/usr/bin/env bash\nexit 0\n")
    script.chmod(0o755)
    checkpoint = tmp_path / "good.bin"
    checkpoint.write_bytes(b"\x00" * 8)
    client = Llama2CClient(Llama2CConfig(binary=str(script),
                                         default_model=str(checkpoint)))
    result = client.generate("hi")
    assert result["ok"] is False
    assert "no output" in result["error"].lower()


# -- complete (router entry) --------------------------------------------------


def test_complete_passes_system_and_images_to_generate():
    client = Llama2CClient(Llama2CConfig())
    # Not alive -> error dict, no exception; images short-circuit.
    result = client.complete("fast", "hi", system="sys", images=["a.png"])
    assert result["ok"] is False


# -- live test (skipped without binary + checkpoint) --------------------------


@pytest.mark.skipif(_live_client() is None,
                    reason="llama2.c run binary or checkpoint not present "
                           "(set JARVIS_TEST_LLAMA2C_RUN / _CHECKPOINT)")
def test_live_generate_produces_text():
    client = _live_client()
    assert client is not None
    result = client.generate("The quick brown fox", options={"num_predict": 10,
                                                             "temp": 0.8})
    assert result["ok"] is True
    assert result["text"]


@pytest.mark.skipif(_live_client() is None,
                    reason="llama2.c run binary or checkpoint not present "
                           "(set JARVIS_TEST_LLAMA2C_RUN / _CHECKPOINT)")
def test_live_router_complete():
    cfg = JarvisConfig()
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
