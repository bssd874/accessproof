"""Stage only the digest-pinned browser assets used by the Vercel feasibility probe."""

import argparse
import hashlib
import shutil
from pathlib import Path

TARGET = Path(__file__).resolve().parents[1] / "vendor" / "chromium"
FILES = {
    "al2023.tar.br": "e0eedb1b7327d0120ebaf05d1ce8a4670afb29af873da68263b9f6471c38804b",
    "chromium.br": "64a15a53ae7d64f6f55ac556325d14f46eca29da82756eaec13d20f2f2b6fae7",
    "fonts.tar.br": "1110dd17583608e95d7d735712bfdeebf63dcc77b683a0288e84efaa932cf0a8",
    "swiftshader.tar.br": "ce913ed47e3c23267cf188dc56d0e6833190815f5e43598a02cb3d3a3150459e",
    "LICENSE": "3569040c1b042820ece7d85760a7f12b4ce8e66fa5b10f44252a923a46af5e2b",
    "compat/libatomic.so.1": "75ce81280ea8ff49a935de964b65cf5c2b4a9097f21467a84ce997666a3dc717",
    "compat/COPYING3": "8ceb4b9ee5adedde47b31e975c1d90c73ad27b6b165a1dcd80c7c545eb65b903",
    "compat/COPYING.RUNTIME": "9d6b43ce4d8de0c878bf16b54d8e7a10d9bd42b75178153e3af6a815bdc90f74",
}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    options = parser.parse_args()
    for name, expected in FILES.items():
        with (options.source / name).open("rb") as file:
            if hashlib.file_digest(file, "sha256").hexdigest() != expected:
                raise SystemExit(f"Chromium asset digest mismatch for {name}")
    for name in FILES:
        target = TARGET / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(options.source / name, target)
    print(f"Staged {len(FILES)} verified Chromium files.")


if __name__ == "__main__":
    main()
