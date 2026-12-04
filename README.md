# Specialized AI Agents

English · [Русский](./README.ru.md)

A collection of specialized, open-source AI agents. Each agent is a standalone program that uses an AI model for specific steps in a task.

For example, SEO Analyst checks whether pages are reachable and flags HTTP errors in code. The model evaluates whether each page title matches its content. The agent combines both sets of findings in one report.

## Why Specialized AI Agents?

- **Check the evidence behind a finding.** Agents save the data behind their results. Depending on the task, that can include measurements, source links, or excerpts from the original material.
- **See what passed review.** Each agent includes a review step. The report or run log shows whether the review finished and whether any issues remain open.
- **Reuse results in the next task.** Agents save their results to files. When another agent accepts the same format, you can pass the file directly to it and continue without collecting the data again.
- **Configure an agent for your project.** Each agent comes with a sample configuration file. You can keep separate settings for each project and choose the file at launch without changing the code.

## Quick start

1. Choose a task in the [agent catalog](#agent-catalog) and open the guide linked in that row. Check which tools and service credentials you need.
2. Clone the repository or download and extract the ZIP archive. Open a terminal at the repository root, in the folder containing this README.
3. Follow the agent’s guide to install its dependencies, configure it, and run it. The guide also tells you where to find the output.

Use the agent's `--help` option to see its command-line options.

**For the current series**, you need Python and an OpenRouter API key. Tasks involving Wordstat, search results, or Webmaster also require access to the corresponding Yandex service. External services may charge for usage.

## Agent catalog

There are currently 7 agents in 2 series.

All 7 have getting-started instructions and detailed guides in English and Russian. Six let you choose the report language. Competitor Finder produces reports in Russian only.

- **[SEO](#seo)** — run a technical site audit, build or update a keyword list, and explore Yandex Webmaster data.
- **[Competitor analysis](#competitor-analysis)** — find competitors in a region, compare pages in Yandex search results, or examine differences between site sections.

### SEO

| Task | What you get | Agent and instructions |
| --- | --- | --- |
| Run a technical SEO audit after a site update | A report covering 32 automated and 7 semantic checks, with a severity level and examples of affected URLs for each finding | [SEO Analyst](./SEO/seo-analyst/README.md) |
| Build the first keyword list for a corporate site | Queries grouped by target page, with regional demand from Yandex Wordstat and evidence from the site | [SEO Core Keywords](./SEO/seo-core-keywords/README.md) |
| Update an existing keyword list | New demand measurements, a report on proposed changes, and a log entry recording whether the changes were applied | [SEO Keyword Manager](./SEO/seo-keyword-manager/README.md) |
| Check indexing of a verified site in Yandex | A Yandex Webmaster data export and a report on changes, search queries, and site diagnostics | [SEO Webmaster](./SEO/seo-webmaster/README.md) |

### Competitor analysis

| Task | What you get | Agent and instructions |
| --- | --- | --- |
| Find competitors in one Yandex region | An editable list of up to 20 domains and a report explaining the selection based on candidate pages | [Competitor Finder](./COMPETITION/competitor-finder/README.md) |
| Compare pages in Yandex search results | Rankings for the highest-volume query in each selected cluster, differences between pages, and evidence-based suggestions for changes | [SERP Matchup](./COMPETITION/serp-matchup/README.md) |
| Compare a site's structure with those of selected competitors | Site trees, differences between sections, and evidence supporting the recommendations | [Web Structure Mapper](./COMPETITION/web-structure-mapper/README.md) |

**SERP Matchup example.** A coffee machine repair service promotes its `/remont` service page. If Yandex ranks an article from the same site higher for the query “ремонт кофемашин” (coffee machine repair), the agent compares that article with a competitor's page and separately reports the service page's ranking. [View sample input](./COMPETITION/serp-matchup/examples/core.example.json)

## Community

| Document | Purpose |
| --- | --- |
| [CONTRIBUTING.md](./CONTRIBUTING.md) | How to propose a new agent, report a bug, or contribute code or documentation |
| [CODE_OF_CONDUCT.md](./CODE_OF_CONDUCT.md) | Community standards and how to report a concern privately |
| [SECURITY.md](./SECURITY.md) | How to report a vulnerability privately and what details to include |

## License

The code is distributed under the [MIT License](./LICENSE).
