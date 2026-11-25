# Configuring a keyword run

[English README](../../../README.md) · [Руководство на русском](../ru/guide.md)

## Install and create project files

On macOS or Linux, open the standalone agent directory containing the Makefile. Use Make and Python 3.11 or later with `venv` and `pip`. The example below uses Python 3.13 and keeps the client's settings in a separate directory.

```sh
make help
make install PYTHON=python3.13
make test
make init CONFIG=../client/config.yaml
```

The installation lives in `.venv`. The test checks the dependencies, example configuration and bundled resources offline. In a development copy with local tests, it also runs those tests. Open `../client/config.yaml` and the adjacent `../client/.env`. Running the same initialization again creates only missing files. To use the installation directory for project data, run `make init` and use `config.yaml` in the run command.

## Choose the site, region and languages

- Set `site.url` to the root HTTP(S) address. To cover one section, put its path in `site.section`, for example `/services/`. Use `/` for the whole site. List important lines of business under `site.priorities` and topics to exclude under `site.stop_topics`.
- Choose the territory where the company wants to reach customers. Put its numeric Wordstat ID in `site.region`. For example, `213` selects Moscow. For a location missing from the short list, use `GetRegionsTree`, find its `label` under the appropriate parent and copy its `id`. [Common region IDs](https://aistudio.yandex.ru/en/docs/search-api/reference/regions) · [Full region tree](https://aistudio.yandex.ru/en/docs/search-api/operations/wordstat-getregiontree)
- Set `query_language` for search phrases and `site.language` to `en` or `ru` for explanations. For an English-speaking analyst studying Russian search demand, use `ru` for the first setting and `en` for the second. Quotes retain their source language.

## Connect services and set limits

Put the OpenRouter key in `OPENROUTER_API_KEY` in the project's `.env`. Replace the sample author and critic IDs under `models.author.model` and `models.critic.model` with model IDs available to your account.

Put the Yandex API key in `YANDEX_SEARCH_API_KEY` in the same file and the Yandex Cloud folder ID in `wordstat.folder_id` in the YAML. Wordstat uses a service account with the `search-api.webSearch.user` role on that folder and an API key with the `yc.search-api.execute` scope. [Yandex Wordstat setup](https://aistudio.yandex.ru/en/docs/search-api/operations/wordstat-gettop)

| Setting | How to use it |
| --- | --- |
| `crawl` | `max_pages` sets the number of successful HTML pages (1–300). `max_requests` also counts requests for discovery, errors and redirects. Set `delay_sec` and `timeout_sec` in seconds. |
| `wordstat` | Set `hourly_limit`, `run_limit` and `rps` within your service quota. Retries consume attempts. Keep `retry_reserve` below both limits so there is room for initial requests. Set `retries` and the request `timeout` in this section. Use one `quota_path` for local projects sharing the same Yandex folder. |
| Demand and selection | `num_phrases` limits phrases requested from Wordstat per seed. `candidate_limit` limits the set sent for selection. `site.min_demand` defaults to one impression. |
| `models.author` and `models.critic` | Set each role's `context_tokens`, `max_input_tokens` and `max_output_tokens` for its model. Reserve context for the response. `structured_output: true` requests native JSON Schema support. With `false`, the agent requests JSON in the prompt and validates the response. Each role has its own `timeout` in seconds and `model_retries`. |
| `models.max_calls` and `models.review_limit` | The first covers both roles for the whole run, including retries. The second allows 1–9 critic attempts within that total. A revised set needs another full review. |
| `directory`, `journal`, `wordstat.quota_path` | Relative paths start in the YAML's directory. Defaults put results under `runs/` and the summary in `runs.jsonl`. Role instructions and the report template are loaded from the installation. |

## Run and read the result

From the agent directory, run one of these equivalent commands.

```sh
make run CONFIG=../client/config.yaml
```

```sh
.venv/bin/python scripts/seo_core_keywords.py --config ../client/config.yaml
```

Open the printed directory and check `status` in `run.json`.

Each row of `attempts.jsonl` records a request that was sent. Compare the local estimate in `estimated_input_tokens` with `input_tokens` when the provider reports it. If a local limit blocks a request before dispatch or restricts the selection, the agent records the phase, reason and limits in `diagnostics.jsonl`.

For partial responses, the author receives only the pages or queries that need correction. In `diagnostics.jsonl`, `page_validation` and `decision_validation` identify issues found in page records and decisions. For invalid responses, the attempts log records available details in `validation_issue`. A draft may retain valid decisions. A ready result requires the critic to approve the complete selection.

| Status | What to do |
| --- | --- |
| `ready` | Read `report.md` for coverage, page evidence and skipped phrases. A run that exhausted its Wordstat quota can still deliver an approved subset. Pass `core.json` and `site-profile.md` from this directory to SEO Keyword Manager. For SERP Matchup, use the same `core.json` and original site URL. |
| `draft` | Review the reason at the start of `report.md` and inspect `core.draft.json`. Only a fully approved set is ready to pass on. |
| `empty` | Read the report to see why the selection produced no usable phrases. Check the site's content, scope and minimum demand. |
| `error` | Check `reason` in `run.json` and any available report. For missing measurements, check folder access and quota. For model errors, inspect the attempts in `attempts.jsonl`. |
| `running` | The run has started. Wait for a final status. If the process stopped, the directory contains an unfinished run. |

In `core.json`, `measurement.date` records when the agent retrieved the figure. Wordstat's `totalCount` includes searches containing the seed keywords. Counts for overlapping phrases cannot be added to estimate cluster demand. Check the provider’s notices if data freshness matters. [Wordstat data availability](https://aistudio.yandex.ru/ru/docs/search-api/operations/wordstat-gettop)

Each rerun collects fresh inputs in a new directory. The direct Python command exits with code `0` for a ready result, `1` for a draft, empty result or run failure, and `2` for invalid settings or command-line arguments.
