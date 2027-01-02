---
name: standards-repository
description: The standards' rules for the repository's files. Use whenever you write or edit the repository's files.
---

# The repository standards

`checks skills` writes this file from the rules the project enables; change a rule, then rerun it.

## Verification

- Test changed behavior and affected callers locally. If the merge group runs `checks verify --proof reuse`, leave the full run to the merge queue. Librarian decides which results still apply.
- If the project requires local proof, use `checks verify` first when evidence may exist. Run `checks run` once for missing evidence, then confirm with `checks verify` in the same checkout.
- Join an existing run for the same inputs. After submission, start independent work in the same turn. Keep the queued revision unchanged. Defer any watch that ends the turn until all remaining work depends on the result. Never poll. Reproduce failures with focused tests before resubmitting.

## Pull requests

- Give each pull request one concern that is reviewed by itself. A change that stands alone is one pull request, and changes that do not build on each other are separate pull requests.
- When changes in one repository build on each other, open them as a stack: one branch a layer with the foundation at the bottom, each pull request based on the branch below it and the bottom one on the default branch. Link them with `gh stack submit --auto`, or with `POST /repos/{owner}/{repo}/stacks` and the pull request numbers from the bottom up.
- Plan the layers before writing. Fix a layer on its own branch, then run `gh stack rebase --upstack` and `gh stack push` so the layers above carry the fix and the stack stays linear.
- Merge from the bottom up. Queueing a layer queues every layer below it, and a layer the queue ejects takes the layers above it. A stack cannot cross repositories, so order those changes by the pin each repository takes.

## Text

- write behaviour as tests, names and types, research as a research issue, and agent skills under `.agents/skills`; keep the repository's few Markdown files within their line budgets (`markdown`)
- read and write a delimited record through a codec with a declared record type, in place of joining, splitting or trimming its text (`record-format`)

## Comments

- say what code means through its names, types and structure, and keep the reasoning behind it in the design docs, so source files carry only a licence header (`comment`)

## Modules

- keep the tool configuration the standards ship exactly as shipped, and change a shipped setting in the standards (`drift`)
- make a tracked file executable exactly when it starts with `#!/`: `git update-index --chmod=+x` for a script, `--chmod=-x` for the rest (`mode`)
- place each tracked source file inside a part that `checks.toml` declares, or declare a `[[part]]` for its folder (`parts`)
- write a project's scripts in Python (`shell-script`)
- run one command a line with plain arguments in a workflow step, and move any logic into a Python script or command of the project that the step runs (`workflows`)
- write a project's configuration as TOML (`yaml-config`)
