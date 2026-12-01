# Competitor Finder: installation and use

## Installation

You need POSIX, Python 3.11 or later, and access to Yandex Search API and OpenRouter. From the installation directory, run:

```sh
make install
make init CONFIG=../client/config.yaml
```

If the required Python version has a different executable name, specify it: `make install PYTHON=python3.13`. `make init` creates the YAML and `.env` beside it if missing; it preserves existing files. Run the remaining commands from the installation directory as well.

## Configuration

In the selected YAML, set the site's root URL in `site.url`, one numeric Yandex region code in `site.region`, `search.folder_id`, and available OpenRouter models in `models.author.model` and `models.critic.model`. `top_n` selects 1–20 competitors.

Optionally set `site.region_name` to a region name verified with the user or Yandex. If the name is not confirmed, leave it `null`: the agent does not infer a place from the code alone.

Set `OPENROUTER_API_KEY` and `YANDEX_SEARCH_API_KEY` in `.env` beside the YAML. Do not share the completed file.

Optional `profile` points to a nonempty UTF-8 Markdown description of the site. Optional `core` points to a JSON keyword list. Only active entries are passed to the author, who selects phrases that fit the verified site profile. A list containing one active entry can look like this.

```json
[
  {
    "query": "machine repair",
    "cluster_id": "repair",
    "cluster_name": "Machine repair",
    "status": "active",
    "source": "manual",
    "target_page": "/services"
  }
]
```

`target_page` is optional. Use `excluded_domains` in the YAML to exclude sites. Relative input paths, `directory` and `journal` start in the YAML directory. [Configuration example](../../../config.example.yaml)

The YAML controls crawl, search, and model limits. By default, a run allows 36 author calls, one profile critic call without retries, and up to 3 list critic calls under `critic_max_calls`. Before the first attempt to read each candidate site, one place from `5 × top_n` is used. Search requests up to 250 results per phrase within the shared `search.max_calls` budget. Actual cost and coverage depend on the services, models, sites, and number of calls. Check your account prices and limits before running.

Before review, the author can request additional pages for all candidates in one response. The program follows the selected internal links and returns the collected texts together. After the critic raises a substantive objection, the author has one more such round for the entire run, limited to disputed candidates. If only one author call remains for ranking or revision, the author returns the final list immediately.

Each page read gets a `source_id` (P1, P2 and so on). The program uses the page’s final URL in the report. Before search, the critic checks the profile against the source pages. If the author omits the site’s purpose, the critic can recover it from the pages or explain what information is missing. If no source pages could be read, the program makes no model calls.

During candidate review, the program drops invalid sources individually. The critic checks the entire claim against the remaining sources and accepts accurate paraphrases. A candidate with no usable evidence requires revision. If the critic omits a decision or gives conflicting decisions for a domain, the agent asks again about that domain within the existing budget and keeps other approvals.

## Run and results

```sh
make run CONFIG=../client/config.yaml
make test
```

From the client directory, point Make at the installation and pass the absolute YAML path.

```sh
make -C /path/to/competitor-finder run CONFIG="$PWD/config.yaml"
```

`make test` checks the installation without keys or paid requests; in a working copy it also runs the tests. To use a project in another directory, set `CONFIG` to its YAML path. The command prints the run directory and any reason for a draft. When running `.venv/bin/python scripts/competitor_finder.py --config ../client/config.yaml` directly, exit codes are 0 for a completed list, 1 for a draft, and 2 for a configuration or file error. Reports are written in Russian.

By default, results are saved in `runs/<run_id>/` beside the YAML:

- `competitors.json` is an ordered array of unique domains without schemes or paths. Edit it and paste the array as the `competitors` value in SERP Matchup's YAML.
- `report.md` contains selection reasons, links, requested and confirmed counts, coverage limits, and reasons for a shortfall. Its order matches the JSON.
- `site-profile.md` is a site profile with evidence and links. It can be supplied as the SEO Keyword Manager profile; that agent also needs a keyword core.

Partial search results followed by completed review produce a final report with a coverage limitation. A complete search failure produces a draft. The author revises only disputed entries. If review stops early, including when the critic reaches its call limit, the agent saves a draft and records the reason. The draft includes up to `top_n` already approved finalists in their original ranking order.

The first objection creates `review.jsonl`. The log records the domain and reason, plus the URL when a page can be identified. A critic’s objection applies to the candidate entry as a whole and is recorded for each cited source. The action is `revise` when an entry needs a correction and `exclude` when a repeated failure removes the candidate.

The run directory also contains `run.json` with completion and budget details and `attempts.jsonl` with model requests, including the `profile_review` and `review` phases. `critic_calls` counts all critic calls, and `profile_critic_calls` is the subset for the profile. If any attempt has no known cost, `cost_usd` is `null` and `known_cost_usd` is the sum of known costs. Summaries are appended to `runs.jsonl` beside the YAML; `directory` and `journal` can be changed in the configuration.
