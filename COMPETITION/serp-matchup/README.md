# SERP Matchup

English · [Русский](README.ru.md)

SERP Matchup shows which page from your site ranks highest in Yandex for each selected keyword cluster. It compares that page with the highest-ranking external result and, optionally, the highest-ranking result from your list of competitors. The report shows the positions, the evidence from each pair of pages and suggested edits to specific URLs. You can run it in English or Russian.

## Quick start

Use Python 3.13 on a Unix-like system. The agent uses Unix file locking and signal handlers. Installation and execution were verified with Python 3.13.12 on macOS (arm64).

From the root of the `specialized-ai-agents` repository, enter the agent directory and install its runtime dependencies in a virtual environment.

```sh
cd COMPETITION/serp-matchup
python3.13 -m venv .venv
.venv/bin/python -m pip install \
  'httpx==0.28.1' 'httpx2==2.13.0' 'openai==3.16.2' 'pydantic==2.13.5' \
  'pydantic-ai-slim[openrouter]==2.42.0' 'python-dotenv==1.2.3' \
  'PyYAML==6.0.3' 'selectolax==0.4.11'
```

Create the working files for your first run. The copies preserve any existing files with those names.

```sh
cp -n config.example.yaml config.yaml
cp -n examples/core.example.json core.json
(umask 077; cp -n .env.example .env)
```

1. **Set up Yandex Search API.** Use a service account with the `search-api.webSearch.user` role and an API key with the `yc.search-api.execute` scope. Enter the key as `YANDEX_SEARCH_API_KEY` in `.env` and the cloud folder ID as `serp.folder_id` in `config.yaml`. [Yandex Search API setup](https://aistudio.yandex.ru/ru/docs/search-api/operations/web-search-sync)
2. **Set up OpenRouter.** Enter your key as `OPENROUTER_API_KEY` in `.env`. Set `models.author.model` and `models.critic.model` to model IDs available to your account. Both roles can use the same model. Each role's `structured_output: false` asks for JSON in the prompt. Use `true` for a model and provider that support a strict JSON schema. [API keys](https://openrouter.ai/settings/keys) · [Models](https://openrouter.ai/models) · [Structured outputs](https://openrouter.ai/docs/guides/features/structured-outputs)
3. **Choose the site and queries.** In `config.yaml`, replace `site` with your site's root HTTP(S) URL and set `serp.region` to the numeric search region. Set `language: ru` for a Russian report. Replace the sample phrases and targets in `core.json` with your own. Each target must be a root-relative path or a full URL on the configured site. [Sample configuration](config.example.yaml) · [Sample keyword list](examples/core.example.json) · [Yandex region codes](https://aistudio.yandex.ru/ru/docs/search-api/reference/regions)

Run the comparison from the agent directory. The command uses the two external services and prints a JSON summary with the path to the report when one was saved.

```sh
.venv/bin/python scripts/serp_matchup.py --config config.yaml
```

To run from another directory, use the absolute paths to the agent's Python interpreter, script and your chosen configuration. Relative paths in `core`, `output.directory` and `output.journal` start in the configuration directory. Place `.env` alongside that configuration.

```sh
agent_dir="/absolute/path/to/specialized-ai-agents/COMPETITION/serp-matchup"
"$agent_dir/.venv/bin/python" "$agent_dir/scripts/serp_matchup.py" --config "/absolute/path/to/config.yaml"
```

## How pages are selected

For each phrase you want to compare, supply `query`, `cluster_id`, `cluster_name`, `source`, `target_page` and a measured frequency in `measurement.value`. Set `status` to `active`. Include `measurement.date` and `measurement.regions` when known. The agent reads the keyword list and selects the active phrase with the highest measured frequency in each cluster. Zero is a valid measurement. Ties go to the first phrase in file order. The agent then processes up to `clusters.max_per_run` clusters, starting with the highest frequencies.

For example, the sample repair cluster contains “ремонт кофемашин” (1,000) and “ремонт кофемашин с выездом” (350). The first phrase goes to Yandex. Suppose your site’s guide ranks 8th, its target page `/remont` ranks 15th, and an external service page ranks 1st. The agent compares the guide with that service page and records the target page's position separately. If none of your pages appear in the observed results, it uses `/remont` for comparison. If the same rival page is also the best result among your listed competitors, one comparison covers both roles.

Set `serp.depth` to the number of positions to check per phrase (1–250). An interrupted or incomplete measurement can establish observed positions. Only complete measurements establish that a site is absent within the checked depth and contribute to aggregate visibility. The crawler extracts headings and other features from the returned HTML. Pages that rely on JavaScript may yield little evidence. The author assesses differences in page purpose and content, and the critic checks the report against the collected facts. [Comparison guide](docs/instructions/en/guide.md)

## Other settings

| Setting | Effect |
| --- | --- |
| `language` | Selects the report language, `en` (default) or `ru`. Both use Yandex's Russian search type. |
| `competitors` | Lists domains for the optional extra comparison. An empty list keeps the top external result. |
| `serp.rps`, `serp.retries` | Limit search requests per second and retries per search request. Pagination and retries count toward the rate limit. |
| `crawl.respect_robots`, `crawl.delay_sec` | Control robots.txt checks and the minimum interval between page requests. |
| `serp.timeout`, `crawl.timeout`, `models.timeout`, `run_timeout` | Limit one search request, one page request, one model attempt and the full run, respectively, in seconds. |
| `models.model_retries`, `review.max_iterations` | Limit extra attempts for each model call and the number of critic reviews. A single review allows no subsequent revision. |

## Read the results

With the default settings, `runs/<run_id>/report.md` holds the latest saved report. In the same directory, `data.json` holds the collected rankings, page pairs, findings and review notes, and `attempts.jsonl` records model attempts. The command appends its summary to `runs.jsonl`. For changes in rank across runs, the agent looks up a previous complete measurement for the same query, site, region, depth and search method.

| Summary field | Interpretation |
| --- | --- |
| `status` | `ok` means collection and review completed without gaps or open notes. `partial` means a saved report has gaps, outstanding notes or a later failure. `error` means the run failed before saving a report. `aborted` means a handled stop signal or the overall timeout interrupted the run. |
| `reason` | Gives the specific outcome. For example, `review_timeout` means a critic call timed out. A `partial` result with `collection_gaps` can still have an accepted review. |
| `review_state` | `accepted` means the critic reviewed the saved version and returned no notes. `changes_requested` means that version has open notes. `not_reviewed` means the saved version has no completed review. `no_report` means no version was saved. |
| `report_version`, `reviewed_version` | Identify the last saved version and the version most recently reviewed. Check them if the run stopped during revision or review. |

The command exits with code 0 for `ok` and `partial`, and 1 for `error` and `aborted`. If the configuration cannot be read, the command returns `invalid_config` before creating a run.

## API usage and data

Yandex Search API receives each selected phrase, the region, cloud folder ID and search parameters. The agent fetches the selected pages directly from their sites. OpenRouter receives the queries, URLs, observed positions and extracted page features for the author. The critic receives the report and supporting facts, including selected keyword measurements. When revising, the author also receives the reviewed report and the critic's notes.

The summary's `yandex_requests` counts search requests including retries. Check Yandex billing for the charge. `openrouter_cost_usd` adds only the costs OpenRouter supplied. `openrouter_attempts_without_cost` counts attempts for which the cost is unknown. See `attempts.jsonl` for available token counts and costs by attempt.

## License

[MIT](../../LICENSE)
