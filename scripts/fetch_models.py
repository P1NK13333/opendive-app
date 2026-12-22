"""Download the default speech model into ./models so the installer can ship it (run before building)."""
from pathlib import Path

from huggingface_hub import snapshot_download

dest = Path(__file__).resolve().parent.parent / "models" / "faster-whisper-base"
snapshot_download("Systran/faster-whisper-base", local_dir=dest,
                  allow_patterns=["config.json", "model.bin", "tokenizer.json", "vocabulary.*"])
print("model in", dest)
