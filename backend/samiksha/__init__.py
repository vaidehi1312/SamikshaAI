"""Samiksha AI: agent testing, observability and failure diagnosis."""
import os as _os
from pathlib import Path as _Path


def _load_dotenv() -> None:
    """Load KEY=VALUE lines from the repo's .env (no extra dependency; works on Windows too).
    Variables already set in the environment win."""
    root = _Path(__file__).resolve().parents[2]
    for p in (root / ".env", root / "backend" / ".env"):
        if not p.is_file():
            continue
        for line in p.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k, v = k.strip().removeprefix("export ").strip(), v.strip().strip('"').strip("'")
            if k and v and k not in _os.environ:
                _os.environ[k] = v


_load_dotenv()
