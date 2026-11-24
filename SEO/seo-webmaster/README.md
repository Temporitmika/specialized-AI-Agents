# SEO Webmaster

[Русская версия](README.ru.md)

SEO Webmaster reads indexing, search query and diagnostic data for one verified site in Yandex Webmaster. It saves the full export and uses an author and a critic on OpenRouter to produce a Markdown report on what changed and what the site owner can do.

## Get access

1. Sign in to Yandex Webmaster and add the site's exact address, including the protocol and any `www` prefix. Verify ownership using a method offered for the site, or ask the owner to grant your Yandex ID access. [Verify site rights](https://yandex.com/support/webmaster/en/service/rights)
2. Register an application in Yandex OAuth with access to Webmaster site information. Authorize it while signed in to the account that has access to the site and copy the OAuth token. [Webmaster API authorization](https://yandex.com/dev/webmaster/doc/en/tasks/how-to-get-oauth)
3. Sign in to OpenRouter and create an API key for the author and critic. The agent sends the site data needed for the report to the selected models. [OpenRouter API keys](https://openrouter.ai/settings/keys)

## Install and configure

Start at the root of the `specialized-ai-agents` repository. You need Make and Python 3.13. A clean installation was verified on macOS 27.2.1 (arm64) with Python 3.13.12.

```sh
cd SEO/seo-webmaster
make install
make init
```

`make install` creates the `.venv` environment and installs the dependencies. `make init` copies the examples to `config.yaml` and `.env`, preserving existing files.

You can verify the dependencies and display the command-line options before entering credentials.

```sh
.venv/bin/python -m pip check
.venv/bin/python scripts/seo_webmaster.py --help
```

In `config.yaml`, set `site` to the address verified in Webmaster. The example uses English for the report and terminal messages. Set `language` to `ru` for Russian.

| Setting | What it controls |
| --- | --- |
| `window.indexing_days`, `window.queries_days` | Days of indexing and search query data respectively. The query window accepts 1–14 days. |
| `queries.top_by_impressions`, `queries.outliers` | How many queries to explain by total impressions, plus how many to add by change in impressions between the two halves of the period. The full export retains all collected queries. |
| `diagnostics.skip` | List of diagnostic codes to skip. An empty list applies no exclusions. |
| `models.author.model`, `models.critic.model` | OpenRouter IDs. The example uses `openai/gpt-6-luna` for writing and `deepseek/deepseek-v4.1-flash-1017` for review. Replace either ID or use the same ID for both. [Model catalog](https://openrouter.ai/models) |
| `models.critic.structured_output` | The default, `false`, requests JSON in the instructions. Set `true` to send a response schema to a critic that supports structured output. |
| `models.max_output_tokens`, `models.timeout`, `models.model_retries` | Both roles allow up to 24,576 output tokens and 180 seconds per attempt by default. One retry allows at most two attempts per call. |
| `webmaster.timeout`, `webmaster.retries`, `run_timeout` | Seconds per Webmaster request attempt, retries after the first attempt, and seconds for the whole run. |
| `review.max_iterations` | Maximum number of reviews, including the first. The default of 2 allows the critic to check one revised report. |
| `output.directory`, `output.journal` | Run directory and summary journal. Relative paths start in the directory containing the selected configuration. |

In the `.env` beside the selected configuration, paste the Yandex token after `YANDEX_WEBMASTER_TOKEN=` and the OpenRouter key after `OPENROUTER_API_KEY=`. The agent reads its prompts and report guide from the installation directory. [Guide to interpreting the report](docs/instructions/en/guide.md)

## Run

From the agent directory, start a run with the configured site and models. This reads Yandex Webmaster data and makes paid requests through OpenRouter.

```sh
make run CONFIG=config.yaml
```

To run the agent directly, use the Python interpreter from its environment.

```sh
.venv/bin/python scripts/seo_webmaster.py --config config.yaml
```

From another directory, substitute the absolute paths to your installation and configuration. Keep `.env` beside the configuration you select.

```sh
agent_dir="/absolute/path/to/specialized-ai-agents/SEO/seo-webmaster"
"$agent_dir/.venv/bin/python" "$agent_dir/scripts/seo_webmaster.py" --config "/absolute/path/to/config.yaml"
```

## Read the result

The command prints the path to the saved report when one exists. By default, `runs/<run_id>/report.md` holds the latest complete version, `data.json` in the same directory holds the export, calculated metrics and query selection, and `attempts.jsonl` records individual model attempts.

Find the matching `run_id` in `runs.jsonl`. The `report_path` field points to the saved file, or is `null` when no report was saved. Read `review_status` to determine whether the critic checked that exact version.

| `review_status` | Meaning |
| --- | --- |
| `accepted` | The critic reviewed the saved text and returned no findings. |
| `changes_requested` | The critic reviewed the saved text. `review_findings` gives the number of outstanding findings. |
| `unreviewed` | If a report exists, its saved version still awaits review, even if `reviews` counts an earlier review. |

The separate `status` field describes the whole run.

| `status` | What to do |
| --- | --- |
| `ok` | Open the accepted report. All requested data blocks were collected. |
| `partial` | Read the saved report alongside `reason` and `skipped_blocks`. A block may be missing, the critic may still have findings at the review limit, or a later step may have failed. |
| `error` | Read the terminal diagnostic and the journal entry if available. Check the configuration, credentials and site access. |
| `aborted` | The run was interrupted. Check `report_path` for a report saved before the interruption. |

The Python command exits with 0 for `ok` and 1 for the other run statuses. For a failed model request, look up its phase, model and outcome in `attempts.jsonl`.

## Data sent to OpenRouter and costs

Each model receives the site address, Webmaster `user_id` and `host_id`, reporting dates, collected indexing and diagnostic data, URL samples, the calculated metrics and selected queries with daily figures. The full list of collected queries is saved locally in `data.json`. The critic also receives the current report. For a revision, the author receives that report and the critic's findings. Keep the local export, reports, journals and credentials private.

In `attempts.jsonl`, `cost_usd` is the cost reported for that attempt, including retries. A missing price is recorded as `null`. In `runs.jsonl`, `known_cost_usd` sums the reported prices and `incomplete_attempts` counts attempts missing a price or either token count. If prices are missing, consult OpenRouter for the billed amount.

## License

[MIT License](../../LICENSE)
