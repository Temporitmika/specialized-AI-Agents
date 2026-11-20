.DEFAULT_GOAL := help

PYTHON ?= python3.13
CONFIG ?= config.yaml

.PHONY: help install init install-browser run version

help:
	@printf '%s\n' \
	  'Run make from the agent folder, or use make -C "/path/to/seo-analyst".' \
	  'install          Create .venv and install pinned dependencies (PYTHON=python3.13).' \
	  'init             Create config.yaml and .env only if absent; edit both before running.' \
	  'install-browser  Install Chromium for optional JavaScript rendering.' \
	  'run              Run a paid audit with CONFIG=config.yaml.' \
	  'version          Print the installed agent version.' \
	  'help             Show these commands.'

install:
	"$(PYTHON)" -m venv .venv
	.venv/bin/python -m pip install -r requirements.txt

init:
	@if [ -e config.yaml ] || [ -L config.yaml ]; then \
	  printf '%s\n' 'Keeping existing config.yaml'; \
	else \
	  (set -C; cat config.example.yaml > config.yaml); \
	fi
	@if [ -e .env ] || [ -L .env ]; then \
	  printf '%s\n' 'Keeping existing .env'; \
	else \
	  (umask 077; set -C; cat .env.example > .env); \
	fi

install-browser:
	.venv/bin/python -m playwright install chromium

run:
	.venv/bin/python scripts/seo_report.py --config "$(CONFIG)"

version:
	.venv/bin/python scripts/seo_report.py --version
