# SEO Core Keywords — keyword research and clustering with Yandex Wordstat

**Agent version: 0.2.0**

English · [Русский](README.ru.md) · [Agent catalog](../../README.md)

Build an initial keyword list for a corporate website in one region. The agent reads up to 300 HTML pages and groups queries by search intent and target page.

## What you get

See which queries have demand in the selected region and which pages address them. Page evidence and skipped queries let you review the selection before using the core.

## Example result

**Illustrative result.** The query “ремонт кофемашин” (coffee machine repair) has 120 impressions in the selected region. The keyword list pairs the query with `/remont-kofemashin/`, and the report quotes “ремонтируем кофемашины” (we repair coffee machines) from that page. Together they show the demand and the evidence for the page choice. [How to read a keyword run](docs/instructions/en/guide.md#run-and-read-the-result)

## Requirements

Supported sites include service businesses, manufacturer catalogs and corporate blogs. Online stores are outside the scope of this version.

macOS or Linux, Make, Python 3.11 or later with `venv` and `pip`, access to the site, an OpenRouter key and Wordstat access through Yandex Cloud. AI model calls may incur charges; check access and limits before running.

## Quick start

1. Download or clone the `specialized-ai-agents` repository from GitHub. From the root of the downloaded repository, run the following commands.

   ```sh
   cd SEO/seo-core-keywords
   make install
   make test
   make init
   ```

   `make install` uses `python3` and installs the pinned dependencies in a local `.venv`. To select a specific interpreter, use `make install PYTHON=python3.13`. `make test` checks the installation offline. `make init` creates `config.yaml` and `.env` from the examples and preserves existing files.

2. In `config.yaml`, set `site.url` to the site's root HTTP(S) address. To study a single section, enter its path in `site.section`. Set `site.region` to the numeric Wordstat region ID for your audience. Choose `site.language: en` for an English profile, report and explanations. Set `query_language` separately to the language customers search in. Both default to `ru`. [Configuration example](config.example.yaml)

3. Fill in `wordstat.folder_id` with your Yandex Cloud folder ID. Set `models.author.model` and `models.critic.model` to OpenRouter model IDs available to your account. In the `.env` beside the YAML, supply `OPENROUTER_API_KEY` and `YANDEX_SEARCH_API_KEY`. The setup guide covers folder permissions, API key scope and limits for each model. [Setup guide](docs/instructions/en/guide.md) · [Key-file example](.env.example)

4. Start the run from the agent folder.

   ```sh
   make run CONFIG=config.yaml
   ```

The terminal prints the status and the run directory. By default each run creates a new directory under `runs/` beside the selected YAML and appends a summary to `runs.jsonl`.

<details>
<summary>Command-line help and a separate configuration directory</summary>

Use `make help` for the command list. To keep settings and results outside the installation, run `make init CONFIG=../client/config.yaml`, edit the generated YAML and adjacent `.env`, then run `make run CONFIG=../client/config.yaml`. Relative output and quota paths start in the YAML's directory.

For a direct run or command-line help, use the installed Python interpreter.

```sh
.venv/bin/python scripts/seo_core_keywords.py --config ../client/config.yaml
.venv/bin/python scripts/seo_core_keywords.py --help
```

The direct command returns `0` for a ready result, `1` for a draft, empty result or run failure, and `2` for invalid settings or arguments.

</details>

## How to read the result

Start with `status` in `run.json`. Open `report.md` for coverage, page choices, supporting passages and skipped queries.

| Status | What to do |
| --- | --- |
| `ready` | Use the validated `core.json`. The critic approved the selection. If the Wordstat quota ran out, the set may cover only the phrases the agent could measure. |
| `draft` | Read the reason at the start of the report. Inspect `core.draft.json` for the decisions saved before full approval. |
| `empty` | No usable phrases survived. Check the site content, selected section and minimum demand in `site.min_demand`. |
| `error` | Read `reason` in `run.json` and the report if available. For model failures, inspect `attempts.jsonl`. For missing measurements, check Wordstat access and quota. |
| `running` | The run has started. If the process has stopped, the directory contains an unfinished result. |

Use files from the **same ready run** for the next agent.

- To maintain the set over time, give **SEO Keyword Manager** both `site-profile.md` and `core.json`. [SEO Keyword Manager](../seo-keyword-manager/README.md)
- To compare the target pages with competitors in Yandex search, give **SERP Matchup** the same `core.json` and the original site address. [SERP Matchup](../../COMPETITION/serp-matchup/README.md)

## Data and costs

- **Website.** The agent reads HTML subject to `robots.txt`. Discovery, redirects and failed requests count toward the HTTP request limit.
- **Yandex Wordstat.** Seed queries, region and folder ID are sent to the service. Do not add counts for overlapping phrases: the same searches may appear in each count.
- **OpenRouter.** AI models receive page text or excerpts, URLs, queries and selection decisions. Calls may incur charges; `attempts.jsonl` records usage when the provider returns it. [Set quotas and spending limits](docs/instructions/en/guide.md#connect-services-and-set-limits)

## Documentation and license

[Keyword research setup guide](docs/instructions/en/guide.md) · [Sample configuration](config.example.yaml) · [MIT license](../../LICENSE)
