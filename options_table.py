"""Rank rows of a project table under explicit constraints in the task container."""

import ast
import csv
import json
import math
import sys


def expression(text):
    tree = ast.parse(text, mode="eval")
    allowed = (
        ast.Expression,
        ast.Name,
        ast.Load,
        ast.Constant,
        ast.BinOp,
        ast.UnaryOp,
        ast.BoolOp,
        ast.Compare,
        ast.Add,
        ast.Sub,
        ast.Mult,
        ast.Div,
        ast.Mod,
        ast.USub,
        ast.UAdd,
        ast.Lt,
        ast.LtE,
        ast.Gt,
        ast.GtE,
        ast.Eq,
        ast.NotEq,
        ast.And,
        ast.Or,
        ast.Not,
    )
    if len(text) > 1000 or any(
        not isinstance(node, allowed) for node in ast.walk(tree)
    ):
        raise ValueError(f"unsupported expression: {text[:150]}")
    return compile(tree, "<row formula>", "eval")


def typed(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return value
    if not math.isfinite(number):
        raise ValueError(f"nonfinite input {value}")
    return number


def rank(config):
    derived = []
    for item in config.get("derived", []):
        name, _, formula = item.partition("=")
        name = name.strip()
        if not name.isidentifier():
            raise ValueError("derived fields need name=expression")
        derived.append((name, expression(formula.strip())))
    constraints = [(text, expression(text)) for text in config["constraints"]]
    objective = expression(config["objective"])
    feasible, rejected = [], []
    path = config["path"]
    with open(path, newline="", encoding="utf-8-sig") as f:
        rows = csv.DictReader(
            f, delimiter="\t" if path.lower().endswith(".tsv") else ","
        )
        if config["id_column"] not in (rows.fieldnames or []):
            raise ValueError(f"unknown ID column; available: {rows.fieldnames}")
        for index, raw in enumerate(rows, 2):
            row_id = raw[config["id_column"]]
            row = {k: typed(v) for k, v in raw.items()}

            def evaluate(code):
                return eval(code, {"__builtins__": {}}, row)

            try:
                for name, code in derived:
                    row[name] = evaluate(code)
                failures = [text for text, code in constraints if not evaluate(code)]
                if failures:
                    rejected.append({"id": row_id, "failed": failures})
                    continue
                score = evaluate(objective)
                if type(score) not in (int, float) or not math.isfinite(score):
                    raise ValueError("objective is not a finite number")
                feasible.append(
                    {
                        "id": row_id,
                        "objective": score,
                        "derived": {k: row[k] for k, _ in derived},
                    }
                )
            except (ArithmeticError, ValueError, NameError, TypeError) as exc:
                raise ValueError(f"row {index} ({row_id}): {exc}") from exc
    feasible.sort(key=lambda r: r["objective"], reverse=config.get("maximize", False))
    return {
        "feasible_count": len(feasible),
        "infeasible_count": len(rejected),
        "ranked": feasible[:40],
        "rejected": rejected[:40],
        "objective": config["objective"],
        "constraints": config["constraints"],
    }


if __name__ == "__main__":
    print(json.dumps(rank(json.loads(sys.argv[1])), allow_nan=False))
