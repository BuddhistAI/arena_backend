"""One side of a Battle whose models may run the skill's scripts.

The model gets one tool, ``run_script(path, input)``, next to the Arena
Prompt and the input text. ``answer`` asks it, runs the scripts it calls in
the sandbox (``ports.sandbox``), gives their output back, and asks again
until it writes its answer:

- only the skill's own scripts can run, and only with text on stdin;
- each side may make ``MAX_CALLS`` calls. A call that makes no sense (an
  unknown script, malformed arguments) counts too, and the model is told why
  it was not run;
- a script that crashes or times out is the model's to deal with: it gets
  the exit code and the error output. A sandbox that cannot run scripts at
  all raises ``SandboxError``, which fails the Battle, so an outage never
  costs a model a Vote;
- where the answer is paid from a budget, all its calls together read at most
  ``INPUT_CALLS`` times what one call may (``InputBudget``), so its cost stays
  under what was reserved for it. Long outputs are cut to fit, and the model
  is told to answer while there is still room for it.
"""

import json
import threading
import time
from dataclasses import dataclass, replace
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

from ports.model_gateway import (
    Citation,
    Completion,
    GenerationSettings,
    ModelGateway,
    ModelGatewayCancelled,
    ModelGatewayError,
    ModelGatewayNoVisibleAnswer,
    ModelGatewayTimeout,
    Tool,
    ToolCall,
    Usage,
    tool_result,
)
from ports.sandbox import MAX_INPUT_CHARACTERS, Sandbox, can_run, well_formed

RUN_SCRIPT = "run_script"
MAX_CALLS = 5
"""How many tool calls each side of a Battle may make."""
INPUT_CALLS = 2
"""The input tokens all model calls of one funded answer may read together, as
a multiple of what one call may. Most calls are far below that limit."""
FRAMING_BYTES = 1024
"""Allowed for what the provider adds around the messages of one call."""
TIME_LIMIT_SECONDS = 360
"""No new model call starts this long after a side began, so that it ends
before the stuck-Battle sweep would fail its Battle."""


@dataclass(frozen=True)
class InputBudget:
    """The input tokens one funded answer may use. Text is counted before a
    call as one token per byte, which no tokenizer exceeds."""

    per_call: int

    def left(self, used: List[Usage]) -> int:
        """What the next call may read."""
        return min(self.per_call, INPUT_CALLS * self.per_call - sum(usage.prompt_tokens for usage in used))


def _size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False).encode("utf-8", "replace"))


def runnable_scripts(paths) -> List[str]:
    """The files among ``paths`` a model can run, in path order."""
    return sorted(path for path in paths if can_run(path))


def answer(
    gateway: ModelGateway,
    sandbox: Sandbox,
    files: Mapping[str, bytes],
    model_id: str,
    system: str,
    user: str,
    settings: GenerationSettings,
    cancel: threading.Event,
    runs: List[Dict[str, Any]],
    now: Callable[[], float] = time.monotonic,
    budget: Optional[InputBudget] = None,
) -> Completion:
    """``model_id``'s answer, after the script runs it asked for.

    Args:
        files: The skill's files, by path.
        cancel: Set when the Battle's other side has failed.
        runs: Every call is added here as it ends, so the caller has them
            even when this raises. Each has the ``script`` and ``input``,
            and either what came out (``ScriptRun``) or why it was
            ``refused``.
        budget: What a funded answer may read, or None without a limit.

    Returns:
        The output of the last turn, and the usage of all of them together.

    Raises:
        SandboxError: The sandbox could not run a script.
        ModelGatewayNoVisibleAnswer: The answer is empty; it carries the
            usage of all turns together.
        ModelGatewayError: A model call failed, the model went on calling
            scripts when told to answer, or the answer is over ``budget``.
    """
    scripts = runnable_scripts(files)
    tools = (_tool(scripts),)
    messages: List[Mapping[str, Any]] = [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]
    used: List[Usage] = []
    # Each turn's web search sources, kept for the answer: every page once.
    cited: Dict[str, Citation] = {}
    framing = FRAMING_BYTES + _size([tools[0].name, tools[0].description, tools[0].parameters])
    deadline = now() + TIME_LIMIT_SECONDS
    while True:
        if now() >= deadline:
            raise ModelGatewayTimeout(f"{model_id} was still running scripts after {TIME_LIMIT_SECONDS} seconds")
        may_call = len(runs) < MAX_CALLS
        if budget is not None:
            size = _size(messages) + framing
            left = budget.left(used)
            if size > left:
                raise ModelGatewayError(f"{model_id} reached the input limit of a funded answer")
            # Only with room for one more call that reads all this again, what
            # the model writes now (up to 4 bytes per token) and some output.
            after = min(budget.per_call, INPUT_CALLS * budget.per_call - sum(u.prompt_tokens for u in used) - size)
            may_call = may_call and size + 4 * settings.max_tokens + 8192 <= after
        try:
            turn = gateway.complete_turn(
                model_id, messages, settings, tools, may_call_tools=may_call, cancel=cancel
            )
        except ModelGatewayNoVisibleAnswer as exc:
            used.append(exc.completion.usage)
            raise ModelGatewayNoVisibleAnswer(Completion(exc.completion.output, _total(used))) from None
        used.append(turn.usage)
        for citation in turn.citations:
            cited.setdefault(citation.url, citation)
        if not turn.tool_calls:
            return Completion(turn.output, _total(used), tuple(cited.values()))
        if not may_call:
            raise ModelGatewayError(f"{model_id} went on calling scripts when it had to answer")
        messages.append(turn.message)
        for index, call in enumerate(turn.tool_calls):
            if cancel.is_set():
                raise ModelGatewayCancelled(f"{model_id}: cancelled before running a script")
            result = _run(sandbox, files, scripts, call, runs)
            if budget is not None:
                room = budget.left(used) - _size(messages) - framing
                result = _cut(result, room // (len(turn.tool_calls) - index) - _size(tool_result(call, "")))
            messages.append(tool_result(call, result))


def _tool(scripts: List[str]) -> Tool:
    return Tool(
        name=RUN_SCRIPT,
        description=(
            "Run one of the scripts that come with your instructions and get back what it prints. The script "
            "gets 'input' on standard input and no command-line arguments. It runs in the folder that holds "
            "the instructions' files, without internet access, and must finish within 10 seconds. Every run "
            f"starts fresh: files a script writes are gone afterwards. You can make at most {MAX_CALLS} calls."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "enum": scripts, "description": "The script to run"},
                "input": {"type": "string", "description": "The text the script reads from standard input"},
            },
            "required": ["path", "input"],
            "additionalProperties": False,
        },
    )


def _run(
    sandbox: Sandbox, files: Mapping[str, bytes], scripts: List[str], call: ToolCall, runs: List[Dict[str, Any]]
) -> str:
    """Run what ``call`` asks for, add it to ``runs``, and give the text the
    model gets back."""
    script, input_text, refused = _arguments(call, scripts)
    if len(runs) >= MAX_CALLS:
        # One turn asked for more calls than were left. Not recorded: nothing
        # ran, and a turn may hold any number of them.
        return json.dumps({"error": f"Not run: you have made all {MAX_CALLS} calls. Write your answer now."})
    record: Dict[str, Any] = {"script": script, "input": input_text}
    if refused is not None:
        runs.append({**record, "refused": refused})
        return json.dumps({"error": f"Not run: {refused}"}, ensure_ascii=False)
    result = sandbox.run(files, script, input_text)
    runs.append({**record, **result.as_dict()})
    shown = {"exit_code": result.exit_code, "stdout": result.stdout, "stderr": result.stderr}
    if result.timed_out:
        shown["note"] = "The script was stopped because it ran too long."
    elif result.truncated:
        shown["note"] = "The output was too long and was cut."
    return json.dumps(shown, ensure_ascii=False)


def _cut(result: str, room: int) -> str:
    """``result``, as ``_run`` gives it, with its output cut to ``room`` bytes."""
    if _size(result) <= room:
        return result
    shown = json.loads(result)
    shown["note"] = "The output was too long and was cut."
    while _size(result) > room and (shown.get("stdout") or shown.get("stderr")):
        for stream in ("stdout", "stderr"):
            shown[stream] = shown[stream][: len(shown[stream]) // 2]
        result = json.dumps(shown, ensure_ascii=False)
    return result


def _arguments(call: ToolCall, scripts: List[str]) -> Tuple[str, str, Optional[str]]:
    """The script and the input ``call`` names, and why it cannot run (None
    if it can)."""
    try:
        arguments = json.loads(call.arguments or "{}")
    except ValueError:
        arguments = None
    if not isinstance(arguments, dict):
        return "", "", "the arguments are not a JSON object."
    path, text = arguments.get("path"), arguments.get("input", "")
    script = well_formed(path) if isinstance(path, str) else ""
    input_text = well_formed(text) if isinstance(text, str) else ""
    if call.name != RUN_SCRIPT:
        return script, input_text, f"there is no tool '{well_formed(call.name)}', only '{RUN_SCRIPT}'."
    if script not in scripts:
        return script, input_text, f"'path' must be one of: {', '.join(scripts)}."
    if not isinstance(text, str):
        return script, input_text, "'input' must be a string."
    if len(input_text) > MAX_INPUT_CHARACTERS:
        return script, "", f"'input' may be at most {MAX_INPUT_CHARACTERS} characters."
    return script, input_text, None


def _total(used: List[Usage]) -> Usage:
    """All turns' usage as one: the tokens and cost added up, the rest as
    the last turn gave it."""
    reasoning = [usage.reasoning_tokens for usage in used if usage.reasoning_tokens is not None]
    return replace(
        used[-1],
        prompt_tokens=sum(usage.prompt_tokens for usage in used),
        completion_tokens=sum(usage.completion_tokens for usage in used),
        cost_usd=sum(usage.cost_usd for usage in used),
        reasoning_tokens=sum(reasoning) if reasoning else None,
    )
