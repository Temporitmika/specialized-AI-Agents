# SEO Core Keywords

[Русская версия](README.ru.md) · [Configuration and results guide](docs/instructions/en/guide.md)

Build the first keyword set for a corporate website in a single target region. The agent reads up to **300 HTML pages**, measures regional search demand with Yandex Wordstat, and groups queries by visitor intent and target page. Each accepted phrase comes with a demand measurement and supporting evidence from the site. The agent covers service websites, manufacturer catalogs and company blogs. Online stores are outside its scope.

## First run

You need macOS or Linux, Make, Python 3.11 or later with `venv` and `pip`, network access to the site, an OpenRouter API key and access to Wordstat through Yandex Cloud.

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

## Reading and sharing a result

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

## Service usage, data and limits

- **Website.** The crawler reads HTML in the selected scope and observes `robots.txt`. The example allows up to 300 successfully read HTML pages and 900 HTTP requests. Discovery, redirects and failed requests also count toward the request limit.
- **Yandex Wordstat.** The agent sends seed queries with the region and folder ID. Set `wordstat.hourly_limit`, `run_limit` and `rps` to fit the quota available to your folder. Retries consume attempts. Projects sharing a folder can share the local quota database through `wordstat.quota_path`. Overlapping phrases may include the same searches, so adding their counts overstates cluster demand.
- **OpenRouter.** The author and critic receive the data needed for their phase, including page text or excerpts, URLs, queries, site priorities and selection decisions. Calls may incur charges. In the example, `models.max_calls` allows 36 attempts across both roles, including retries. Up to 9 of those can be critic attempts under `models.review_limit`. The local `attempts.jsonl` records token usage and cost when the provider returns them.

## Commands and configuration help

Use `make help` for the command list. To keep settings and results outside the installation, run `make init CONFIG=../client/config.yaml`, edit the generated YAML and adjacent `.env`, then run `make run CONFIG=../client/config.yaml`. Relative output and quota paths start in the YAML's directory.

For a direct run or command-line help, use the installed Python interpreter.

```sh
.venv/bin/python scripts/seo_core_keywords.py --config ../client/config.yaml
.venv/bin/python scripts/seo_core_keywords.py --help
```

The direct command returns `0` for a ready result, `1` for a draft, empty result or run failure, and `2` for invalid settings or arguments. The guide explains how to select a region, set request and token limits and interpret diagnostics. [Configuration and results guide](docs/instructions/en/guide.md)

## License

[MIT](../../LICENSE)
