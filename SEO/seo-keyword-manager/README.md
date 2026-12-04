# SEO Keyword Manager — update an existing keyword list with Yandex Wordstat

**Agent version: 0.2.0**

English · [Русский](README.ru.md) · [Agent catalog](../../README.md)

This AI agent updates an existing keyword list for one site using Yandex Wordstat data. It saves a report of calculated changes and separately records whether they were applied.

## What you get

Fresh measurements reveal demand changes and help select phrases for the core. The report explains decisions, while the journal shows whether they were applied to the working file.

## Example result

**Illustrative result.** The sample gardening blog tracks “как поливать комнатные растения” (how to water houseplants). Suppose two measurements for the same region and method drop from 200 to 120. With the default settings, the agent can recommend marking the phrase for observation. The report explains the decision. Check `application.state` in `run.json` to see whether the working file was updated. [Sample keyword list](examples/core.example.json) · [Blog profile](examples/site-profile.md)

## Requirements

Python 3.13, a system with POSIX locks and signals, a site profile and JSON core, OpenRouter access and Wordstat access through Yandex Cloud. **A run can replace the configured core file and incur model charges.** Check the path, access and limits before running.

## Quick start

From the repository root, enter the agent directory and prepare the example.

```sh
cd SEO/seo-keyword-manager
python3.13 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
cp -n config.example.yaml config.yaml
(umask 077; cp -n .env.example .env)
cp -n examples/site-profile.md site-profile.md
cp -n examples/core.example.json core.json
```

`make install` creates the same environment. `make init` creates the same four local files and preserves existing copies. Use the fictional profile and core for a trial. For a site of your own, supply a UTF-8 profile with its scope, audience and excluded topics, plus a JSON array of keyword records. Each working phrase needs `query`, `cluster_id`, `cluster_name`, `status` and `source`. Preserve existing cluster IDs and measurement conditions. [Example site profile](examples/site-profile.md) · [Example keyword core](examples/core.example.json)

1. Create an OpenRouter API key, set its spending limit and enter the key as `OPENROUTER_API_KEY` in `.env`. Set `models.author.model` and `models.critic.model` to model IDs from the catalog. Both roles can use the same model. Set `structured_output: true` only for a model that supports strict JSON Schema output. With `false` the schema is included in the instructions and the agent validates the response locally. [OpenRouter authentication](https://openrouter.ai/docs/api_reference/authentication) · [Model catalog](https://openrouter.ai/models) · [Structured outputs](https://openrouter.ai/docs/guides/features/structured-outputs)
2. Choose a Yandex Cloud folder, grant a service account the `search-api.webSearch.user` role on that folder and create an API key scoped to `yc.search-api.execute`. Put the folder ID in `wordstat.folder_id` and the key in `.env` as `YANDEX_SEARCH_API_KEY`. Choose numeric region IDs in `wordstat.regions`. The example uses `225` for Russia. Check Wordstat's data availability when you need to measure fresh demand. [Wordstat access](https://aistudio.yandex.ru/ru/docs/search-api/operations/wordstat-gettop) · [Region codes](https://aistudio.yandex.ru/ru/docs/search-api/api-ref/Wordstat/getRegionsTree) · [Wordstat data](https://aistudio.yandex.ru/ru/docs/search-api/concepts/wordstat)
3. Set `language` to `en` or `ru` for the report and explanations. Set `query_language` to `en` or `ru` for new queries. An English report can describe a Russian core. Edit `site.name` and the input and output paths as needed. The agent reads `.env` beside the selected configuration and resolves relative user paths from that directory.

<details>
<summary>Advanced settings</summary>

| Settings | What they control |
| --- | --- |
| `demand.seed_limit`, `demand.num_phrases`, `demand.candidate_limit` | How many existing phrases to measure, how many related phrases to request from Wordstat and how many candidates to send for selection. |
| `demand.min_count`, `demand.move_pct`, `demand.borderline_factor`, `demand.low_streak_limit` | Minimum count for consideration, threshold for significant movement, previous-count multiplier for eligibility for observation and number of consecutive comparable low measurements before exclusion. |
| `selection.hypothesis_limit`, `selection.recent_excluded_limit`, `selection.review_limit` | How many hypotheses to request, how many recent exclusions to show the author and how many reviews to allow. One review allows zero revisions. |
| `wordstat.hourly_limit`, `wordstat.run_limit`, `wordstat.retry_reserve`, `wordstat.rps` | Limits for the rolling hour and this run, reserved retry slots, and request rate. Use the same `wordstat.quota_path` for all local configurations of the same Yandex folder to share quota and rate accounting. |
| `wordstat.timeout`, `wordstat.retries`, `models.timeout`, `models.model_retries`, `models.max_output_tokens` | Request timeouts in seconds, retry limits and the response-token limit. Each model call has at most `model_retries + 1` attempts, including retries for invalid responses. |

</details>

The agent replaces the configured core file after the critic accepts the decisions, the report is saved and verified, and the working core still matches the copy read at the start. Quota exhaustion, lack of measurements or unresolved review issues prevent replacement. If only some measurements fail, the agent can apply the reviewed results for the measured subset.

```sh
python scripts/seo_keywords.py --config config.yaml
```

<details>
<summary>Run with Make or another configuration file</summary>

`make run` uses `.venv` and `config.yaml`. To select another configuration, pass `CONFIG=/path/to/config.yaml` to `make run` or pass its path directly to `--config`.

</details>

## How to read the result

The command prints the outcome and the report path when a report is available. With the example settings the report is at `runs/<run_id>/report.md`. It describes the calculated result. Open `run.json` in that directory to see completed phases, `report_written` and `application.state`. `applied` means the run replaced the core. `not_applied` means the run left the core untouched. `attempts.jsonl` records model attempts, and `runs.jsonl` summarizes each finished run, including `core_applied`, Wordstat calls, known model usage and attempts with incomplete usage data. If the summary journal fails, use the record in the run directory.

Exit codes are `0` for `ok`, `2` for `partial`, `1` for `error`, and `130` for `aborted`. For a partial result, check `core_applied`. The measured subset can be applied following critic approval.

The program holds an exclusive lock beside the core from the initial read through replacement. Keep the lock file in place. For `core.json` it is `.core.json.lock`. A competing run for the same core path stops with `core_locked`. The program checks the working file immediately before atomically replacing it. Make manual edits between runs. An editor that ignores the lock can still write after that last check.

<details>
<summary>Diagnose a forced stop</summary>

After a forced stop without a final record, open `run.json`. Check the report against `report_sha256` if that checksum was recorded. With `application.state: prepared`, compare the working core's SHA-256, device and inode with `application.before` and `application.candidate`. A match with `candidate` confirms application. If the staged file is still at `application.temporary_path`, replacement did not take place. Atomic replacement removes that temporary name. Check it before cleaning up temporary files manually. A new run reads the actual core and creates its own directory.

</details>

## Data and costs

A live run sends the Yandex Cloud folder ID, selected phrases and region IDs to Wordstat. The models called through OpenRouter receive the site profile, selected fields from working keyword records and recent exclusions. Later requests include measured demand, candidates, review decisions and the data used to write the report. Both services use the credentials and quotas you configure. The run summary in `runs.jsonl` records known model costs and the number of attempts with incomplete usage data.

## Documentation and license

[Selection and measurement guide](docs/instructions/en/guide.md) · [Configuration example](config.example.yaml) · [MIT license](../../LICENSE)
