PYTHON ?= python3
CONFIG ?= config.yaml
export CONFIG

.PHONY: help install init run test

help:
	@echo "make install [PYTHON=python3.13]  Create .venv and install dependencies (Python 3.11+)."
	@echo "make init [CONFIG=config.yaml]    Create the configuration and adjacent .env if missing."
	@echo "make run [CONFIG=config.yaml]     Find competitors using paid APIs and save the results."
	@echo "make test                         Check the installation offline and run any local tests."

install:
	@"$(PYTHON)" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else "Python 3.11+ is required. Set PYTHON when running make install.")'
	"$(PYTHON)" -m venv .venv
	.venv/bin/python -m pip install -r requirements.txt $(if $(wildcard tests/test_*.py),pytest==9.0.3)

init:
	@set -eu; umask 077; folder=$$(dirname "$$CONFIG"); \
	mkdir -p "$$folder"; \
	test ! -d "$$CONFIG"; test ! -d "$$folder/.env"; \
	if [ ! -e "$$CONFIG" ]; then cp -n config.example.yaml "$$CONFIG"; fi; \
	if [ ! -e "$$folder/.env" ]; then cp -n .env.example "$$folder/.env"; fi

run:
	.venv/bin/python scripts/competitor_finder.py --config "$$CONFIG"

test:
	.venv/bin/python -m pip check
	PYTHONPATH=src .venv/bin/python -c "from pathlib import Path; from competitor_finder.config import load_config; config = load_config(Path('config.example.yaml')); assert all((config.resources / 'prompts' / name).read_text(encoding='utf-8').strip() for name in ('author.md', 'critic.md', 'report-template.md'))"
	.venv/bin/python scripts/competitor_finder.py --help
	@if [ -d tests ]; then .venv/bin/python -m pytest; fi
