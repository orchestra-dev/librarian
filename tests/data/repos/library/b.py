import ast


def taken(node: ast.arguments) -> list[ast.arg]:
    return node.args
