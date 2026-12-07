"""Isolated syntax checks. Input is parsed, never imported."""

import ast
import json
import sys


def receiver(call, method):
    if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute):
        if call.func.attr == method and isinstance(call.func.value, ast.Name):
            return call.func.value.id
    return None


def sql_connection(call, verbs):
    db = receiver(call, "execute")
    if db and call.args and isinstance(call.args[0], ast.Constant):
        sql = call.args[0].value
        if isinstance(sql, str) and sql.strip() and sql.split(None, 1)[0].upper() in verbs:
            return db
    return None


def sql_checks(tree):
    # Restrict inference to direct statements and local helpers with a DB first argument.
    functions = [f for f in tree.body if isinstance(f, ast.FunctionDef)]
    readers = set()
    for f in functions:
        if f.args.args and any(
            sql_connection(c, ("SELECT",)) == f.args.args[0].arg
            for stmt in f.body
            if isinstance(stmt, (ast.Return, ast.Assign))
            for c in ast.walk(stmt)
        ):
            readers.add(f.name)
    for f in functions:
        for loop in f.body:
            if not isinstance(loop, ast.For):
                continue
            db = sql_connection(loop.iter, ("SELECT",))
            names = {n.id for n in ast.walk(loop.target) if isinstance(n, ast.Name)}
            writes = set()
            for stmt in loop.body:
                if not isinstance(stmt, (ast.Expr, ast.Assign)):
                    continue
                call = stmt.value
                writer = sql_connection(call, ("INSERT", "UPDATE", "DELETE"))
                if writer:
                    writes.add(writer)
                if receiver(call, "commit") in writes:
                    yield (
                        call.lineno,
                        "sql_commit_in_loop",
                        (
                            "После записи в каждой итерации вызывается commit(). "
                            "При сбое следующие позиции могут не сохраниться, а предыдущие уже зафиксированы."
                        ),
                    )
                if not db:
                    continue
                for c in ast.walk(stmt):
                    if not isinstance(c, ast.Call) or not isinstance(c.func, ast.Name):
                        continue
                    if (
                        c.func.id not in readers
                        or not c.args
                        or not isinstance(c.args[0], ast.Name)
                    ):
                        continue
                    if c.args[0].id == db and any(
                        isinstance(a, ast.Name) and a.id in names for a in c.args[1:]
                    ):
                        yield (
                            c.lineno,
                            "sql_select_in_loop",
                            (
                                f"Возможен N+1. Для каждой строки SELECT вызывается {c.func.id}(), "
                                "где выполняется ещё один SELECT на том же соединении."
                            ),
                        )


def check(source):
    try:
        tree = ast.parse(source)
    except SyntaxError as e:
        return [(e.lineno or 1, "syntax", e.msg)]
    issues = list(sql_checks(tree))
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
