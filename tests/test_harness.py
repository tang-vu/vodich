import asyncio
import base64
import io
import json
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from openpyxl import Workbook
from PIL import Image
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve

import harness
from inspect_outputs import check
from model import Model
from options_table import rank
from sources import extract
from taskbridge import MCPClient, Session, TaskError, _session
from workspace import Workspace, calculation_command, preview


def action(name, **args):
    return (
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "type": "function",
                    "id": "unique",
                    "function": {"name": name, "arguments": json.dumps(args)},
                    "extra_content": {
                        "google": {"thought_signature": "test-signature"}
                    },
                }
            ],
        },
        "tool_calls",
        120,
    )


class HarnessChecks(unittest.IsolatedAsyncioTestCase):
    async def test_ifc_reads_project_units_nested_placement_and_missing_geometry(self):
        fixture = Path(__file__).with_name("placed-wall.ifc")
        session = AsyncMock()
        session.read_file.return_value = fixture.read_bytes()
        workspace = Workspace(session)
        report, _ = await workspace.act("inspect", {"path": "wall.IFC", "bounds": True})
        model = json.loads(report)
        self.assertEqual(model["product_counts"], {"IfcWall": 2})
        wall, proposed = model["products"]
        self.assertEqual(wall["tag"], "W01")
        for actual, expected in zip(wall["min_m"] + wall["max_m"], [9.4, 21, 0, 9.6, 23, 3], strict=True):
            self.assertAlmostEqual(actual, expected)
        self.assertIn("geometry_issue", proposed)
        report, _ = await workspace.act("inspect", {"path": "wall.IFC", "query": "#20"})
        self.assertEqual([p["tag"] for p in json.loads(report)["products"]], ["W02"])
        self.assertIsNone(check([str(fixture)])[0]["issue"])
        with tempfile.TemporaryDirectory() as tmp:
            partial = Path(tmp, "truncated.ifc")
            partial.write_bytes(fixture.read_bytes().split(b"END-ISO")[0])
            self.assertIn("terminator", check([str(partial)])[0]["issue"])

    async def test_multipart_source_keeps_bytes_and_cleans_interrupted_read(self):
        session = Session(None, {"instruction": "Inspect the source."})
        original = b"0123456789abcdef"
        staged = []
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "drawing 'rev 2'.pdf")
            path.write_bytes(original)
            path.chmod(0o400)

            async def command(script):
                proc = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
                if proc.stdout:
                    staged.append(Path(proc.stdout.strip()))
                return {"exit_code": proc.returncode, "output": proc.stdout + proc.stderr}

            async def read(name):
                raw = Path(name).read_bytes()
                return {"ok": True, "size": len(raw), "truncated": len(raw) > 7,
                        "content_b64": base64.b64encode(raw[:7]).decode()}

            with patch.object(session, "exec", side_effect=command), patch("taskbridge.SOURCE_PART", 7):
                with patch.object(session, "read_result", side_effect=read):
                    self.assertEqual(await session.read_file(str(path)), original)

                async def fault(name):
                    if name.endswith("/1"):
                        return {"ok": False}
                    return await read(name)

                with patch.object(session, "read_result", side_effect=fault), self.assertRaises(TaskError):
                    await session.read_file(str(path))

            self.assertEqual(len(staged), 2)
            self.assertTrue(all(not directory.exists() for directory in staged))
            self.assertEqual(path.read_bytes(), original)

    async def test_protocol_rejects_missing_output_and_reopens_after_repair(self):
        replies = [
            action("deliver", paths=["sizing.json"], summary="Design summary"),
            action("write_text", path="sizing.json", text='{"capacity": 16}'),
            action(
                "deliver",
                paths=["sizing.json"],
                summary="Stored the checked capacity of 16 in sizing.json.",
            ),
        ]
        model = AsyncMock()
        model.turn.side_effect = replies
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("harness.Model", return_value=model),
        ):
            async with serve(
                lambda ws: _session(ws, harness.solve), "127.0.0.1", 0
            ) as server:
                port = server.sockets[0].getsockname()[1]
                async with connect(f"ws://127.0.0.1:{port}") as ws:
                    await ws.send(
                        json.dumps(
                            {
                                "type": "task",
                                "instruction": "Save the calculated capacity in sizing.json.",
                                "workdir": "/app",
                                "limits": {"agent_timeout_sec": 30},
                            }
                        )
                    )
                    frames = []
                    while True:
                        msg = json.loads(await asyncio.wait_for(ws.recv(), 3))
                        frames.append(msg["type"])
                        if msg["type"] == "done":
                            self.assertIn("16", msg["final_message"])
                            break
                        if msg["type"] == "exec":
                            self.assertIn("inspect_file", msg["command"])
                            results = check([str(Path(tmp, "sizing.json"))])
                            payload = {"exit_code": 0, "output": json.dumps(results)}
                        elif msg["type"] == "write_file":
                            contents = base64.b64decode(msg["content_b64"])
                            Path(tmp, msg["path"]).write_bytes(contents)
                            payload = {"ok": True, "size": len(contents)}
                        else:
                            self.fail(msg["type"])
                        await ws.send(
                            json.dumps({"type": "result", "id": msg["id"], **payload})
                        )
                    self.assertEqual(frames, ["exec", "write_file", "exec", "done"])

    async def test_cancel_interrupts_an_inflight_model(self):
        started, stopped = asyncio.Event(), asyncio.Event()

        async def blocking(*args):
            started.set()
            try:
                await asyncio.Future()
            finally:
                stopped.set()

        model = AsyncMock()
        model.turn.side_effect = blocking
        with patch("harness.Model", return_value=model):
            async with serve(
                lambda ws: _session(ws, harness.solve), "127.0.0.1", 0
            ) as server:
                async with connect(
                    f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}"
                ) as ws:
                    await ws.send(
                        json.dumps({"type": "task", "instruction": "Check the model."})
                    )
                    await asyncio.wait_for(started.wait(), 2)
                    await ws.send(json.dumps({"type": "cancel", "reason": "timeout"}))
                    self.assertEqual(
                        json.loads(await asyncio.wait_for(ws.recv(), 2))["type"], "done"
                    )
                    self.assertTrue(stopped.is_set())

    async def test_fresh_review_can_reject_and_require_repair(self):
        s = AsyncMock()
        s.instruction = "Inspect the instrument register."
        s.workdir, s.mcp_servers, s.final_message = "/app", [], ""
        s.time_left = lambda: 120
        s.exec.return_value = {"exit_code": 0, "output": "14.2"}
        model = AsyncMock()
        model.turn.side_effect = [
            action("deliver", paths=[], summary="Reported 142."),
            action("shell", command="cat measurement"),
            action(
                "review_result",
                approved=False,
                findings="Instrument records 14.2, check the decimal.",
            ),
            action("deliver", paths=[], summary="Corrected to 14.2."),
            action("shell", command="cat measurement"),
            action(
                "review_result", approved=True, findings="14.2 matches the instrument."
            ),
        ]
        with (
            patch("harness.Model", return_value=model),
            patch.dict("os.environ", VODICH_REVIEW="always"),
        ):
            self.assertEqual(await harness.solve(s), "Corrected to 14.2.")
        self.assertEqual(s.exec.await_count, 2)
        self.assertIsNot(
            model.turn.await_args_list[0].args[0], model.turn.await_args_list[1].args[0]
        )

    async def test_model_transient_retry_usage_and_signed_message(self):
        responses = [429, 200]

        def respond(req):
            self.assertEqual(json.loads(req.content)["model"], "gemini-4-neon")
            status = responses.pop(0)
            msg, reason, _ = action("shell", command="pwd")
            return httpx.Response(
                status,
                headers={"Retry-After": "0"},
                json={
                    "choices": [{"message": msg, "finish_reason": reason}],
                    "usage": {
                        "prompt_tokens": 410,
                        "completion_tokens": 19,
                        "prompt_tokens_details": {"cached_tokens": 210},
                    },
                },
            )

        s = AsyncMock()
        with patch.dict(
            "os.environ",
            MODEL_NAME="gemini-4-neon",
            MODEL_BASE_URL="http://mock/v1",
            MODEL_API_KEY="fixture",
        ):
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(respond)
            ) as client:
                msg, _, _ = await Model(s, client).turn(
                    [], [], time.monotonic() + 2, "high"
                )
        self.assertIn("google", msg["tool_calls"][0]["extra_content"])
        s.usage.assert_awaited_once_with("gemini-4-neon", 410, 19, 210)

    async def test_mcp_large_paged_catalog_and_sse(self):
        s = AsyncMock()
        s.mcp_servers = [{"name": "records", "url": "http://app/mcp"}]

        async def http(url, method, headers, body, **kw):
            req = json.loads(body)
            if req["method"] == "initialize":
                result = {"protocolVersion": MCPClient.VERSION}
            elif req["method"] == "notifications/initialized":
                return {"headers": {}, "status": 202, "body": b""}
            elif req["method"] == "tools/list":
                self.assertEqual(headers.get("Mcp-Session-Id"), "test")
                if req["params"].get("cursor"):
                    result = {
                        "tools": [
                            {"name": "read_register", "inputSchema": {"type": "object"}}
                        ]
                    }
                else:
                    result = {
                        "nextCursor": "more",
                        "tools": [{"name": f"other_{i}"} for i in range(250)],
                    }
            else:
                self.assertEqual(req["params"]["name"], "read_register")
                result = {"content": [{"type": "text", "text": "stored measurement"}]}
            line = json.dumps({"id": req["id"], "jsonrpc": "2.0", "result": result})
            return {
                "headers": {"Mcp-Session-Id": "test"},
                "status": 200,
                "body": ("data: " + line + "\n\n").encode(),
            }

        s.http.side_effect = http
        tools = Workspace(s)
        result, _ = await tools.act("find_app_tools", {"query": "read_register"})
        self.assertEqual(json.loads(result)[0]["tool"], "records/read_register")
        body, _ = await tools.act(
            "call_app", {"tool": "records/read_register", "arguments_json": "{}"}
        )
        self.assertIn("stored measurement", body)
        body, _ = await tools.act("call_app", {"tool": "read_register"})
        self.assertEqual(body, "stored measurement")

    async def test_repeated_observation_changes_available_tools(self):
        s = AsyncMock()
        s.workdir, s.mcp_servers, s.final_message = "/app", [], ""
        s.instruction = "Report length."
        s.read_file.return_value = b"length,unit\n25,m\n"
        ws = Workspace(s)
        model = AsyncMock()
        model.turn.side_effect = [
            action("inspect", path="values.csv", query="absent") for _ in range(3)
        ] + [action("deliver", paths=[], summary="25 m")]
        candidate = await harness.phase(
            model,
            ws,
            [
                {"role": "system", "content": "work"},
                {"role": "user", "content": "Report length."},
            ],
            time.monotonic() + 3,
        )
        names = [x["function"]["name"] for x in model.turn.await_args_list[-1].args[1]]
        self.assertNotIn("inspect", names)
        self.assertEqual(candidate.summary, "25 m")
        self.assertIn(
            "25", extract(s.read_file.return_value, "values.csv", {"query": "absent"})
        )

    def test_pdf_crop_quadrant_and_office_format(self):
        with tempfile.TemporaryDirectory() as tmp:
            sheet = Image.new("RGB", (500, 500), "white")
            sheet.paste((0, 64, 200), (250, 0, 500, 250))
            pdf = io.BytesIO()
            sheet.save(pdf, format="PDF")
            result = preview(pdf.getvalue(), 1, [0.5, 0, 1, 0.5])
            jpeg = base64.b64decode(result["image_url"]["url"].split(",", 1)[1])
            with Image.open(io.BytesIO(jpeg)) as crop:
                r, g, b = crop.getpixel((crop.width // 2, crop.height // 2))
                self.assertGreater(b - r, 100)
            path = Path(tmp, "design.xlsx")
            path.write_bytes(b"quantity,capacity")
            self.assertTrue(check([str(path)])[0]["issue"])

    def test_workbook_search_keeps_formula_and_address(self):
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "Register"
        sheet.append(["Circuit", "Length", "Both ways"])
        sheet.append(["A4", 37, "=2*B2"])
        data = io.BytesIO()
        workbook.save(data)
        index = extract(data.getvalue(), "register.xlsx", {})
        self.assertIn("Register", index)
        line = extract(
            data.getvalue(),
            "register.xlsx",
            {"sheet": "Register", "cells": "A1:C2", "query": "A4"},
        )
        self.assertIn("C2==2*B2", line)

    def test_table_ranking_gates_before_cost_and_calculator_prints_expression(self):
        with tempfile.TemporaryDirectory() as tmp:
            table = Path(tmp, "materials.csv")
            table.write_text(
                "piece,capacity,price,length\nA,8,7,3\nB,10,16,4\nC,11,14,7\n"
            )
            result = rank(
                {
                    "path": str(table),
                    "id_column": "piece",
                    "derived": ["rate=price/length"],
                    "constraints": ["capacity>=10"],
                    "objective": "rate",
                }
            )
            self.assertEqual([r["id"] for r in result["ranked"]], ["C", "B"])
            self.assertEqual(result["rejected"][0]["id"], "A")
        cmd = calculation_command("loss = 4.0 / 10\nloss * 3")
        value = subprocess.check_output(["bash", "-c", cmd], text=True)
        self.assertAlmostEqual(float(value), 1.2)


if __name__ == "__main__":
    unittest.main()
