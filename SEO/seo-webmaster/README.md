# SEO Webmaster — analyze indexing and search queries in Yandex Webmaster

**Agent version: 0.2.0**

English · [Русский](./README.ru.md) · [Agent catalog](../../README.md)

SEO Webmaster analyzes indexing and search queries for one verified site in Yandex Webmaster. It saves the full export and prepares a report on changes and actions for the site owner.

## What you get

Compare changes in indexing, search queries and diagnostics to decide which pages and issues to investigate. The full export in `data.json` lets you check the conclusions in `report.md` against collected data; an author and critic on OpenRouter prepare and review the text.

## Example result

**Illustrative example:** indexed pages fell from 120 to 100 and diagnostics reported an accessibility issue. The report suggests checking affected URLs and investigating the drop. The [guide](./docs/instructions/en/guide.md) describes the metrics and how to interpret them.

## Requirements

You need Make, Python 3.13, access to one verified site in Yandex Webmaster, an OAuth token and an OpenRouter key. Model requests through OpenRouter may incur charges.

1. Sign in to Yandex Webmaster and add the site's exact address, including the protocol and any `www` prefix. Verify ownership using a method offered for the site, or ask the owner to grant your Yandex ID access. [Verify site rights](https://yandex.com/support/webmaster/en/service/rights)
2. Register an application in Yandex OAuth with access to Webmaster site information. Authorize it while signed in to the account that has access to the site and copy the OAuth token. [Webmaster API authorization](https://yandex.com/dev/webmaster/doc/en/tasks/how-to-get-oauth)
3. Sign in to OpenRouter and create an API key for the author and critic. The agent sends the site data needed for the report to the selected models. [OpenRouter API keys](https://openrouter.ai/settings/keys)

## Quick start

Start at the root of the `specialized-ai-agents` repository.

```sh
cd SEO/seo-webmaster
make install
make init
```

`make install` creates the `.venv` environment and installs the dependencies. `make init` copies the examples to `config.yaml` and `.env`, preserving existing files.

In `config.yaml`, set `site` to the address verified in Webmaster. The example uses English for the report and terminal messages. Set `language` to `ru` for Russian.

Check that your OpenRouter account has access to the model IDs in `models.author.model` and `models.critic.model`. Replace them if needed.

In the `.env` beside the selected configuration, paste the Yandex token after `YANDEX_WEBMASTER_TOKEN=` and the OpenRouter key after `OPENROUTER_API_KEY=`.

From the agent directory, run:

```sh
make run CONFIG=config.yaml
```

Open `report.md` at the path printed in the terminal.

<details>
<summary>Verify installation</summary>

You can verify the dependencies and display the command-line options before entering credentials.

```sh
.venv/bin/python -m pip check
.venv/bin/python scripts/seo_webmaster.py --help
```

</details>

<details>
<summary>Compatibility check</summary>

A clean installation was verified on macOS 27.2.1 (arm64) with Python 3.13.12.

</details>

<details>
<summary>Settings and alternative commands</summary>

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

The agent reads its prompts and English guide for the models from the installation directory.

To run the agent directly, use the Python interpreter from its environment.

```sh
.venv/bin/python scripts/seo_webmaster.py --config config.yaml
```

From another directory, substitute the absolute paths to your installation and configuration. Keep `.env` beside the configuration you select.

```sh
agent_dir="/absolute/path/to/specialized-ai-agents/SEO/seo-webmaster"
"$agent_dir/.venv/bin/python" "$agent_dir/scripts/seo_webmaster.py" --config "/absolute/path/to/config.yaml"
```

</details>

## How to read the result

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

## Data and costs

Each model receives the site address, Webmaster `user_id` and `host_id`, reporting dates, collected indexing and diagnostic data, URL samples, the calculated metrics and selected queries with daily figures. The full list of collected queries is saved locally in `data.json`. The critic also receives the current report. For a revision, the author receives that report and the critic's findings. Keep the local export, reports, journals and credentials private.

In `attempts.jsonl`, `cost_usd` is the cost reported for that attempt, including retries. A missing price is recorded as `null`. In `runs.jsonl`, `known_cost_usd` sums the reported prices and `incomplete_attempts` counts attempts missing a price or either token count. If prices are missing, consult OpenRouter for the billed amount.

## Documentation and license

- [English report guide](./docs/instructions/en/guide.md) — supplied to the model.
- [Russian report guide](./docs/instructions/ru/guide.md) — for readers.
- [Configuration example](./config.example.yaml).

[MIT License](../../LICENSE)
