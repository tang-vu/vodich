"""Task-local evidence, structural checks, and an independent engineering review."""

import asyncio
import hashlib
import json
import os
import re
import time
from collections import deque
from dataclasses import dataclass
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

import httpx

from model import ContextFull, Model, ModelError
from policy_text import ENGINEER, REVIEW
from taskbridge import MCPError, TaskError
from workspace import STR, Workspace, clip, function

VERDICT = function(
    "review_result",
    "Finish the inspection with specific evidence and actionable defects.",
    {"approved": {"type": "boolean"}, "findings": STR},
    ["approved", "findings"],
)


@dataclass
class Candidate:
    paths: list[str]
    summary: str
    issues: list[str]
    computed: bool


def roll_context(messages, workspace, keep=4):
    """Remove whole exchanges so a retained tool result always has its signed call."""
    turns = [i for i, m in enumerate(messages[2:], 2) if m["role"] == "assistant"]
    if not turns:
        return False
    split = turns[-keep] if len(turns) > keep else len(messages)
    memory = (
        "Continue the original assignment. Working record:\n"
        + workspace.checkpoint
        + "\nReported outputs so far:\n"
        + workspace.session.final_message
    )
    messages[2:] = [{"role": "user", "content": memory}, *messages[split:]]
    return True


def conversation(role, session, extra=""):
    instruction = (
        f"Task workdir: {session.workdir}\nDeclared app servers: "
        + ", ".join(x.get("name", "app") for x in session.mcp_servers)
        + "\n\nAssignment:\n"
        + session.instruction
    )
    return [
        {"role": "system", "content": role},
        {"role": "user", "content": instruction + extra},
    ]


def parse_call(call):
    fn = call["function"]
    try:
        args = json.loads(fn.get("arguments") or "{}")
        if not isinstance(args, dict):
            raise ValueError()
    except (ValueError, TypeError):
        fn["arguments"] = "{}"
        raise ValueError("send function arguments as a valid JSON object") from None
    return fn["name"], args


async def phase(
    model, workspace, messages, deadline, review=False, check_numbers=False
):
    session = workspace.session
    start_observations = workspace.observations
    start_calculations = workspace.calculations
    answer_attempts = 0
    last_candidate = None
    asked_for_calculation = False
    overflow_at = 0
    last_checkpoint = workspace.calls
    observations = deque(maxlen=8)
    skip_once = set()
    while time.monotonic() < deadline:
        tools = workspace.tools
        if review:
            tools = [
                t
                for t in tools
                if t["function"]["name"] not in {"deliver", "write_text", "checkpoint"}
            ] + [VERDICT]
        allowed = {t["function"]["name"] for t in tools}
        available = [
            tool for tool in tools if tool["function"]["name"] not in skip_once
        ]
        allowed_now = allowed - skip_once
        skip_once = set()
        try:
            message, reason, input_tokens = await model.turn(
                messages, available, deadline, "high"
            )
        except ContextFull:
            # Escalate from retaining two recent exchanges to checkpoint-only.
            if overflow_at >= 2 or not roll_context(
                messages, workspace, 2 if not overflow_at else 1
            ):
                raise
            if overflow_at:
                del messages[3:]
            overflow_at += 1
            continue
        overflow_at = 0
        calls = message.get("tool_calls") or []
        if reason == "length":
            # A token-truncated mutating call must never be dispatched.
            messages.append(
                {
                    "role": "user",
                    "content": "The last generation exceeded the output budget. Split scripts across smaller calls.",
                }
            )
            answer_attempts += 1
            if answer_attempts >= 4:
                break
            continue
        content = message.get("content") or ""
        if not calls:
            if content and not review:
                # Keep as a fallback only if the model has interacted with the task.
                if workspace.calls:
                    session.final_message = clip(content, 12000)
            answer_attempts += 1
            if answer_attempts >= 3:
                break
            if content:
                messages.append({"role": "assistant", "content": content})
            messages.append(
                {
                    "role": "user",
                    "content": "Inspect the actual result, then use "
                    + (
                        "review_result for your verdict."
                        if review
                        else "deliver with paths and your final summary."
                    ),
                }
            )
            continue
        answer_attempts = 0
        for i, call in enumerate(calls):
            if not call.get("id"):
                call["id"] = f"call_{workspace.calls}_{i}"
        # Preserve provider-specific Gemini thought signatures for tool continuations.
        messages.append(
            {**message, "role": "assistant", "content": message.get("content")}
        )
        images = []
        terminal = None
        repeats = []
        for call in calls:
            try:
                name, args = parse_call(call)
                if name not in allowed_now:
                    raise ValueError("tool unavailable in this phase")
                if name in {"deliver", "review_result"} and len(calls) != 1:
                    raise ValueError(
                        "finish with a separate single call after the tools have returned"
                    )
                if name == "deliver":
                    summary = args["summary"].strip()
                    if not summary:
                        raise ValueError("provide a final summary")
                    issues = await workspace.validate(args["paths"])
                    numeric_request = re.search(
                        r"\b(calculat\w*|comput\w*|optimi\w*|cost|sizing|size|quantif\w*)\b",
                        session.instruction,
                        flags=re.I,
                    )
                    computed = (
                        bool(args.get("computed"))
                        or workspace.calculations > 0
                        or (
                            numeric_request is not None
                            and bool(re.search(r"\d[.,]\d", summary))
                        )
                    )
                    last_candidate = Candidate(
                        args["paths"], clip(summary, 15000), issues, computed
                    )
                    if issues:
                        result = "Repair and recheck before delivery:\n" + "\n".join(
                            issues
                        )
                        session.final_message = clip(
                            summary + "\nOpen validation issues:\n" + "\n".join(issues),
                            16000,
                        )
                    else:
                        session.final_message = last_candidate.summary
                        if (
                            computed
                            and workspace.calculations == 0
                            and not asked_for_calculation
                        ):
                            asked_for_calculation = True
                            result = (
                                "Output is structurally readable. Run calculate on the original source values, "
                                "print the governing constraints and the objective for each feasible option. "
                                "Use the standard library if needed. Compare with the saved output before declaring delivery."
                            )
                        else:
                            result, terminal = (
                                "Structural check finished.",
                                last_candidate,
                            )
                elif name == "review_result":
                    if workspace.observations <= start_observations:
                        raise ValueError("first inspect evidence using the task tools")
                    if (
                        type(args["approved"]) is not bool
                        or not args["findings"].strip()
                    ):
                        raise ValueError(
                            "provide a boolean verdict with concrete findings"
                        )
                    if (
                        args["approved"]
                        and check_numbers
                        and workspace.calculations == start_calculations
                    ):
                        raise ValueError(
                            "Recompute the governing numerical claim from source with calculate, "
                            "print the comparison and check it against the saved deliverable before approval."
                        )
                    result, terminal = (
                        "Review finished.",
                        (args["approved"], clip(args["findings"], 6500)),
                    )
                else:
                    result, new_images = await workspace.act(name, args)
                    images.extend(new_images)
                    # Detect repeated observations even when the model rephrases its search.
                    # A new write or app mutation can make a previous read meaningful again.
                    if name in {
                        "inspect",
                        "find_app_tools",
                        "shell",
                        "view",
                        "call_app",
                    }:
                        digest = hashlib.sha256(result.encode("utf-8", "replace"))
                        for item in new_images:
                            digest.update(item["image_url"]["url"].encode("ascii"))
                        target = (
                            args.get("command")
                            if name == "shell"
                            else args.get("tool")
                            if name == "call_app"
                            else None
                        )
                        key = (name, target, digest.digest())
                        if observations.count(key) >= 2:
                            repeats.append(name)
                            skip_once.add(name)
                        observations.append(key)
                    elif name == "write_text":
                        observations.clear()
                    if name == "checkpoint":
                        last_checkpoint = workspace.calls
            except (
                KeyError,
                TypeError,
                ValueError,
                OSError,
                RuntimeError,
                AttributeError,
                SyntaxError,
                BadZipFile,
                ParseError,
                TaskError,
                MCPError,
            ) as exc:
                result = "Tool error: " + clip(str(exc), 700)
            messages.append(
                {"role": "tool", "tool_call_id": call["id"], "content": result}
            )
        if terminal is not None:
            return terminal
        if images:
            messages.append(
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            "text": "Requested task images, in tool-call order.",
                        },
                        *images,
                    ],
                }
            )
        if repeats:
            messages.append(
                {
                    "role": "user",
                    "content": "You have already obtained the same observation three times. Its content is in the preceding "
                    "tool results. Change the approach now. If it contains the needed values, compute the result "
                    "and write the required deliverable. If you discovered an app tool, call it with concrete "
                    "arguments. If the result is an error, diagnose it with a different operation. The repeated "
                    "tool is omitted from the next turn.",
                }
            )
        if input_tokens > 70000 or len(messages) > 145:
            if not review and workspace.calls - last_checkpoint > 5:
                messages.append(
                    {
                        "role": "user",
                        "content": "Context is long. Record a compact evidence checkpoint now.",
                    }
                )
            if (
                input_tokens > 105000
                or len(messages) > 180
                or workspace.calls == last_checkpoint
            ):
                roll_context(messages, workspace)
    return last_candidate


async def solve(session):
    now = time.monotonic()
    duration = session.time_left()
    duration = duration if duration is not None else 21600.0
    deadline = now + max(0, duration - min(12, duration * 0.08))
    workspace = Workspace(session)
    # The writer may use the full task budget if its first complete draft is still pending.
    async with httpx.AsyncClient(trust_env=True, follow_redirects=False) as client:
        model = Model(session, client)
        worker = conversation(ENGINEER, session)
        try:
            async with asyncio.timeout_at(deadline):
                if session.mcp_servers:
                    try:
                        async with asyncio.timeout(min(35, duration * 0.12)):
                            await workspace.connect()
                    except TimeoutError:
                        pass  # A later app request retries discovery.
                candidate = await phase(model, workspace, worker, deadline)
                if not candidate:
                    return (
                        session.final_message
                        or "The task ended before a deliverable could be verified."
                    )
                if candidate.issues:
                    return session.final_message
                mode = os.environ.get("VODICH_REVIEW", "adaptive")
                substantive = (
                    candidate.computed
                    or workspace.calls >= 5
                    or len(candidate.paths) > 1
                    or len(session.instruction) > 750
                )
                if mode == "off" or (mode == "adaptive" and not substantive):
                    return candidate.summary
                for _ in range(2):
                    left = deadline - time.monotonic()
                    if left < 55:
                        break
                    reviewer = conversation(
                        REVIEW,
                        session,
                        "\n\nReported deliverables:\n"
                        + json.dumps(candidate.paths, ensure_ascii=False)
                        + "\nAuthor's handoff:\n"
                        + candidate.summary
                        + "\nExcerpts read back from the files:\n"
                        + json.dumps(workspace.samples, ensure_ascii=False),
                    )
                    review_until = time.monotonic() + min(left * 0.45, 1500)
                    try:
                        async with asyncio.timeout_at(review_until):
                            verdict = await phase(
                                model,
                                workspace,
                                reviewer,
                                review_until,
                                review=True,
                                check_numbers=candidate.computed,
                            )
                    except (TimeoutError, ContextFull, ModelError):
                        break
                    if not verdict or verdict[0]:
                        break
                    session.final_message = (
                        candidate.summary + "\nReview items to resolve:\n" + verdict[1]
                    )
                    worker.append(
                        {
                            "role": "user",
                            "content": "Independent review found the following issues. Check them against original evidence. "
                            "Repair confirmed defects, validate, then use deliver again.\n"
                            + verdict[1],
                        }
                    )
                    repair = await phase(model, workspace, worker, deadline)
                    if not repair or repair.issues:
                        break
                    candidate = repair
                return session.final_message
        except TimeoutError:
            return (
                session.final_message
                or "Time expired before an output could be verified."
            )
        except (ModelError, ContextFull):
            if session.final_message:
                return session.final_message
            raise
