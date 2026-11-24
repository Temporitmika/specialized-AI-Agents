.DEFAULT_GOAL := help

PYTHON ?= python3.13
CONFIG ?= config.yaml

.PHONY: help install init run

help:
	@printf '%s\n' \
	  'install  Create .venv and install dependencies (PYTHON=python3.13).' \
	  'init     Create missing config.yaml and .env from examples.' \
	  'run      Run SEO Webmaster with paid model requests (CONFIG=config.yaml).'

install:
	"$(PYTHON)" -m venv .venv
	.venv/bin/python -m pip install -r requirements.txt

init: config.yaml .env

config.yaml:
	@umask 077; set -C; cat < config.example.yaml > "$@"

.env:
	@umask 077; set -C; cat < .env.example > "$@"

run:
	.venv/bin/python scripts/seo_webmaster.py --config "$(CONFIG)"
