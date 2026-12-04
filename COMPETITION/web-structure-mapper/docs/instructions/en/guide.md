# Web Structure Mapper: installation and use

## Setup and run

You need a POSIX system, Python 3.11 or later, internet access and an OpenRouter key. Start in the public repository root.

```sh
cd COMPETITION/web-structure-mapper
make install
make init CONFIG=../../../mapper-client/config.yaml
```

Set `PYTHON` on `make install` if needed. Initialization preserves existing files. In the selected YAML, set `site` and `competitors` to HTTP(S) addresses, choose available OpenRouter model IDs for `models.author.model` and `models.critic.model`, and adjust their token limits to match the models. Put `OPENROUTER_API_KEY` in `.env` beside that YAML. Keep it private. See the [configuration example](../../../config.example.yaml) and [key file example](../../../.env.example).

`language: en` is the default. Set `language: ru` for a Russian report and model discussion. Names, quotations and URLs retain their original form. Technical status values in JSON remain the same.

```sh
make run CONFIG=../../../mapper-client/config.yaml
make test
```

`make test` checks the installation without keys or paid requests and runs tests when present. The [README](../../../README.md) also shows direct setup and execution without `make`. Relative output paths are resolved from the YAML directory.

## Crawl and comparison

In the example, `crawl.max_pages_per_site` is 100 and `crawl.max_requests_per_site` is 300. The delay (`delay_sec`) is 1 second and the timeout (`timeout_sec`) is 30 seconds. `crawl` settings control these limits separately per site. The crawler checks `robots.txt`, follows its rules and observes its crawl delay when greater than the configured delay. It uses site links and sitemap information to build maps. Skipped addresses and reasons appear in coverage. Limits and inaccessible pages can leave a map incomplete.

Python builds maps without a model. Page text, tables of contents and individual documents provide evidence. Sections confirmed only through a sitemap are kept with an unknown parent. The author compares each site pair using section and evidence references. Each pair has a main call and at most one additional submission for unresolved material or after failure. Valid complete rows and recommendations from a truncated response are retained. An unfinished entry is skipped. A completed pair is saved before the next. For a large comparison the author receives sections, confirmed paths and an evidence sample. Full observations remain in `data.json`.

`models.author_max_calls` limits comparison submissions, including retries. `models.critic_max_calls` limits critic submissions, including parts of large requests and retries. Author responses to review comments have a separate allowance of one combined submission per round, up to 3 per run. These limits do not guarantee full coverage or a maximum charge.

## Review

The first review happens even for an empty result. The critic either agrees there is no basis for recommendations or identifies an overlooked opportunity. If no pairs are available, the critic receives site coverage and an empty row list. The author responds to comments. Open questions and discussion history move to the next round. After the third round the author has the final word. If submissions run out early, open questions remain in the technical data and confirmed recommendations enter the report.

## Results and status

By default, files are saved in `runs/<run_id>/` beside the YAML. Change the location using `output.directory`.

- `report.md` contains pair results, summary map, final recommendations, complete trees and coverage.
- `run.json` records status, reason, time, settings, crawl counts and model usage by role.
- `data.json` contains pages, omissions, observations, paths, mappings and discussions.
- `attempts.jsonl` contains one line per admitted model attempt, identified by `call_id`.
- `model-io.jsonl` records requests and responses with matching `call_id` values, when `output.save_model_io: true`.

`completed` means crawl, comparison and review finished, including a resolved absence of recommendations. `partial` indicates omissions, incomplete comparison or unfinished review. Available results are included. If an error prevents the report from being saved, `run.json` retains `error` and the reason. An abrupt stop can leave `running`. The direct Python command exits with 0 for both `completed` and `partial`, 2 for settings, key or argument errors, and 1 for handled run errors. `make` can return its own nonzero code.

`usage.known_cost_usd` sums reported costs. If any attempt lacks a reported cost, `usage.cost_usd` is `null`. With no attempts both values are 0. Site requests and model calls use the network. OpenRouter and the selected providers receive collected material used for comparison and review. The example saves model exchanges locally by default. Results and exchanges may contain site data. Protect them and set `output.save_model_io: false` if the exchange log is not needed.

## Reading the report

A pair comparison is complete within the constructed maps when an outcome is recorded for all level 1 and 2 sections of both maps and comparison was not interrupted. Crawl and map omissions can affect overall completeness even when a pair comparison is complete.

The home page is level 0. Summary rows group matched purposes at the first 2 levels below it. Cells list unique sections. Unmatched section counts are shown for each pair and their names appear in the site trees. A deeper equivalent or a mention inside a page is shown at its actual path or location. “Parent not established” means observations confirm a section but not its position in the tree.

“Not found in the reviewed pages” refers to inspected pages. “Insufficient data” means observations do not support a conclusion. Coverage groups skipped unique addresses by reason. Recommendations awaiting a decision remain in the technical data.

Find a report recommendation by its number in `data.json → recommendations[].number`. `evidence_ids` and `links` point to observations and pages. `version` is the current version. `last_reviewed_version` identifies the version associated with the latest critic decision and comment. `review_history` holds comments and author responses by round. Withdrawn recommendations are in `withdrawn_recommendations`; discussion of an empty result is in `empty_result_history`. Submission identifiers link to attempts and, when enabled, model exchanges.
