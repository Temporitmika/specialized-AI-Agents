"""Build a keyword core using the selected YAML configuration."""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from seo_core_keywords.config import load_config, read_keys
from seo_core_keywords.run import run


def main() -> int:
    """Print the run status and directory. Return zero when the keyword core is ready."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--config", type=Path, required=True, help="Path to the YAML configuration file"
    )
    path = parser.parse_args().config.expanduser().absolute()
    try:
        config = load_config(path)
        router_key, wordstat_key = read_keys(path.with_name(".env"))
    except ValueError as error:
        parser.exit(2, f"{error}\n")
    except OSError as error:
        parser.exit(2, f"Could not read the configuration: {error.strerror}\n")

    try:
        directory = run(config, router_key=router_key, wordstat_key=wordstat_key)
        status = json.loads((directory / "run.json").read_bytes())["status"]
    except OSError as error:
        print(f"Could not write the run result: {error.strerror}", file=sys.stderr)
        return 1
    print(f"{status} {directory}")
    return 0 if status == "ready" else 1


if __name__ == "__main__":
    sys.exit(main())
