"""Run a small, original engineering regression in a network-isolated disposable task.
Install VoDich requirements plus PyYAML and python-dotenv. Set PYTHONPATH to the
official PLE kit and the VoDich root. Supply the model's normal runtime env vars.
"""

import argparse
import asyncio
import json
import os
import subprocess
import time
import uuid

from kit.relay import DockerExecutor, Relay
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve

from harness import solve
from taskbridge import _session

CATALOG = """unit,purchase,capacity_m3s,pressure_pa,efficiency
M1,1250,2.2,650,0.61
M2,1850,2.3,670,0.79
M3,900,2.1,595,0.86
M4,2500,2.4,680,0.83
"""
ASSIGNMENT = (
    "Select a single fan from /app/fans.csv for continuous operation at 2.0 m3/s and 580 Pa. "
    "Capacity and pressure must each exceed or equal 105% of the operating point. "
    "Assume each unit operates at the stated duty point and its listed efficiency. "
    "Use electrical power = volume flow times duty pressure divided by efficiency. "
    "Find the lowest 3-year total cost including purchase price and 2600 operating hours per year "
    "at $0.19 per kWh, without discounting. Save /app/decision.json with unit, power_kw, "
    "total_cost_usd and rejected (a list of IDs failing the margins). Round reported dollars "
    "to cents. State the governing eligibility decision."
)


def docker(*args, **options):
    return subprocess.run(["docker", *args], capture_output=True, check=True, **options)


def assess(delivered):
    # Independently derived from the supplied table. Only M3 is below 609 Pa.
    candidates = [
        (unit, price, 2.0 * 580 / (1000 * efficiency))
        for unit, price, efficiency in [
            ("M1", 1250, 0.61),
            ("M2", 1850, 0.79),
            ("M4", 2500, 0.83),
        ]
    ]
    unit, power, total = min(
        (
            (unit, power, price + power * 2600 * 3 * 0.19)
            for unit, price, power in candidates
        ),
        key=lambda row: row[2],
    )

    def close(key, target, tolerance):
        actual = delivered.get(key)
        return type(actual) in {int, float} and abs(actual - target) <= tolerance

    return {
        "unit": delivered.get("unit") == unit,
        "power": close("power_kw", power, 0.005),
        "cost": close("total_cost_usd", round(total, 2), 0.011),
        "rejected": delivered.get("rejected") == ["M3"],
    }


async def trial(seconds, image):
    name = "vodich-fan-" + uuid.uuid4().hex[:12]
    docker(
        "run",
        "--detach",
        "--rm",
        "--name",
        name,
        "--network",
        "none",
        "--read-only",
        "--tmpfs",
        "/app:mode=1777",
        "--tmpfs",
        "/tmp",
        "--workdir",
        "/app",
        "--memory",
        "512m",
        "--cpus",
        "1",
        "--pids-limit",
        "128",
        image,
        "sleep",
        "infinity",
    )
    try:
        docker(
            "exec",
            "-i",
            "-u",
            "65534",
            name,
            "sh",
            "-c",
            "cat > /app/fans.csv",
            input=CATALOG.encode(),
        )
        async with serve(
            lambda ws: _session(ws, solve),
            "127.0.0.1",
            0,
            max_size=16 << 20,
            ping_interval=None,
        ) as server:
            relay = Relay(
                DockerExecutor(name, user="65534"),
                workdir="/app",
                agent_timeout_sec=seconds,
            )
            port = server.sockets[0].getsockname()[1]
            async with connect(
                f"ws://127.0.0.1:{port}", max_size=16 << 20, ping_interval=None
            ) as ws:
                start = time.monotonic()
                outcome = await relay.run(ws, ASSIGNMENT)
                elapsed = time.monotonic() - start
        saved = subprocess.run(
            ["docker", "exec", name, "cat", "/app/decision.json"], capture_output=True
        )
        try:
            delivered = json.loads(saved.stdout)
        except (ValueError, UnicodeError):
            delivered = {}
        if not isinstance(delivered, dict):
            delivered = {}
        return {
            "model": os.environ["MODEL_NAME"],
            "review": os.getenv("VODICH_REVIEW", "adaptive"),
            "elapsed_s": round(elapsed, 1),
            "status": outcome.status,
            "usage": outcome.usage,
            "requests": outcome.requests,
            "delivered": delivered,
            "checks": assess(delivered),
        }
    finally:
        docker("rm", "-f", name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--seconds", type=int, default=450)
    parser.add_argument("--image", default="python:3.14.8-slim")
    args = parser.parse_args()
    result = asyncio.run(trial(args.seconds, args.image))
    print(json.dumps(result, indent=2))
    raise SystemExit(
        0 if result["status"] == "completed" and all(result["checks"].values()) else 1
    )
