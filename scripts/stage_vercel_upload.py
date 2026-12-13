"""Create an allowlisted Vercel upload tree without local environment files."""

import argparse
import hashlib
import shutil
from pathlib import Path

from prepare_vercel_browser import FILES as BROWSER_FILES

ROOT = Path(__file__).resolve().parents[1]
FILES = (
    ".python-version", ".vercelignore", "app.py", "pyproject.toml", "vercel.json",
    "src/accessproof/ui/index.html", "src/accessproof/ui/workspace.css", "src/accessproof/ui/workspace.js",
    *(f"fixtures/accessibility/{case}.html" for case in "ABCD"),
    *(f"examples/evidence/{case}.json" for case in "ABCD"),
    *(f"vendor/chromium/{name}" for name in BROWSER_FILES),
)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", type=Path)
    target = parser.parse_args().target.resolve()
    artifacts = ROOT / "artifacts"
    if not target.is_relative_to(artifacts) or target == artifacts or target.exists():
        raise SystemExit("Choose a new directory inside the checkout's artifacts directory.")

    sources = [ROOT / name for name in FILES]
    sources.extend(sorted((ROOT / "src" / "accessproof").glob("*.py")))
    for source in sources:
        if not source.is_file() or source.resolve() != source:
            raise SystemExit(f"Missing file or unexpected link: {source.relative_to(ROOT)}")
    for name, expected in BROWSER_FILES.items():
        with (ROOT / "vendor" / "chromium" / name).open("rb") as file:
            if hashlib.file_digest(file, "sha256").hexdigest() != expected:
                raise SystemExit(f"Chromium asset digest mismatch for {name}")

    target.mkdir(parents=True)
    size = 0
    for source in sources:
        destination = target / source.relative_to(ROOT)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)
        size += destination.stat().st_size
    print(f"Staged {len(sources)} allowlisted files ({size} bytes).")


if __name__ == "__main__":
    main()
