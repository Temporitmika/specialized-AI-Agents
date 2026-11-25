PYTHON ?= python3
CONFIG ?= config.yaml
export CONFIG

.PHONY: help install init run test

help:
	@echo "make install [PYTHON=python3.13]  Create .venv and install dependencies"
	@echo "make init [CONFIG=config.yaml]    Create missing YAML and .env files"
	@echo "make run CONFIG=config.yaml       Build a new keyword core"
	@echo "make test                         Check the installation and available tests"

install:
	@"$(PYTHON)" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else "Python 3.11+ required")'
	"$(PYTHON)" -m venv .venv
	.venv/bin/python -m pip install -r requirements.txt $(if $(wildcard tests/test_*.py),pytest==9.0.3)

init:
	@set -eu; umask 077; folder=$$(dirname "$$CONFIG"); \
	mkdir -p "$$folder"; \
	test ! -d "$$CONFIG"; test ! -d "$$folder/.env"; \
	if [ ! -e "$$CONFIG" ]; then cp -n config.example.yaml "$$CONFIG"; fi; \
	if [ ! -e "$$folder/.env" ]; then cp -n .env.example "$$folder/.env"; fi

run:
	.venv/bin/python scripts/seo_core_keywords.py --config "$$CONFIG"

test:
	.venv/bin/python -m pip check
	PYTHONPATH=src .venv/bin/python -c "from pathlib import Path; from seo_core_keywords.config import load_config; load_config(Path('config.example.yaml'))"
	@for resource in author critic report-template; do test -s "prompts/$$resource.md" || exit 1; done
	.venv/bin/python scripts/seo_core_keywords.py --help
	@if [ -d tests ]; then .venv/bin/python -m pytest; fi
