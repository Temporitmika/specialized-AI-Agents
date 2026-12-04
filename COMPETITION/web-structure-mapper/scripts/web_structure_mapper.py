"""Compare site structures and save a report in the project directory."""

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from web_structure_mapper.config import load_config, read_keys
from web_structure_mapper.run import execute
from web_structure_mapper.run_files import RunFiles


class _Parser(argparse.ArgumentParser):
    """Show an example command on error before reading the project language."""

    def error(self, message: str) -> None:
        """Exit the command with a hint in both languages."""
        super().error(f"{message}\nExample / Пример запуска: {self.prog} --config config.yaml")


def main(argv: list[str] | None = None) -> int:
    """Validate settings before crawling and print the completed run result path."""
    parser = _Parser(
        description=(
            "Compare site structures and save a report. / "
            "Сравнивает структуру сайтов и сохраняет отчёт в каталоге проекта."
        ),
        add_help=False,
    )
    parser.add_argument("-h", "--help", action="help", help="Show help / Показать справку")
    parser.add_argument("--config", type=Path, default=Path("config.yaml"),
                        help="Path to the project YAML / Путь к YAML проекта")
    path = parser.parse_args(argv).config.expanduser().absolute()
    try:
        config = load_config(path)
        api_key = read_keys(path.with_name(".env"), config.language)
    except (ValueError, OSError) as error:
        print(error, file=sys.stderr)
        return 2
    try:
        run = RunFiles.create(config)
    except OSError as error:
        message = "Не удалось создать файлы запуска" if config.language == "ru" else "Could not create run files"
        print(f"{message} — {error}", file=sys.stderr)
        return 1
    try:
        status = asyncio.run(execute(run, api_key))
    except (OSError, ValueError) as error:
        message = "Ошибка запуска в" if config.language == "ru" else "Run failed in"
        print(f"{message} {run.path}: {error}", file=sys.stderr)
        return 1
    print(f"{status} — {run.path / 'report.md'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
