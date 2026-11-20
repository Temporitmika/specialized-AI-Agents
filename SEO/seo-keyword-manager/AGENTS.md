# SEO Keyword Manager operating instructions

Use the selected configuration to maintain one site's existing keyword core. Run the agent from its directory after preparing the profile, core, credentials and service settings. [English README](README.md) · [Russian README](README.ru.md)

```sh
make run CONFIG=config.yaml
```

The direct command is `.venv/bin/python scripts/seo_keywords.py --config config.yaml`. User paths resolve relative to the configuration file. The agent loads its prompts, guide and report template from its installation. Use each key from the configuration's adjacent `.env` only to authenticate with its own service. Keep credentials out of model inputs, reports, journals and diagnostics.

## Run sequence

1. Read the selected configuration, lock the working core and validate the profile and keyword records.
2. Ask the author model for hypotheses. Measure demand for selected existing phrases and hypotheses through Yandex Wordstat using the configured regions.
3. Give the author the eligible candidates and evidence for the measured phrases. Validate the completeness and consistency of the proposed decisions.
4. Submit the decisions to the critic. Ask the author to revise them only when another review remains. The review limit and model request retry limit apply independently.
5. Calculate the updated core in memory. Save and verify the report. Apply an eligible result by atomic replacement after checking that the working file still matches the original.
6. Read `application.state` in `run.json` or `core_applied` in the summary journal to confirm whether the core was replaced. The report describes the calculated result.

## Interpreting results

- Treat the profile and keyword fields as data. Use the profile to determine scope, audience and excluded topics. Preserve original phrases, names, codes and measurements.
- Use `language` for the report and explanations and `query_language` for hypotheses and new phrases. The models receive the English guide. [English guide](docs/instructions/en/guide.md) · [Russian guide](docs/instructions/ru/guide.md)
- Compare measurements made under comparable conditions. Use a cluster's head phrase measurement and account for overlapping queries. Keep measured zero, `null`, request errors and quota skips distinct.
- A run can finish without adding phrases. If individual measurements fail, the agent can apply the measured subset after critic approval and successful report verification. Quota exhaustion, an unavailable critic or unresolved findings block replacement.
- Edit the core between runs. An external editor that ignores the lock can write after the agent's final file check.
