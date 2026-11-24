"""Run SERP Matchup with a user-selected configuration file."""

from __future__ import annotations

import argparse
import asyncio
import json
import signal
import sys
from pathlib import Path
from typing import TYPE_CHECKING

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

if TYPE_CHECKING:
    from serp_matchup.config import Config


async def _run(config: Config, path: Path) -> dict:
    from serp_matchup.run import execute_run

    loop = asyncio.get_running_loop()
    task = asyncio.current_task()

    def stop() -> None:
        if task is not None and not task.cancelling():
            task.cancel()

    signals = (signal.SIGINT, signal.SIGTERM)
    for number in signals:
        loop.add_signal_handler(number, stop)
    try:
        return await execute_run(config, path)
    finally:
        for number in signals:
            loop.remove_signal_handler(number)


def main(argv: list[str] | None = None) -> int:
    """Print a JSON run summary and return the command exit code."""
    parser = argparse.ArgumentParser(description="Compare pages in Yandex search results")
    parser.add_argument(
        "--config", type=Path, required=True, help="Path to the YAML configuration file"
    )
    args = parser.parse_args(argv)

    import yaml
    from pydantic import ValidationError

    from serp_matchup.config import Config

    try:
        config = Config.read(args.config)
    except (OSError, ValueError, yaml.YAMLError) as error:
        summary = {"status": "error", "reason": "invalid_config"}
        if isinstance(error, ValidationError):
            summary["fields"] = [
                ".".join(map(str, item["loc"]))
                for item in error.errors(
                    include_url=False, include_context=False, include_input=False
                )
                if item["type"] != "extra_forbidden"
            ]
        elif isinstance(error, ValueError) and not isinstance(error, UnicodeError):
            summary["detail"] = str(error)
    else:
        summary = asyncio.run(_run(config, args.config))
    print(json.dumps(summary, ensure_ascii=False))
    return 0 if summary["status"] in {"ok", "partial"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
