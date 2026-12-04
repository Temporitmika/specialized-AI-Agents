# Security policy

## Report a vulnerability

Email [support@temporitmika.ru](mailto:support@temporitmika.ru) with the subject `[Security] specialized-ai-agents — <agent name>`. Keep the details in private correspondence until a fix is available.

Include the affected agent, the commit you used (or the approximate download date), what you observed, and who or what could be affected. If you can, include a small example with fictional data. Remove API keys, OAuth tokens, and client data from any excerpts. Keep your working `.env` file and full run logs private.

## What to report

- An agent writes credentials to a report or log, or the repository ships a real credential in an example.
- An agent sends private data to an external service beyond what its guide describes. Identify the data and the recipient if known.
- Instructions embedded in a page or input file cause an agent to disclose private data or take an action outside the requested task.

For an incorrect SEO recommendation, a parsing error, or another bug with no security impact, follow the [contribution guide](./CONTRIBUTING.md).

## Supported code and disclosure

Security fixes are published on `main`. Reports about older copies are welcome. The maintainer checks whether the current code is affected.

The maintainer reviews reports as availability allows, with no guaranteed response time. After a confirmed vulnerability is fixed, the maintainer publishes a notice describing its impact, the commit containing the fix, and how affected users can update.
