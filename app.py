"""Vercel FastAPI entry point for the ACCESSPROOF Studio."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from accessproof.native import create_app

app = create_app()
