from typing import Final
lazy from pathlib import Path


def installed(root: Path, name: str, *, top_level: str) -> Path:
    found = root / f".venv/lib/python3.15/site-packages/{name}-1.0.dist-info"
    found.mkdir(parents=True)
    _ = (found / "METADATA").write_text(f"Name: {name}\nVersion: 1.0\n")
    _ = (found / "RECORD").write_text(f"{found.name}/METADATA,,\n")
    _ = (found / "top_level.txt").write_text(top_level)
    return found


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
