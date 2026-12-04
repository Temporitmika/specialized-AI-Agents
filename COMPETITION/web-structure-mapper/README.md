# Web Structure Mapper

English · [Русский](./README.ru.md)

Web Structure Mapper compares the structure of a site with the structures of its selected competitors. It builds site maps from observed pages, compares sections, and saves a report with recommendations and supporting evidence.

## Quick start

You need a POSIX system, Python 3.11 or later, internet access, and an OpenRouter API key with access to author and critic models. Model requests can incur charges. `make` is optional.

Start in the repository root. These commands keep the project files in a sibling directory named `mapper-client`.

```sh
cd COMPETITION/web-structure-mapper
make install
make init CONFIG=../../../mapper-client/config.yaml
```

Choose another Python executable with `make install PYTHON=python3.13` if needed. Initialization creates the YAML and adjacent `.env` only when missing. In `../../../mapper-client/config.yaml`, set `site`, the `competitors` addresses, and available OpenRouter model IDs in `models.author.model` and `models.critic.model`. Check the models' token limits and adjust the settings. Set `OPENROUTER_API_KEY` in `../../../mapper-client/.env`.

```sh
make run CONFIG=../../../mapper-client/config.yaml
```

English is the default report language. Set `language: ru` in the YAML for Russian. Section names, quotations and URLs retain their original form.

You can also install the agent directly from its directory.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
mkdir -p ../../../mapper-client
if [ ! -e ../../../mapper-client/config.yaml ]; then cp -n config.example.yaml ../../../mapper-client/config.yaml; fi
if [ ! -e ../../../mapper-client/.env ]; then (umask 077; cp -n .env.example ../../../mapper-client/.env); fi
```

After editing both files, run the agent.

```sh
.venv/bin/python scripts/web_structure_mapper.py --config ../../../mapper-client/config.yaml
```

`make test` checks the installation without keys or paid requests. It also runs the tests if present. See the [guide](./docs/instructions/en/guide.md) for crawl limits, review and interpreting results.

## Results

By default, each run is saved in `runs/<run_id>/` beside the YAML. `output.directory` changes the location.

- `report.md` contains comparisons, recommendations, site trees and coverage.
- `run.json` contains status, settings, counts and model usage.
- `data.json` contains observations, mappings and recommendation discussions.
- `attempts.jsonl` records admitted model attempts. `model-io.jsonl` records requests and responses when `output.save_model_io: true`.

`completed` means crawl, comparison and review finished. `partial` means some coverage, comparison or review is incomplete. Available results are saved. For the direct Python command, both return exit code 0. Settings, key or argument errors return 2, and handled run errors return 1. `make` may return its own nonzero code.

## Data and costs

The agent requests pages from the configured sites. OpenRouter and the selected model providers receive comparison and review material derived from collected pages, including URLs and text. Costs depend on the models and usage. If any attempt has no reported cost, `usage.cost_usd` is `null`. `usage.known_cost_usd` sums known costs. With no attempts both are 0.

The example enables `output.save_model_io: true`, saving model requests and responses locally. These files and the other results may contain site data. Keep them and the key private. Set it to `false` to omit the exchange log.

## Documentation and license

- [English guide](./docs/instructions/en/guide.md) · [Russian guide](./docs/instructions/ru/guide.md)
- [Configuration example](./config.example.yaml) · [Key file example](./.env.example)
- [MIT license](../../LICENSE)
