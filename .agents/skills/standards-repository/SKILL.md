---
name: standards-repository
description: The standards' rules for the repository's files. Use whenever you write or edit the repository's files.
---

# The repository standards

`checks skills` writes this file from the rules the project enables; change a rule, then rerun it.

## Text

- write behaviour as tests, names and types, research as a research issue, and agent skills under `.agents/skills`; keep the repository's few Markdown files within their line budgets (`markdown`)
- read and write a delimited record through a codec with a declared record type, in place of joining, splitting or trimming its text (`record-format`)

## Tests

- write tests that kill at least 80% of each file's counted mutants: assert the exact values and errors a function gives, not only that it ran (`mutation`)

## Comments

- say what code means through its names, types and structure, and keep the reasoning behind it in the design docs, so source files carry only a licence header (`comment`)

## Modules

- keep the tool configuration the standards ship exactly as shipped, and change a shipped setting in the standards (`drift`)
- make a tracked file executable exactly when it starts with `#!/`: `git update-index --chmod=+x` for a script, `--chmod=-x` for the rest (`mode`)
- place each tracked source file inside a part that `checks.toml` declares, or declare a `[[part]]` for its folder (`parts`)
- write a project's scripts in Python (`shell-script`)
- run one command a line with plain arguments in a workflow step, and move any logic into a Python script or command of the project that the step runs (`workflows`)
- write a project's configuration as TOML (`yaml-config`)
