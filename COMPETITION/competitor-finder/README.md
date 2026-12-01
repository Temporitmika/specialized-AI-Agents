# Competitor Finder

English · [Русский](./README.ru.md)

Competitor Finder selects up to 20 competitors for a website in one Yandex search region. It reads the source site and candidate pages, checks the evidence with a critic model, and saves an editable domain list and a report. Results are written in Russian.

The agent covers service companies, manufacturers and suppliers, schools and training centres, and independent blogs. Online stores are outside its scope. A site's position in search results alone does not establish that it offers the service in the selected region.

## Quick start

You need a POSIX system, Python 3.11 or later, internet access, Yandex Search API access with a Yandex Cloud folder and API key, and an OpenRouter API key with access to author and critic models. Requests to these services can incur charges. `make` is optional.

A standalone copy was tested on macOS 27.2.1 (ARM64) with Python 3.13.12. Two runs with recorded service responses produced the domain list, site profile and report, with and without optional inputs.

Download or clone the repository and enter the agent directory. Keep `scripts/`, `src/`, `prompts/` and the supplied configuration examples together.

```sh
cd COMPETITION/competitor-finder
make install
make init
```

If needed, select the Python executable with `make install PYTHON=python3.13`. Initialization preserves existing files. Open the generated `config.yaml` and fill in the following settings.

1. Set `site.url` to the site's root URL and `site.region` to one numeric Yandex region code. Set `site.region_name` only if verified.
2. Set `search.folder_id` to the Yandex Cloud folder ID and `models.author.model` and `models.critic.model` to available OpenRouter model IDs. Set the author's token limits for the chosen model.
3. Set `top_n` from 1 to 20. Optionally provide paths to a Markdown `profile` and existing keyword `core`, and list `excluded_domains`.

Enter `OPENROUTER_API_KEY` and `YANDEX_SEARCH_API_KEY` in `.env` next to the selected configuration. Keep keys and results private.

```sh
make run
```

For a separate client directory, run `make init CONFIG=../client/config.yaml`, fill in the two files there, then run `make run CONFIG=../client/config.yaml`. Relative input and output paths are resolved from the YAML directory.

You can also set up the agent directly from its directory.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
if [ ! -e config.yaml ]; then cp -n config.example.yaml config.yaml; fi
if [ ! -e .env ]; then (umask 077; cp -n .env.example .env); fi
```

After filling in both files, start the search with the Python command.

```sh
.venv/bin/python scripts/competitor_finder.py --config config.yaml
```

Use `--config` to select another YAML. `make test` checks the installation without keys or paid requests. In a working copy containing tests, it also runs those tests. The direct command's `--help` describes its options in English.

## Configuration and limits

The [configuration example](./config.example.yaml) sets `top_n: 10`, up to 100 search calls, 300 crawled pages and 900 crawl requests. The agent can attempt to read up to `5 × top_n` candidate sites. Default model budgets are 36 author calls, one separate profile critic call and up to 3 list critic calls. Retries and other limits are configurable. Limits do not guarantee a maximum charge or complete coverage.

By default, each model uses `structured_output: false` and Pydantic AI `PromptedOutput`, with the response schema in the prompt. Set `structured_output: true` under `models.author` or `models.critic` to use `NativeOutput` with a strict JSON schema. The chosen model and provider must support that mode. Function calling is not required.

The optional profile is a Markdown file. The optional keyword list is a JSON array. The author uses active entries that match the verified site profile. Both inputs can be omitted. The agent then builds its profile and queries from the source pages. [Input formats and selection process](./docs/instructions/en/guide.md)

## Results and status

Each run creates its own directory under `runs/` beside the configuration.

- `competitors.json` — ordered unique domains for editing or use in SERP Matchup.
- `report.md` — reasons, source links, counts and coverage limitations.
- `site-profile.md` — the source site's profile and evidence.
- `run.json` and `attempts.jsonl` — run details and model attempts. `review.jsonl` appears on the first candidate objection. The shared journal, `runs.jsonl`, is beside the configuration by default.

`completed` means the run finished and the list can contain fewer domains than requested, including zero. The report explains any shortfall or partial search coverage. A `draft` gives the reason the run stopped and retains any candidates already approved.

For the direct Python command, exit code `0` means completed, `1` means draft, and `2` means a configuration, file or command-line error. `make` can return its own nonzero code.

## Data and costs

Yandex receives the search phrases, region code and folder ID. OpenRouter and the selected model providers receive collected page text and URLs, the optional profile, active keywords and target pages, and material for review. The agent also requests pages from the source and candidate sites. Run costs depend on search and model usage. If a model attempt has no reported cost, `run.json` records `cost_usd: null` and puts the sum of reported amounts in `known_cost_usd`.

## Documentation and license

- [English guide](./docs/instructions/en/guide.md) · [Russian guide](./docs/instructions/ru/guide.md)
- [Configuration example](./config.example.yaml) · [Key file example](./.env.example)
- [MIT license](../../LICENSE)
