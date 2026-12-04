# Web Structure Mapper — compare a site’s structure with competitors’ sites

**Agent version: 0.2.0**

English · [Русский](./README.ru.md) · [Agent catalog](../../README.md)

Web Structure Mapper compares a site's structure with those of selected competitors. The AI agent builds maps from observed pages and prepares recommendations with supporting evidence.

## What you get

Use the site trees and section comparisons to choose which competitor sections to investigate. The report shows crawl coverage and links to pages and observations supporting each recommendation.

## Example result

For example, a service company compares its site with 2 competitors. The report could show a separate maintenance section at one competitor and no such section in the reviewed part of its own site, with page links and coverage limitations. This is a hypothetical example. Site addresses are set in the [configuration example](./config.example.yaml).

## Requirements

A POSIX system, Python 3.11 or later, internet access and `make` for the commands below. You need an OpenRouter key with access to author and critic models. Model calls can incur charges; check prices and limits before running.

## Quick start

Download or clone the repository and start in its root. Configuration is saved in `mapper-client` beside the repository:

```sh
cd COMPETITION/web-structure-mapper
make install
make init CONFIG=../../../mapper-client/config.yaml
```

In the generated YAML, set your HTTP(S) site address in `site`, competitor addresses in `competitors`, available models in `models.author.model` and `models.critic.model`, and their token limits. English is the default for the report and discussion. Set `language: ru` for Russian. Section names, quotations and URLs retain their original form. Set `OPENROUTER_API_KEY` in the adjacent `.env`.

```sh
make run CONFIG=../../../mapper-client/config.yaml
```

Open `report.md` in the run directory printed by the command.

`make init` preserves existing files. Select another Python version with `make install PYTHON=python3.13`. See [setup and run](./docs/instructions/en/guide.md#setup-and-run).

<details>
<summary>Run without make</summary>

From the agent directory, run:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
mkdir -p ../../../mapper-client
if [ ! -e ../../../mapper-client/config.yaml ]; then cp -n config.example.yaml ../../../mapper-client/config.yaml; fi
if [ ! -e ../../../mapper-client/.env ]; then (umask 077; cp -n .env.example ../../../mapper-client/.env); fi
```

Fill in both files and run:

```sh
.venv/bin/python scripts/web_structure_mapper.py --config ../../../mapper-client/config.yaml
```

</details>

`make test` checks the installation without a key or external requests. It also runs tests when present.

## How to read the result

Results are in `runs/<run_id>/` beside the YAML. `report.md` contains comparisons, recommendations, trees and coverage; `data.json` contains observations and evidence; `run.json` records status and costs. `completed` means crawl, comparison and review finished. `partial` means an incomplete result. A section absent from reviewed pages is not necessarily absent from the whole site. See [reading the report](./docs/instructions/en/guide.md#reading-the-report) and [statuses](./docs/instructions/en/guide.md#results-and-status).

## Data and costs

The agent requests pages from configured sites. OpenRouter and model providers receive comparison material, including page URLs and content. The configuration example saves model requests and responses locally. Set `output.save_model_io: false` to disable the exchange log. Protect the key and results. See [cost reporting](./docs/instructions/en/guide.md#results-and-status).

## Documentation and license

[English guide](./docs/instructions/en/guide.md) · [Инструкция на русском](./docs/instructions/ru/guide.md) · [Configuration example](./config.example.yaml) · [Key file example](./.env.example) · [MIT license](../../LICENSE)
