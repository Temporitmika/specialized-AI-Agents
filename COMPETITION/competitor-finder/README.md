# Competitor Finder — find site competitors in regional Yandex search results

**Agent version: 0.2.0**

English · [Русский](./README.ru.md) · [Agent catalog](../../README.md)

Competitor Finder finds a site's competitors in one Yandex search region. The AI agent checks candidate pages and saves a domain list with reasons for selection.

## What you get

Get up to 20 unique domains to compare with your site. The report explains why each domain was selected, identifies its sources and gives reasons for any shortfall. The agent also saves a source-site profile. All results are written in Russian.

The agent covers service companies, manufacturers and suppliers, educational institutions and independent blogs. Online stores are not supported. A search position alone does not establish that a site serves the selected region.

## Example result

For example, a machine repair service requests 10 competitors in one region. If the agent confirms only 7 domains from service pages, it saves them and explains the shortfall in the report. This is a hypothetical example. A run can use the [configuration example](./config.example.yaml) and an optional keyword list in the [guide's format](./docs/instructions/en/guide.md#configuration).

## Requirements

A POSIX system, Python 3.11 or later, internet access and `make` for the commands below. You need a Yandex Cloud folder ID, a Yandex Search API key and an OpenRouter key with access to author and critic models. Search and model calls can incur charges; check prices and limits before running.

## Quick start

Download or clone the repository and start in its root:

```sh
cd COMPETITION/competitor-finder
make install
make init
```

In `config.yaml`, set the root URL in `site.url`, numeric region code in `site.region`, Yandex Cloud folder in `search.folder_id`, available models in `models.author.model` and `models.critic.model`, author token limits, and `top_n` from 1 to 20. Set `site.region_name` only if verified. In the adjacent `.env`, set `OPENROUTER_API_KEY` and `YANDEX_SEARCH_API_KEY`.

```sh
make run
```

Open `report.md` in the run directory printed by the command.

`make init` preserves existing files. Select another Python version with `make install PYTHON=python3.13`. The [configuration guide](./docs/instructions/en/guide.md#configuration) covers optional profiles, keyword lists, exclusions, limits and a separate client directory.

<details>
<summary>Run without make</summary>

From the agent directory, run:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
if [ ! -e config.yaml ]; then cp -n config.example.yaml config.yaml; fi
if [ ! -e .env ]; then (umask 077; cp -n .env.example .env); fi
```

Fill in both files and run:

```sh
.venv/bin/python scripts/competitor_finder.py --config config.yaml
```

</details>

`make test` checks the installation without keys or external requests. It also runs tests when present.

<details>
<summary>Verified environment</summary>

A standalone copy was tested on macOS 27.2.1 (ARM64) with Python 3.13.12. In 2 runs using recorded service responses, the agent produced a domain list, site profile and report, with and without optional inputs.

</details>

## How to read the result

Results are in `runs/<run_id>/` beside the configuration. `competitors.json` contains editable domains, `report.md` explains selection and shortfalls, and `site-profile.md` contains the profile and sources. The list can be passed to SERP Matchup.

`completed` can contain fewer domains than requested, including 0. `draft` means selection stopped, with a reason and approved candidates retained. See [files, statuses and logs](./docs/instructions/en/guide.md#run-and-results).

## Data and costs

Yandex receives search phrases, region code and folder ID. OpenRouter and model providers receive page text and URLs, the supplied profile, active keywords with target pages and review material. The agent requests pages from the source and candidate sites. Protect keys and results. Call limits do not guarantee a maximum charge. See [cost reporting](./docs/instructions/en/guide.md#run-and-results).

## Documentation and license

[English guide](./docs/instructions/en/guide.md) · [Инструкция на русском](./docs/instructions/ru/guide.md) · [Configuration example](./config.example.yaml) · [Key file example](./.env.example) · [MIT license](../../LICENSE)
