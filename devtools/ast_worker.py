"""Isolated syntax checks. Input is parsed, never imported."""

import ast
import json
import sys


def check(source):
    try:
        tree = ast.parse(source)
    except SyntaxError as e:
        return [(e.lineno or 1, "syntax", e.msg)]
    issues = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler) and node.type is None:
            issues.append(
                (node.lineno, "bare_except", "Bare except catches control-flow exceptions")
            )
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for arg in node.args.defaults + node.args.kw_defaults:
                if isinstance(arg, (ast.List, ast.Dict, ast.Set)):
                    issues.append(
                        (arg.lineno, "mutable_default", "Mutable default shared across calls")
                    )
    return issues


if __name__ == "__main__":
    print(json.dumps(check(sys.stdin.buffer.read().decode())))
