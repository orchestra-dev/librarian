import ast


def renamed(node: ast.alias) -> str | None:
    return node.asname
