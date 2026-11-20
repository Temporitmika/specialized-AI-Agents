.DEFAULT_GOAL := help

PYTHON ?= python3.13
CONFIG ?= config.yaml

.PHONY: help install init run

help:
	@printf '%s\n' \
	  'install  Create .venv and install pinned dependencies (PYTHON=python3.13).' \
	  'init     Copy missing local configuration, credentials and demo inputs.' \
	  'run      Run with live services (CONFIG=config.yaml).'

install:
	"$(PYTHON)" -m venv .venv
	.venv/bin/python -m pip install -r requirements.txt

init:
	@set -e; for pair in \
	    config.example.yaml:config.yaml .env.example:.env \
	    examples/site-profile.md:site-profile.md examples/core.example.json:core.json; do \
	  source="$${pair%:*}"; target="$${pair#*:}"; \
	  if [ -e "$$target" ] || [ -L "$$target" ]; then \
	    printf 'Keeping %s\n' "$$target"; \
	  else \
	    (umask 077; set -C; cat "$$source" > "$$target"); \
	  fi; \
	done

run:
	.venv/bin/python scripts/seo_keywords.py --config "$(CONFIG)"
