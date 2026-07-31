from __future__ import annotations

import argparse
import sys
from pathlib import Path

try:
    from coc7_kp_bot.rulebook_ingest import ingest_rulebook_text
except ModuleNotFoundError:
    # Allow direct script execution without `python -m`.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from coc7_kp_bot.rulebook_ingest import ingest_rulebook_text


def main() -> None:
    parser = argparse.ArgumentParser(description="Ingest CoC7 rulebook (txt/pdf) into JSON KB.")
    parser.add_argument("--input", required=True, help="Path to rulebook file (.txt/.pdf)")
    parser.add_argument("--output", required=True, help="Output KB JSON path")
    args = parser.parse_args()

    kb = ingest_rulebook_text(Path(args.input))
    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(kb.to_json(), encoding="utf-8")
    print(f"ingested chunks={len(kb.chunks)}")
    print(f"saved={out}")


if __name__ == "__main__":
    main()
