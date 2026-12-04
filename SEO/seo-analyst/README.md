# SEO Analyst — technical SEO audit of a website

**Agent version: 0.2.0**

English · [Русский](./README.ru.md) · [Agent catalog](../../README.md)

SEO Analyst audits a website’s technical SEO and helps identify pages that need fixes. It combines 32 automated and 7 semantic checks in a report with finding severity and example URLs.

## What you get

Prioritize fixes using finding severity, affected-page counts, example URLs and recommendations. Supported exceptions are listed separately while retaining the original findings.

<details>
<summary>Checks and scope</summary>

The supplied registry contains 39 SEO checks. Python handles 32 checks; the author model handles 7 checks requiring interpretation of page content.

| Area | Coverage |
| --- | --- |
| Crawlability and indexing | robots.txt, sitemap, HTTP errors, redirects, canonical URLs, index restrictions, internal links, crawl depth, sitemap-only pages and soft 404 signals |
| On-page SEO | Title and description length, H1 and heading levels, missing alt attributes, text length and duplicates, URL structure |
| Structured data and delivery | JSON-LD, required schema fields, breadcrumbs, Open Graph, Twitter Card, viewport, language, hreflang, certificates, mixed content and HTTP-to-HTTPS redirects |
| AI-assisted content review | Title relevance, title/H1 consistency, description quality, potential keyword cannibalization, alt text meaning, schema suitability and Open Graph text relevance |

The [SEO audit guide](./docs/instructions/en/guide.md) explains the rules and their exceptions. These are the tool's audit criteria, not a guarantee of search engine rankings. The agent does not measure search traffic, backlinks, keyword positions or Core Web Vitals, and does not edit your website.

</details>

## Example result

**Illustrative example:** “Important — `https://example.com/services` has no description. Add a unique description of 70–160 characters.” Check B2’s severity and rule appear in the [rule registry](./criteria/rules.yaml).

## Requirements

You need Python 3.13, access to the site and OpenRouter, an OpenRouter API key and sufficient credit. Obtain the site owner’s permission to crawl; model requests may incur charges. `make` is optional; Chromium is needed only for JavaScript rendering.

## Quick start

Start at the root of the `specialized-ai-agents` repository. Keep `scripts/`, `criteria/`, `prompts/` and `docs/instructions/` together.

```sh
cd SEO/seo-analyst
make install
make init
```

Edit the generated files:

1. In `config.yaml`, replace `https://example.com` with your site's starting URL.
2. Replace `YOUR_AUTHOR_MODEL_ID` and `YOUR_CRITIC_MODEL_ID` with exact IDs from the [OpenRouter model catalog](https://openrouter.ai/models). Both roles may use the same model.
3. Set `language: en` or `language: ru`.
4. In `.env`, fill in `OPENROUTER_API_KEY`. Do not put the key in YAML or commit it.

```sh
make run
```

This command starts a website crawl and model requests that may incur charges. The terminal prints the final status and result directory.

<details>
<summary>Compatibility check</summary>

An independent copy was tested on macOS 27.2.1 (ARM64) with Python 3.13.12. All pinned dependencies installed in a clean environment from wheels verified against PyPI. Full audits in both languages completed with simulated website and model responses. Live model calls and JavaScript rendering remain outside this compatibility check.

</details>

<details>
<summary>Without make and JavaScript rendering</summary>

Without `make`, use these equivalent commands from the agent folder:

```sh
python3.13 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
if [ ! -e config.yaml ] && [ ! -L config.yaml ]; then cp config.example.yaml config.yaml; fi
if [ ! -e .env ] && [ ! -L .env ]; then (umask 077; cp .env.example .env); fi
```

Fill in `config.yaml` and `.env` as described above, then run:

```sh
.venv/bin/python scripts/seo_report.py --config config.yaml
```

For a site that needs JavaScript rendering, install the browser and set `crawl.render_js: true` before running:

```sh
make install-browser
# Direct equivalent:
.venv/bin/python -m playwright install chromium
```

</details>

<details>
<summary>Commands</summary>

Run these from the agent folder. The installation target installs the pinned dependencies in `.venv`; it is not an automatic update to newer package versions.

| Command | Purpose | Direct command or equivalent |
| --- | --- | --- |
| `make help` | Show available commands | This command table; script options: `.venv/bin/python scripts/seo_report.py --help` |
| `make install` | Create the Python environment and install dependencies | `python3.13 -m venv .venv`, then `.venv/bin/python -m pip install -r requirements.txt` |
| `make init` | Create local configuration and key files only when absent | The two conditional copy commands in Quick start |
| `make install-browser` | Install Chromium for optional JS rendering | `.venv/bin/python -m playwright install chromium` |
| `make run` | Audit the site in `config.yaml` | `.venv/bin/python scripts/seo_report.py --config config.yaml` |
| `make run CONFIG="config.client.yaml"` | Select another configuration | `.venv/bin/python scripts/seo_report.py --config "config.client.yaml"` |
| `make version` | Print the agent version without a key or configuration | `.venv/bin/python scripts/seo_report.py --version` |

To run from another working directory, replace the example paths with your actual paths:

```sh
make -C "/path/to/seo-analyst" run CONFIG="/path/to/client/config.yaml"
# Direct equivalent:
"/path/to/seo-analyst/.venv/bin/python" "/path/to/seo-analyst/scripts/seo_report.py" \
  --config "/path/to/client/config.yaml"
```

The `.env` file must be next to the selected configuration. Relative output paths are resolved against that configuration's directory. Resource paths are resolved against the agent folder. A relative `CONFIG` supplied with `make -C` is relative to the directory selected by `-C`.

Press `Ctrl+C` to request interruption. There is no background service to start or stop, and no automatic scheduler or resume command. A new invocation creates a new run.

</details>

<details>
<summary>Configuration</summary>

Start with [config.example.yaml](./config.example.yaml). For ordinary use, edit only your configuration and `.env`; keep the supplied rules and model instructions intact.

| Setting | Default in the example | Meaning |
| --- | --- | --- |
| `site` | `https://example.com` | Starting HTTP or HTTPS URL; replace before use |
| `language` | `en` | Report and diagnostic language: `en` or `ru` |
| `crawl.max_pages` | `100` | Maximum successful HTML pages, not total HTTP requests |
| `crawl.delay_sec` | `0.5` | Crawl delay in seconds |
| `crawl.timeout_sec` | `30` | Site-request timeout in seconds |
| `crawl.respect_robots` | `true` | Observe robots.txt restrictions |
| `crawl.render_js` | `false` | Allow the additional browser pass when client rendering is detected |
| `crawl.user_agent` | `seo-analyst` | User-Agent for collection requests |
| `checks.skip` | `[]` | Check IDs to exclude, for example `[B6]` |
| `models.author.model` | `YOUR_AUTHOR_MODEL_ID` | Exact OpenRouter ID for analysis, drafting and revision |
| `models.critic.model` | `YOUR_CRITIC_MODEL_ID` | Exact OpenRouter ID for report review |
| `models.*.structured_output` | `false` | `false`: schema in the prompt; `true`: native strict JSON schema for analysis/review |
| `review.max_iterations` | `3` | Maximum critic reviews; at most two revisions with this value |
| `limits.model_timeout_sec` | `180` | Time limit for each model attempt |
| `limits.run_timeout_sec` | `1800` | Overall time budget checked at phase boundaries |
| `limits.model_retries` | `2` | At most three attempts per model call, including the initial attempt |
| `output.directory` | `runs` | Directory containing individual runs |
| `output.journal` | `runs.jsonl` | Shared run summary journal |

Use YAML numbers and booleans, not quoted strings, for numeric and boolean settings. Model IDs and the site are required. There is no model allowlist or automatic replacement of an unavailable model. Select a model with sufficient context and support for the requested parameters; model responses request up to 32,768 output tokens.

Structured analysis and review responses undergo local validation in both modes. Setting `structured_output: true` requires model/provider support; report text remains plain text. A value of `review.max_iterations: 1` means one critic review with **no subsequent author revision**.

</details>

<details>
<summary>How the audit works</summary>

1. Load the selected configuration, `.env`, rules and instructions; check the homepage before creating a run.
2. Crawl internal links and perform the programmatic SEO checks.
3. Ask the author model to perform the seven content checks using collected page data.
4. Generate the report from the findings, content analysis and supplied report template.
5. Ask the critic to review the report. If issues remain and another review is allowed, ask the author to revise it.

Pydantic AI sends all model requests through OpenRouter. The author and critic have no browsing or command-execution tools. Their instructions require them to preserve supplied URLs, counts, priorities and quotations. Generated conclusions still require human judgment.

</details>

## How to read the result

- `report.md` — the latest successfully written report, including a draft if a later phase fails.
- `findings.json` — programmatic findings and their evidence.
- `analysis.json` — accepted results of the AI-assisted checks.
- `attempts.jsonl` — one record per model attempt, with outcome, tokens and reported cost when available.
- `runs.jsonl` — a shared run journal with status, remaining reviewer issues and usage totals.

Files appear as each phase finishes; an early failure may leave no report or attempt log.

With default output settings, a run produces files under:

```text
runs/
  0001-example.com-YYYYMMDD-HHMM/
    findings.json
    analysis.json
    report.md
    attempts.jsonl
runs.jsonl
```

The directory name includes a run number, host and UTC timestamp. `findings.json`, `analysis.json` and the run summary include the agent version and chosen language. JSON field names and status identifiers stay in English; source quotations and URLs retain their original form.

| Status | Meaning |
| --- | --- |
| `ok` | Execution completed, including when the review limit was reached with issues remaining. Check `unresolved`; `ok` does not mean critic approval or a problem-free site. |
| `partial` | A later phase failed or a phase-boundary time check stopped the run after a report had been saved. |
| `error` | Execution failed before a report was saved. |
| `aborted` | Execution was interrupted, including when a report already existed. |

Successful audit execution returns exit code `0`; preflight or audit failures return `1`. Invalid command-line arguments, such as a missing `--config`, return `2`; `make` can also return its own nonzero code when a command fails. Preflight errors occur before the run directory is created and are not recorded in `runs.jsonl`. A time-limit failure is reported as `error` or `partial`, not as a separate final `timeout` status.

Summary totals count violated check records by severity, not the sum of affected URLs. A site can therefore have one finding affecting many pages. A supported exception in the report does not reduce the original finding count.

<details>
<summary>Limitations and troubleshooting</summary>

Failed attempts include `exception_types`: a bounded chain of fixed exception-type labels, with `unknown` for unrecognized types. Successful attempts have an empty list. Exception text, headers and tracebacks are not recorded.

Crawling and programmatic checks print their start and completion, plus elapsed time every 30 seconds while waiting. These messages show that the phase is still active; they do not count completed pages or prove that a network request is making progress.

The crawl follows internal links from the starting page. `www` and the bare domain are treated as one site; other subdomains are external. Sitemap URLs are checked but do not populate the crawl queue. Auxiliary-request and sitemap-sampling limits also apply, so a report describes the collected evidence rather than every possible page.

If both title and H1 are absent on more than one third of collected pages, the agent treats the site as client-rendered. With JS rendering disabled it stops. With rendering enabled, Playwright revisits already collected successful HTML pages; it does not crawl newly discovered rendered links. This is not a universal browser-based site crawl.

The overall time budget is not a hard wall-clock cutoff: an operation already in progress can continue. The deadline is checked before analysis, drafting and each critic review, but not before an author revision. A review that finishes after the deadline can therefore trigger one more paid revision before the next deadline check; a final review can finish with `ok` after the deadline. Individual model attempts have their own time limit. Temporary network errors, timeouts, rate limits, selected server errors and invalid structured responses share one retry budget. Authentication, insufficient credits, unsupported configuration and truncated responses do not trigger automatic retries. Context errors do not silently shorten input or switch models.

| Message or journal code | What to do |
| --- | --- |
| Cannot read configuration / `invalid_configuration` | Check the selected path, YAML syntax, required values and value types. |
| `missing_key` / `dotenv_unreadable` | Create a readable `.env` beside that configuration and populate `OPENROUTER_API_KEY`. |
| `resources_unreadable` / `invalid_rules` / `invalid_registry` | Restore the complete matching agent distribution, including rules, prompts and the English guide. |
| `homepage_unavailable` | Check the site URL and network access; the homepage must return a response below HTTP 400. |
| `js_rendered` / `playwright_missing` | Install dependencies and Chromium, then enable `crawl.render_js` if appropriate. |
| `authentication` / `insufficient_credits` | Correct the OpenRouter key or replenish credits. |
| `model_unavailable` / `unsupported_configuration` | Check the exact model ID and supported parameters, including strict output mode. |
| `invalid_request` / `length` | Check model context/output limits. Consider another model or a smaller crawl, then start a new run. |
| `rate_limit` / `service_error` / `network` / `timeout` | Inspect the attempt journal and service/network availability before retrying. |
| `certificate` | Resolve the API TLS trust problem; do not disable certificate verification. |
| `invalid_output` | The response still failed validation after the allowed attempts; review the selected model and settings. |
| `run_timeout` | Review the saved artifacts and time budget before starting again. |
| Cannot create or write audit results | Check output paths, write permissions and the existing journal. |

</details>

<details>
<summary>FAQ</summary>

**Do I need a ChatGPT, Claude or Codex subscription?** No. Model access uses an OpenRouter API key and credits; application subscriptions are not used.

**Can the author and critic use the same model?** Yes. Separate IDs are optional, and identical IDs do not cause a warning.

**Can I get a Russian SEO report?** Yes. Set `language: ru`. Both languages use the same checks; source quotations are not translated.

**Can I audit several sites?** Use one configuration per site and run them separately. Each configuration reads `.env` from its own directory. There is no batch-site command.

**Can I run the agent from another folder?** The commands above use explicit paths. Resources belong to the agent folder, while relative output paths belong to the selected configuration.

**Will fixing every finding improve rankings?** The agent reports issues against its supplied rules. It does not establish search-ranking causes or promise traffic growth.

</details>

## Data and costs

OpenRouter requests are paid according to the models and providers you choose. This agent does not enforce a dollar budget or the price restrictions used in its development examples. Crawl limits, retries and review iterations affect the amount of work but do not guarantee a maximum charge.

The model receives collected page URLs, metadata, headings, image URLs and alt text, structured-data types, text excerpts and findings. Analysis uses the first 500 words per collected HTML page and up to five finding examples per check. Report generation and review also receive full finding records and prepared evidence; review includes the current report. These data leave your machine through OpenRouter and its selected model provider. Local execution does not mean offline analysis.

The API key is read only from `.env` beside the selected configuration, without shell sourcing or environment-variable interpolation. It is used for authentication and is not intentionally included in model prompts or result files. The model connection verifies TLS certificates. The site crawler deliberately permits invalid site certificates so that the certificate check can report them.

`attempts.jsonl` records phase, role, model, attempt number, duration, outcome, error code, HTTP status, input/output tokens, reasoning tokens when reported (`reasoning_tokens`), visible response length in characters (`visible_output_chars`), normalized `finish_reason`, a validated provider identifier (`provider`) and reported USD cost. The text of reasoning is not recorded. Unknown finish reasons use `unknown`; unavailable provider identifiers use `null`. Missing usage values are `null`; reported zero remains zero. Summary totals add known values and count attempts with unknown values. A network interruption can leave actual charges unknown, so the local journal is not a replacement for the OpenRouter bill.

Local reports can contain site content and URLs. Keep `.env`, personal configurations and run outputs out of version control. If you use custom configuration names or output paths, add those destinations to your own ignore rules as needed. `.gitignore` does not protect files already tracked by Git.

## Documentation and license

- [English SEO audit guide](./docs/instructions/en/guide.md) — criteria, interpretation and recommendations supplied to the model.
- [Russian SEO audit guide](./docs/instructions/ru/guide.md) — guide for readers.
- [Rule registry](./criteria/rules.yaml) — check IDs, thresholds and severity levels.
- [Configuration example](./config.example.yaml) and [key-file example](./.env.example).
- [Agent operating instructions](./AGENTS.md) — scope and evidence rules for assisted operation.

Runtime code is in `scripts/`. Model instructions and the report template are in `prompts/`.

When reporting a problem, include the agent version, platform, safe error code and relevant attempt metadata. Remove keys, private URLs and sensitive page content. Changes to SEO criteria, thresholds or result semantics require an explicit decision; update both README languages together when behavior changes.

[MIT](../../LICENSE)
