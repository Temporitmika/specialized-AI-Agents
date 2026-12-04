PYTHON ?= python3
CONFIG ?= config.yaml
export CONFIG

.PHONY: help install init run test

help:
	@echo "make install [PYTHON=python3.13]  Install dependencies in .venv (Python 3.11+). / Установить зависимости в .venv (Python 3.11+)."
	@echo "make init [CONFIG=config.yaml]    Create missing YAML and adjacent .env. / Создать недостающие YAML и соседний .env."
	@echo "make run [CONFIG=config.yaml]     Compare site structures and save the report. / Сравнить структуру сайтов и сохранить отчёт."
	@echo "make test                         Check installation and run tests. / Проверить установку и выполнить тесты."

install:
	@"$(PYTHON)" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else "Python 3.11+ is required. Set PYTHON when running make install. / Требуется Python 3.11+. Укажите PYTHON при запуске make install.")'
	"$(PYTHON)" -m venv .venv
	.venv/bin/python -m pip install -r requirements.txt $(if $(wildcard tests/test_*.py),pytest==9.0.3)

init:
	@set -eu; umask 077; folder=$$(dirname "$$CONFIG"); \
	mkdir -p "$$folder"; \
	test ! -d "$$CONFIG"; test ! -d "$$folder/.env"; \
	if [ ! -e "$$CONFIG" ]; then cp -n config.example.yaml "$$CONFIG"; fi; \
	if [ ! -e "$$folder/.env" ]; then cp -n .env.example "$$folder/.env"; fi

run:
	.venv/bin/python scripts/web_structure_mapper.py --config "$$CONFIG"

test:
	.venv/bin/python -m pip check
	PYTHONPATH=src .venv/bin/python -c "from pathlib import Path; from web_structure_mapper.config import load_config; prompts = load_config(Path('config.example.yaml')).resources / 'prompts'; assert all((prompts / name).read_text(encoding='utf-8').strip() for name in ('author.md', 'critic.md', 'report-template.md'))"
	.venv/bin/python scripts/web_structure_mapper.py --help
	@if [ -d tests ]; then .venv/bin/python -m pytest; fi
