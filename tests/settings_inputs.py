from typing import Final

PYPROJECT: Final = "pyproject.toml"


CONFIG: Final = """\
[project]
name = "demo"

[tool.ruff]
line-length = 80

[tool.importlinter]
root_package = "demo"
"""


LINTER_EDITED: Final = CONFIG.replace(
    'root_package = "demo"', 'root_package = "other"'
)
