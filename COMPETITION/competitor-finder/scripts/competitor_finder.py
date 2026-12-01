"""Select site competitors in a specified region and save the selection rationale."""

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from competitor_finder.config import load_config, read_keys
from competitor_finder.run import run


def main() -> int:
    """Validate inputs and print the output directory and reason for an incomplete search."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True, help="Path to the YAML file")
    path = parser.parse_args().config.expanduser().absolute()
    try:
        config = load_config(path)
        folder = asyncio.run(run(config, *read_keys(path.with_name(".env"))))
        summary = json.loads((folder / "run.json").read_text(encoding="utf-8"))
    except (ValueError, OSError) as error:
        parser.exit(2, f"{error}\n")
    print(folder)
    if summary["reason"]:
        print(summary["reason"], file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
