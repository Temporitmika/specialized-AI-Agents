# Contributing

## Issues

Use GitHub Issues to report bugs. Name the agent and give its version or commit, your operating system and Python version, and the command you ran. Describe what you expected and what happened. If the problem occurred during a model call, include the model name and a short log excerpt when available. Remove credentials and private data from anything you share. Report suspected vulnerabilities privately as described in [SECURITY.md](./SECURITY.md).

Before implementing a new agent, open an issue describing the task, intended user, example input and output, required services and their costs, and how the agent differs from existing agents.

## Pull requests

Submit code and documentation changes as pull requests. When adding an agent, follow these conventions.

- Place it in a `kebab-case` directory under its specialization. Make it installable and runnable independently from a separate copy of this repository, without access to other agents or local working files.
- Provide getting-started instructions and a detailed guide in English and Russian. Add the agent to both catalogs. [English catalog](./README.md) · [Russian catalog](./README.ru.md)
- Include dependency information, required resources, and a sample configuration with placeholder values. Use fictional data in any examples or tests you contribute.

In the pull request, describe what changed, which command you ran, and what result you saw. Use the affected agent's own instructions to check the change. If you changed a file format shared by two agents, use a small fictional example to check that the receiving agent can still read it. Mention any paid service calls you did not test.

Contributions are covered by the [MIT License](./LICENSE). Follow the [Code of Conduct](./CODE_OF_CONDUCT.md) when participating. For private inquiries, contact [support@temporitmika.ru](mailto:support@temporitmika.ru).
