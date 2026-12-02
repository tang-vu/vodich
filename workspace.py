"""Tools that operate on the evaluator's task session."""

import ast
import asyncio
import base64
import io
import json
import math
import os
import re
import shlex
import sys
import tempfile
from contextlib import closing
from pathlib import Path

import pypdfium2 as pdfium
from PIL import Image, ImageOps

from sources import extract
from taskbridge import MCPClient, MCPError, TaskError


def function(name, description, fields, required):
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": fields,
                "required": required,
            },
        },
    }


def field(kind, description):
    return {"type": kind, "description": description}


STR = {"type": "string"}
PATHS = {"type": "array", "items": STR}
BASE = [
    function(
        "shell",
        "Execute bash in the task workdir. Each call starts a fresh shell.",
        {"command": STR, "seconds": {"type": "integer"}},
        ["command"],
    ),
    function(
        "write_text",
        "Write UTF-8 text, including a script to execute in the task container.",
        {"path": STR, "text": STR, "append": {"type": "boolean"}},
        ["path", "text"],
    ),
    function(
        "view",
        "See a PDF drawing page or a raster image. For small lettering crop to a region. "
        "Crop coordinates are fractions of the page from the top left.",
        {
            "path": STR,
            "page": field("integer", "1-based PDF page, default 1"),
            "crop": {
                "type": "array",
                "items": {"type": "number"},
                "description": "[left,top,right,bottom]",
            },
        },
        ["path"],
    ),
    function(
        "checkpoint",
        "Save working memory for context rollover and a truthful summary for a timeout.",
        {
            "evidence": field(
                "string",
                "Source locations, constraints, assumptions and outstanding work.",
            ),
            "delivered": field(
                "string",
                "Only outputs and results already produced, including exact paths.",
            ),
        },
        ["evidence", "delivered"],
    ),
    function(
        "deliver",
        "Declare completed work for structural checks and possible engineering review.",
        {
            "paths": {
                **PATHS,
                "description": "All required local output files/directories. Use [] for app-only or text tasks.",
            },
            "computed": field(
                "boolean",
                "True when a deliverable relies on calculated values or design optimization.",
            ),
            "summary": field(
                "string",
                "Exact deliverables and key numbers, completed app actions and unresolved items.",
            ),
        },
        ["paths", "summary"],
    ),
    function(
        "calculate",
        "Execute a Python 3 calculation in the task workdir. Read the project inputs, "
        "print intermediate quantities in explicit units and compare candidate constraints/costs. "
        "The result is stdout. Use this to check a numerical claim independently.",
        {"code": STR},
        ["code"],
    ),
    function(
        "rank_options",
        "Compare EVERY row of a CSV/TSV design catalog. Use this for lowest-cost or "
        "best feasible equipment/material selection. Columns must be identifiers. Each constraint "
        "is a Python comparison; objective is minimized by default. Returns the winner, derived values, "
        "and failed conditions by ID. Use calculate for more complex solvers.",
        {
            "path": STR,
            "id_column": STR,
            "constraints": {"type": "array", "items": STR},
            "objective": STR,
            "maximize": {"type": "boolean"},
            "derived": {
                "type": "array",
                "items": STR,
                "description": "Optional ordered equations, name=expression.",
            },
        },
        ["path", "id_column", "constraints", "objective"],
    ),
]
INSPECT = function(
    "inspect",
    "Read PDF, XLSX, DOCX, CSV or text with source locations. XLSX without a sheet lists sheets. "
    "IFC lists products. Filter by type, name, tag, GUID or #STEP ID. Use next_start to page.",
    {
        "path": STR,
        "query": field("string", "Optional literal search text"),
        "start": field("integer", "First PDF page, row, paragraph, line or matching IFC product (1-based)"),
        "bounds": field("boolean", "IFC only. Measure XYZ bounds in metres for up to eight matched products."),
        "sheet": STR,
        "cells": field("string", "Optional workbook range, e.g. B2:F30"),
    },
    ["path"],
)
APP_TOOLS = [
    function(
        "find_app_tools",
        "Search the task's declared app tools by name or description and see matching argument schemas.",
        {"query": STR},
        ["query"],
    ),
    function(
        "call_app",
        "Call a task app tool by its listed name. Supply its inputs as a JSON-encoded "
        "object in arguments_json. Omit arguments_json for a tool with no inputs.",
        {"tool": STR, "arguments_json": STR},
        ["tool"],
    ),
]


def clip(text, size=17500):
    if len(text) <= size:
        return text
    return (
        text[: size * 2 // 3]
        + "\n[… middle omitted; select a narrower range …]\n"
        + text[-size // 3 :]
    )


async def inspect_ifc(data, args):
    # A native geometry failure must leave the evaluator session available for other tools.
    with tempfile.TemporaryDirectory() as directory:
        source = Path(directory, "model.ifc")
        await asyncio.to_thread(source.write_bytes, data)
        proc = await asyncio.create_subprocess_exec(
            sys.executable, str(Path(__file__).with_name("ifc_source.py")), str(source),
            args.get("query", ""), str(max(1, int(args.get("start", 1)))),
            "1" if args.get("bounds") else "0",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            env={**os.environ, "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1"},
        )
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=90)
        except TimeoutError:
            raise ValueError(
                "IFC inspection timed out. Select one product or inspect the file in the task container."
            ) from None
        finally:
            if proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                await proc.communicate()
        if proc.returncode:
            detail = stderr.decode(errors="replace").strip()[-500:]
            raise ValueError(f"IFC inspection failed (exit {proc.returncode}). {detail}")
        return stdout.decode().strip()


def calculation_command(code):
    """Display a trailing Python expression, as a notebook cell would."""
    tree = ast.parse(code)
    if tree.body and isinstance(tree.body[-1], ast.Expr):
        value = tree.body[-1].value
        if (
            not isinstance(value, ast.Call)
            or not isinstance(value.func, ast.Name)
            or value.func.id != "print"
        ):
            tree.body[-1:] = ast.parse(
                "_vodich_value = "
                + ast.unparse(value)
                + "\nif _vodich_value is not None: print(_vodich_value)"
            ).body
            code = ast.unparse(tree)
    return shlex.join(["python3", "-c", code])


def preview(data, page, crop):
    if not isinstance(page, int) or page < 1:
        raise ValueError("page starts at 1")
    if len(crop) != 4 or not all(
        isinstance(n, (float, int)) and math.isfinite(n) for n in crop
    ):
        raise ValueError("crop needs four finite numbers")
    left, top, right, bottom = crop
    if not (0 <= left < right <= 1 and 0 <= top < bottom <= 1):
        raise ValueError("crop coordinates must be ordered fractions in [0,1]")
    if b"%PDF-" in data[:1024]:
        with closing(pdfium.PdfDocument(data)) as document:
            if page > len(document):
                raise ValueError(f"only {len(document)} pages")
            sheet = document[page - 1]
            w, h = sheet.get_size()
            if min(w, h) <= 0:
                raise ValueError("invalid page dimensions")
            scale = min(5, 1900 / max(w * (right - left), h * (bottom - top)))
            bitmap = sheet.render(
                scale=scale, crop=(w * left, h * (1 - bottom), w * (1 - right), h * top)
            )
            image = bitmap.to_pil().convert("RGB")
            bitmap.close()
            sheet.close()
    else:
        with Image.open(io.BytesIO(data)) as source:
            if source.width * source.height > 32_000_000:
                raise ValueError("resize the source in the task container first")
            source = ImageOps.exif_transpose(source)
            w, h = source.size
            image = source.crop(
                (
                    int(w * left),
                    int(h * top),
                    math.ceil(w * right),
                    math.ceil(h * bottom),
                )
            ).convert("RGB")
    image.thumbnail((1900, 1900))
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=89)
    return {
        "type": "image_url",
        "image_url": {
            "url": "data:image/jpeg;base64,"
            + base64.b64encode(buffer.getvalue()).decode("ascii")
        },
    }


class Workspace:
    def __init__(self, session):
        self.session = session
        self.catalog = {}
        self.connected = set()
        self.direct = {}
        self.checkpoint = ""
        self.observations = 0
        self.calculations = 0
        self.samples = {}
        self.calls = 0

    @property
    def tools(self):
        return (
            BASE
            + [INSPECT]
            + (APP_TOOLS if self.session.mcp_servers else [])
            + [item for _, item in self.direct.values()]
        )

    def expose(self, labels):
        reserved = {t["function"]["name"] for t in [*BASE, INSPECT, *APP_TOOLS]} | {
            "review_result"
        }
        self.direct.clear()
        for label in labels:
            spec = self.catalog[label][1]
            name = re.sub(r"[^A-Za-z0-9_-]", "_", spec["name"])[:60]
            if name in reserved or name in self.direct or not name:
                continue
            schema = spec["inputSchema"]
            # Complex application schemas stay available through call_app without being
            # sent as provider tool schemas. Some gateways reject JSON Schema references.
            encoded = json.dumps(schema)
            if (
                schema.get("type") != "object"
                or len(encoded) > 1600
                or any(
                    marker in encoded
                    for marker in (
                        '"$',
                        '"anyOf"',
                        '"oneOf"',
                        '"allOf"',
                        '"additionalProperties"',
                    )
                )
            ):
                continue
            self.direct[name] = (
                label,
                {
                    "type": "function",
                    "function": {
                        "name": name,
                        "description": spec["description"][:600] or name,
                        "parameters": schema,
                    },
                },
            )

    async def connect(self):
        for spec in self.session.mcp_servers:
            key = spec.get("url")
            if not key or key in self.connected:
                continue
            client = MCPClient(self.session, key, client="VoDich", timeout_sec=45)
            try:
                await client.initialize()
                entries = await client.list_tools()
            except (MCPError, TaskError):
                continue
            for item in entries:
                label = f"{spec.get('name', 'app')}/{item['name']}"
                self.catalog[label] = (client, item)
            self.connected.add(key)
        if len(self.catalog) <= 10:
            self.expose(self.catalog)

    async def app(self, name, args):
        if len(self.connected) < len(self.session.mcp_servers):
            await self.connect()
        if name == "find_app_tools":
            query = args["query"].lower()
            words = re.findall(r"[a-z0-9]+", query)

            def relevance(label):
                doc = self.catalog[label][1]["description"].lower()
                return int(query == label.lower()) * 50 + sum(
                    5 * (word in label.lower()) + (word in doc) for word in words
                )

            ranked = sorted(self.catalog, key=relevance, reverse=True)
            self.expose(ranked[:4])
            result = [
                {
                    "tool": label,
                    "description": self.catalog[label][1]["description"][:700],
                    "parameters": self.catalog[label][1]["inputSchema"],
                }
                for label in ranked[:7]
            ]
            return clip(
                json.dumps(result, ensure_ascii=False)
            ) if result else "No tools found. Discovery can be retried.", []
        selected = args["tool"]
        if selected not in self.catalog:
            matches = [
                key
                for key, (_, spec) in self.catalog.items()
                if spec["name"] == selected
            ]
            if len(matches) != 1:
                raise ValueError(
                    "unknown or ambiguous tool; use the exact server/tool from find_app_tools"
                )
            selected = matches[0]
        client, spec = self.catalog[selected]
        params = args.get("arguments_json", {})
        if isinstance(params, str):
            params = json.loads(params)
        if not isinstance(params, dict):
            raise ValueError("arguments_json must encode an object")
        result = await client.call_tool(spec["name"], params)
        content = []
        images = []
        for item in result.get("content", []):
            if item.get("type") == "image":
                if len(images) < 3 and len(item.get("data", "")) < 12_000_000:
                    images.append(
                        await asyncio.to_thread(
                            preview, base64.b64decode(item["data"]), 1, [0, 0, 1, 1]
                        )
                    )
            elif item.get("type") == "text":
                content.append(item["text"])
        if "structuredContent" in result:
            content.append(json.dumps(result["structuredContent"], ensure_ascii=False))
        prefix = "App reported an error. " if result.get("isError") else ""
        if not prefix:
            self.observations += 1
        return clip(prefix + "\n".join(content)) or "Application responded.", images

    async def act(self, name, args):
        self.calls += 1
        if name == "inspect":
            data = await self.session.read_file(args["path"])
            if Path(args["path"]).suffix.lower() == ".ifc":
                text = await inspect_ifc(data, args)
            else:
                text = await asyncio.to_thread(extract, data, args["path"], args)
            self.observations += 1
            return clip(text), []
        if name in {"shell", "calculate", "rank_options"}:
            if name == "calculate":
                command = calculation_command(args["code"])
            elif name == "rank_options":
                script = (
                    Path(__file__)
                    .with_name("options_table.py")
                    .read_text(encoding="utf-8")
                )
                command = shlex.join(["python3", "-c", script, json.dumps(args)])
            else:
                command = args["command"]
            result = await self.session.exec(command, args.get("seconds", 120))
            self.observations += int(result.get("exit_code") == 0)
            self.calculations += int(
                name in {"calculate", "rank_options"}
                and result.get("exit_code") == 0
                and bool(result.get("output", "").strip())
            )
            body = result.get("output", "")
            if "ModuleNotFoundError" in body:
                body += "\nThis container is offline. Use installed tools and the Python standard library (csv, json, math, itertools)."
            return clip(
                f"exit {result.get('exit_code')}, timed_out={result.get('timed_out', False)}\n"
                + body
            ), []
        if name == "write_text":
            size = await self.session.write_file(
                args["path"], args["text"], args.get("append", False)
            )
            return f"{size} bytes at {args['path']}", []
        if name == "view":
            data = await self.session.read_file(args["path"])
            image = await asyncio.to_thread(
                preview, data, args.get("page", 1), args.get("crop", [0, 0, 1, 1])
            )
            self.observations += 1
            return "Image follows this tool batch.", [image]
        if name == "checkpoint":
            self.checkpoint = clip(args["evidence"], 7500)
            if args["delivered"].strip():
                self.session.final_message = clip(args["delivered"], 4500)
            return "Checkpoint recorded.", []
        if name in {"find_app_tools", "call_app"}:
            return await self.app(name, args)
        if name in self.direct:
            return await self.app(
                "call_app", {"tool": self.direct[name][0], "arguments_json": args}
            )
        raise ValueError("unknown tool")

    async def validate(self, paths):
        self.samples = {}
        if not isinstance(paths, list) or not all(
            isinstance(p, str) and p.strip() for p in paths
        ):
            raise ValueError("paths must be a list of nonempty strings")
        if not paths:
            return []
        script = (
            Path(__file__).with_name("inspect_outputs.py").read_text(encoding="utf-8")
        )
        command = shlex.join(["python3", "-c", script, *dict.fromkeys(paths)])
        result = await self.session.exec(command, 90)
        if result.get("exit_code") or result.get("truncated"):
            return [
                "Structural inspection did not finish. Check these paths with shell and explain any limitation: "
                + clip(result.get("output", ""), 800)
            ]
        rows = json.loads(result["output"])
        self.samples = {r["path"]: r["preview"] for r in rows if r.get("preview")}
        return [f"{item['path']}: {item['issue']}" for item in rows if item["issue"]]
