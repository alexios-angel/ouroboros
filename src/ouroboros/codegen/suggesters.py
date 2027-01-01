"""The suggesters that ship with the program.

`rules` needs no model: it names things from what the code plainly shows.
`http` asks a language model over the network and `claude-code` asks one
through the user's own Claude Code; each is used only when the user names it.
All only propose; `codegen.names` decides what is kept.
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import urllib.request
from collections.abc import Mapping
from typing import Any

from ouroboros.codegen.names import is_slot, tokens
from ouroboros.core.programs import on_path
from ouroboros.core.registry import register_suggester

COUNTERS = ("i", "j", "k", "m", "n")
INSTRUCTIONS = (
    "You are given one decompiled C function. Propose better names for the listed slots only. "
    "Answer with one JSON object and nothing else, in the given answer_format. "
    "Leave out any slot you are not sure about. Do not rewrite the code."
)


def _significant(text: str) -> list[tuple[str, str]]:
    return [(kind, piece) for kind, piece in tokens(text) if kind not in ("SPACE", "COMMENT")]


@register_suggester
class RuleSuggester:
    """Names from the code alone: loop counters, and values kept from a named call."""

    name = "rules"
    model = "ouro-rules-1"

    def suggest(self, request: Mapping[str, Any]) -> str:
        pieces = _significant(str(request["code"]))
        names: dict[str, str] = {}
        counters = iter(COUNTERS)
        used = {piece for kind, piece in pieces if kind == "IDENT"}
        for index, (kind, piece) in enumerate(pieces):
            if kind != "IDENT" or not piece.startswith("local_") or piece in names:
                continue
            after = [text for _, text in pieces[index + 1 : index + 4]]
            before = [text for _, text in pieces[max(index - 2, 0) : index]]
            if after[:2] == ["+", "+"] and before[-1:] in (["("], [";"]):
                # The step of a `for` loop.
                name = next((c for c in counters if c not in used), None)
            elif len(after) == 3 and after[0] == "=" and after[2] == "(" and not is_slot(after[1]):
                name = f"{after[1].strip('_')}_result"
            else:
                continue
            if name is not None and name not in used:
                names[piece] = name
                used.add(name)
        return json.dumps({"names": names}, sort_keys=True)


@register_suggester
class HttpSuggester:
    """Asks a chat-completions service, one function at a time, at temperature 0.

    `OURO_SUGGEST_URL` is the address, `OURO_SUGGEST_MODEL` the model and
    `OURO_SUGGEST_KEY` the key. The decompiled function is sent to that service.
    """

    name = "http"
    remote = True

    @property
    def model(self) -> str:
        return os.environ.get("OURO_SUGGEST_MODEL", "")

    def suggest(self, request: Mapping[str, Any]) -> str:
        url = os.environ.get("OURO_SUGGEST_URL")
        if not url or not self.model:
            raise ValueError(
                "set OURO_SUGGEST_URL and OURO_SUGGEST_MODEL to use the http suggester"
            )
        if not url.startswith(("https://", "http://")):
            raise ValueError("OURO_SUGGEST_URL must be an http or https address")
        body = {
            "model": self.model,
            "temperature": 0,
            "messages": [
                {"role": "system", "content": INSTRUCTIONS},
                {"role": "user", "content": json.dumps(dict(request), sort_keys=True)},
            ],
        }
        headers = {"Content-Type": "application/json"}
        key = os.environ.get("OURO_SUGGEST_KEY")
        if key:
            headers["Authorization"] = f"Bearer {key}"
        call = urllib.request.Request(url, json.dumps(body).encode(), headers)
        with urllib.request.urlopen(call, timeout=120) as reply:
            answer = json.load(reply)
        return str(answer["choices"][0]["message"]["content"])


# The only shape an answer may have. Claude Code holds the model to it, so an
# answer with anything else in it never comes back.
ANSWER_SCHEMA = {
    "type": "object",
    "properties": {
        "names": {"type": "object", "additionalProperties": {"type": "string"}},
        "comment": {"type": "string"},
    },
    "required": ["names"],
    "additionalProperties": False,
}


@register_suggester
class ClaudeCodeSuggester:
    """Asks the model behind the user's Claude Code subscription, one function at a time.

    It runs the `claude` command with no tools and with `ANSWER_SCHEMA` as the
    only answer allowed. `OURO_SUGGEST_MODEL` picks the model (default `sonnet`)
    and `OURO_CLAUDE` the command. The decompiled function is sent to Anthropic.
    """

    name = "claude-code"
    remote = True

    @property
    def model(self) -> str:
        return os.environ.get("OURO_SUGGEST_MODEL", "sonnet")

    def suggest(self, request: Mapping[str, Any]) -> str:
        command = on_path(os.environ.get("OURO_CLAUDE", "claude"))
        if command is None:
            raise ValueError("the claude-code suggester needs the `claude` command on the path")
        arguments = [command, "--print", "--model", self.model, "--tools", ""]
        arguments += ["--system-prompt", INSTRUCTIONS, "--output-format", "json"]
        arguments += ["--json-schema", json.dumps(ANSWER_SCHEMA)]
        # An empty folder, so no project instructions of the user's are read in.
        with tempfile.TemporaryDirectory() as folder:
            done = subprocess.run(
                arguments,
                input=json.dumps(dict(request), sort_keys=True),
                capture_output=True,
                text=True,
                timeout=300,
                cwd=folder,
                check=False,
            )
        if done.returncode != 0:
            raise ValueError(f"claude ended with status {done.returncode}: {done.stderr.strip()}")
        reply = json.loads(done.stdout)
        if reply.get("is_error") or "structured_output" not in reply:
            raise ValueError(f"claude gave no answer: {reply.get('result', '')}")
        return json.dumps(reply["structured_output"], sort_keys=True)
