"""Voice notes to text, on this machine.

Transcription runs locally with whisper.cpp (`whisper-cli`), so recordings never leave the Mac.
ffmpeg turns Telegram's Ogg/Opus into the 16 kHz mono WAV whisper reads, and Silero voice-activity
detection skips silence (without it, whisper invents words such as "you" for a silent note).
`agent-bridge voice setup` downloads both models once into ~/.agent-bridge/models and checks each
against its pinned SHA-256.
"""

from __future__ import annotations

import hashlib
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from . import store

MAX_SECONDS = 300  # longest note accepted: the poll loop waits for the transcription
TIMEOUT_SECONDS = 300


@dataclass(frozen=True)
class Model:
    name: str
    url: str
    sha256: str  # from Hugging Face's X-Linked-ETag for this file
    size: int


# Multilingual, near large-v3 accuracy at a fraction of its size and time.
SPEECH = Model(
    "ggml-large-v3-turbo-q5_0.bin",
    "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-large-v3-turbo-q5_0.bin",
    "394221709cd5ad1f40c46e6031ca61bce88931e6e088c188294c6d5a55ffa7e2",
    574_041_195,
)
VAD = Model(
    "ggml-silero-v5.1.2.bin",
    "https://huggingface.co/ggml-org/whisper-vad/resolve/main/ggml-silero-v5.1.2.bin",
    "29940d98d42b91fbd05ce489f3ecf7c72f0a42f027e4875919a28fb4c04ea2cf",
    885_098,
)
MODELS = (SPEECH, VAD)


def model_path(model: Model) -> Path:
    return store.STATE / "models" / model.name


@dataclass(frozen=True)
class Transcriber:
    whisper: str
    ffmpeg: str
    speech_model: Path
    vad_model: Path
    language: str  # a whisper language code, or "auto"

    def __call__(self, audio: bytes) -> str:
        with tempfile.TemporaryDirectory(prefix="agent-bridge-voice-") as tmp:
            source, wav = Path(tmp) / "voice.oga", Path(tmp) / "voice.wav"
            source.write_bytes(audio)
            # -t caps the decoded length, so a crafted file cannot expand into gigabytes of WAV.
            _run([self.ffmpeg, "-nostdin", "-loglevel", "error", "-i", str(source), "-t", str(MAX_SECONDS),
                  "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", str(wav)])  # fmt: skip
            text = _run([self.whisper, "-m", str(self.speech_model), "-l", self.language, "-nt", "-np",
                         "--vad", "-vm", str(self.vad_model), "-f", str(wav)])  # fmt: skip
        text = " ".join(text.split())
        if not text:
            raise RuntimeError("no speech was recognised in this voice note")
        return text


def find(language: str = "auto") -> Transcriber | None:
    """The local transcriber, or None while something it needs is missing (see `missing`)."""
    whisper, ffmpeg = shutil.which("whisper-cli"), shutil.which("ffmpeg")
    if whisper and ffmpeg and all(model_path(m).is_file() for m in MODELS):
        return Transcriber(whisper, ffmpeg, model_path(SPEECH), model_path(VAD), language)
    return None


def missing() -> list[str]:
    """What `find` still needs, each with how to get it."""
    needs = []
    if not shutil.which("whisper-cli"):
        needs.append("whisper.cpp: `brew install whisper-cpp`")
    if not shutil.which("ffmpeg"):
        needs.append("ffmpeg: `brew install ffmpeg`")
    if not all(model_path(m).is_file() for m in MODELS):
        needs.append("the speech models: `agent-bridge voice setup` (downloads ~575 MB once)")
    return needs


def download_models(progress: Callable[[str, int, int], None]) -> None:
    """Fetch each missing model to a .part file, check its size and SHA-256, then move it into place.

    A file that fails the check is deleted, so `find` never sees a truncated or altered model.
    """
    for model in MODELS:
        target = model_path(model)
        if target.is_file():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_name(target.name + ".part")
        try:
            digest, done = hashlib.sha256(), 0
            with urllib.request.urlopen(model.url, timeout=60) as response, partial.open("wb") as out:
                while chunk := response.read(1 << 20):
                    out.write(chunk)
                    digest.update(chunk)
                    done += len(chunk)
                    progress(model.name, done, model.size)
            if done != model.size or digest.hexdigest() != model.sha256:
                raise RuntimeError(f"{model.name}: the download is incomplete or altered ({done} of {model.size} bytes)")
            partial.rename(target)
        except (OSError, urllib.error.URLError) as e:
            raise RuntimeError(f"could not download {model.name}: {e}; run `agent-bridge voice setup` again") from e
        finally:
            partial.unlink(missing_ok=True)


def _run(argv: list[str]) -> str:
    try:
        done = subprocess.run(argv, capture_output=True, text=True, errors="replace", timeout=TIMEOUT_SECONDS, check=False)
    except subprocess.TimeoutExpired as e:
        raise RuntimeError(f"{Path(argv[0]).name} took longer than {TIMEOUT_SECONDS}s") from e
    except OSError as e:
        raise RuntimeError(f"could not run {Path(argv[0]).name}: {e}") from e
    if done.returncode != 0:
        raise RuntimeError(f"{Path(argv[0]).name} failed ({done.returncode}): {(done.stderr or done.stdout).strip()[-500:]}")
    return done.stdout
