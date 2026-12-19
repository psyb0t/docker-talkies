"""Run quantized OuteTTS through the CPU llama.cpp speech tool."""

from __future__ import annotations

import asyncio
import logging
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from .base import SynthesisResult
from .reference_tts import _read_wav

OUTETTS = "outetts"

_CLI = Path("/opt/llama-tts/llama-tts")
_WEIGHTS = "OuteTTS-0.2-500M-Q8_0.gguf"
_VOCODER_REPO = "ggml-org/WavTokenizer"
_VOCODER_REVISION = "0c97fdc098158ec9bf4e703cd5f81a5aa20520e6"
_VOCODER = "WavTokenizer-Large-75-F16.gguf"
_VOICE = "default"
_MAX_INPUT_CHARS = 2048
_TIMEOUT_SECONDS = 300
_DEFAULT_MAX_TOKENS = 2048
_OPTIONS = {
    "temperature": "--temp",
    "top_k": "--top-k",
    "top_p": "--top-p",
    "min_p": "--min-p",
    "seed": "--seed",
    "repetition_penalty": "--repeat-penalty",
}


class OuteTTSBackend:
    def __init__(self, model_id: str, repo: str, model_path: Path) -> None:
        self.model_id = model_id
        self.repo = repo
        self.model_path = model_path
        self._log = logging.getLogger(f"talkies.outetts.{model_id}")

    def voices(self) -> list[str]:
        return [_VOICE]

    def default_voice(self) -> str:
        return _VOICE

    def voice_origins(self) -> dict[str, str]:
        return {_VOICE: "builtin"}

    def loaded(self) -> bool:
        return False

    def last_used_secs_ago(self) -> float | None:
        return None

    async def get_model(self) -> None:
        if not (_CLI.is_file() and (self.model_path / _WEIGHTS).is_file()):
            raise FileNotFoundError("OuteTTS runtime or checkpoint is missing")

    async def unload(self) -> None:
        return None

    async def synthesize(
        self,
        text: str,
        *,
        voice: str,
        speed: float,
        instructions: str | None = None,
        language: str | None = None,
        sampling: dict[str, Any] | None = None,
    ) -> SynthesisResult:
        text = text.strip()
        if not text or len(text) > _MAX_INPUT_CHARS:
            raise ValueError(f"input must contain 1 to {_MAX_INPUT_CHARS} characters")
        if voice != _VOICE:
            raise ValueError("unknown OuteTTS voice")
        await self.get_model()
        return await asyncio.to_thread(self._generate, text, sampling or {})

    def _generate(self, text: str, options: dict[str, Any]) -> SynthesisResult:
        from huggingface_hub import hf_hub_download

        vocoder = hf_hub_download(
            _VOCODER_REPO, _VOCODER, revision=_VOCODER_REVISION, local_files_only=True
        )
        with tempfile.TemporaryDirectory(prefix="talkies-oute-") as directory:
            prompt = Path(directory) / "prompt.txt"
            output = Path(directory) / "speech.wav"
            prompt.write_text(text, encoding="utf-8")
            command = [
                str(_CLI),
                "-m",
                str(self.model_path / _WEIGHTS),
                "-mv",
                vocoder,
                "-ngl",
                "0",
                "-f",
                str(prompt),
                "-o",
                str(output),
                "-n",
                str(options.get("max_new_tokens", _DEFAULT_MAX_TOKENS)),
            ]
            for name, flag in _OPTIONS.items():
                if name in options:
                    command.extend((flag, str(options[name])))
            try:
                subprocess.run(
                    command,
                    cwd=directory,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=_TIMEOUT_SECONDS,
                    check=True,
                )
            except subprocess.CalledProcessError as exc:
                self._log.error(
                    "synthesis process failed, exit_status=%d", exc.returncode
                )
                raise RuntimeError("OuteTTS synthesis process failed") from None
            except subprocess.TimeoutExpired:
                raise RuntimeError("OuteTTS synthesis timed out") from None
            return _read_wav(output)
