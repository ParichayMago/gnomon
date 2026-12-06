"""Pack the tool into one file that runs wherever Python 3.9 or newer is installed.

    python3 bundle.py            writes dist/gnomon.pyz
    python3 gnomon.pyz 38.72N 9.14W --tz Europe/Lisbon --aim
"""

from __future__ import annotations

import zipapp
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def bundle(target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    zipapp.create_archive(
        ROOT,
        target,
        interpreter="/usr/bin/env python3",
        main="gnomon.__main__:main",
        filter=lambda path: path.parts[0] == "gnomon" and "__pycache__" not in path.parts,
        compressed=True,
    )


if __name__ == "__main__":
    target = ROOT / "dist" / "gnomon.pyz"
    bundle(target)
    print(f"Wrote {target}")
