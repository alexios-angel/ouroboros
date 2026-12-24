"""Suggested names: what the validator keeps, and that suggesters only propose."""

from __future__ import annotations

import json
import shutil
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
from tests.support import CORPUS

from ouroboros.__main__ import main
from ouroboros.codegen import names, suggesters
from ouroboros.codegen.names import Suggestion, content_hash, decide
from ouroboros.core.registry import registry

ONE = """uint32_t FUN_00001000(int32_t param_1)
{
    uint32_t local_1;

    local_1 = DAT_00004000 + param_1;
    puts("local_1 stays in a string");
    return FUN_00002000(local_1);
}
"""
TWO = """uint32_t FUN_00002000(uint32_t param_1)
{
    return param_1 * 2;
}
"""
TEXTS = {0x1000: ONE, 0x2000: TWO}


def proposal(entry: int, answer: object, text: str | None = None) -> Suggestion:
    raw = answer if isinstance(answer, str) else json.dumps(answer)
    return Suggestion(entry, content_hash(text or TEXTS[entry]), "test", 1, raw)


def test_valid_names_are_applied_and_come_off_again() -> None:
    answer = {
        "names": {"FUN_00001000": "scaled", "param_1": "offset", "local_1": "sum",
                  "DAT_00004000": "base"},
        "comment": "Adds a base and doubles.",
    }  # fmt: skip
    naming = decide(
        TEXTS, [proposal(0x1000, answer), proposal(0x2000, {"names": {"param_1": "x"}})]
    )
    assert naming.dropped == []
    named = naming.apply(0x1000, ONE)
    assert named.startswith("/* Adds a base and doubles. */\nuint32_t scaled(int32_t offset)")
    assert "sum = base + offset;" in named
    # Text inside a string is not code and is left alone.
    assert '"local_1 stays in a string"' in named
    for entry, text in TEXTS.items():
        assert naming.strip(entry, naming.apply(entry, text)) == text


@pytest.mark.parametrize(
    ("slot", "new", "why"),
    [
        ("param_1", "while", "not a usable name"),
        ("param_1", "9lives", "not a usable name"),
        ("param_1", "a b", "not a usable name"),
        ("param_1", "local_7", "not a usable name"),
        ("param_1", "puts", "is taken"),
        ("param_1", "FUN_00002000", "not a usable name"),
        ("local_9", "ghost", "no such name"),
        ("puts", "print", "no such name"),
        ("FUN_00002000", "twice", "only from its own body"),
        ("DAT_00004000", "local_1", "not a usable name"),
    ],
)
def test_bad_proposals_change_nothing(slot: str, new: str, why: str) -> None:
    naming = decide(TEXTS, [proposal(0x1000, {"names": {slot: new}})])
    assert len(naming.dropped) == 1 and why in naming.dropped[0]
    assert naming.apply(0x1000, ONE) == ONE


def test_two_slots_cannot_take_one_name() -> None:
    naming = decide(TEXTS, [proposal(0x1000, {"names": {"param_1": "v", "local_1": "v"}})])
    assert naming.locals[0x1000] == {"local_1": "v"}
    assert len(naming.dropped) == 1
    # A local may not hide a global that was given the same name.
    answers = [
        proposal(0x1000, {"names": {"local_1": "twice"}}),
        proposal(0x2000, {"names": {"FUN_00002000": "twice"}}),
    ]
    naming = decide(TEXTS, answers)
    assert naming.globals == {"FUN_00002000": "twice"} and naming.locals[0x1000] == {}


def test_answers_for_other_text_or_in_no_format_are_ignored() -> None:
    stale = proposal(0x1000, {"names": {"param_1": "x"}}, text=ONE + " ")
    broken = proposal(0x2000, "rename everything, trust me")
    wrong = proposal(0x2000, ["param_1"])
    for suggestion in (stale, broken, wrong):
        naming = decide(TEXTS, [suggestion])
        assert len(naming.dropped) == 1
        assert all(naming.apply(entry, text) == text for entry, text in TEXTS.items())


def test_a_text_is_of_the_last_function_in_it() -> None:
    pair = "struct pair {\n    int low;\n};\n\n"
    part = "static int f_part_1(int a)\n{\n    return a;\n}\n"
    whole = "int f(int a)\n{\n    return f_part_1(a);\n}\n"
    assert names.functions(whole) == [whole]
    assert names.functions(f"{pair}{part}\n{part}\n{whole}") == [pair + part, part, whole]
    assert names.defined_name(f"{part}\n{whole}") == "f"


@pytest.mark.parametrize("comment", ["", "two\nlines", "ends */ early", "x" * 201, " padded "])
def test_bad_comments_are_dropped(comment: str) -> None:
    naming = decide(TEXTS, [proposal(0x2000, {"names": {}, "comment": comment})])
    assert naming.comments == {} and naming.apply(0x2000, TWO) == TWO


def test_sidecar_round_trip(tmp_path: Path) -> None:
    made = [proposal(0x2000, {"names": {"param_1": "x"}}), proposal(0x1000, {"names": {}})]
    names.write_sidecar(tmp_path / "a.json", made)
    names.write_sidecar(tmp_path / "b.json", reversed(made))
    assert (tmp_path / "a.json").read_bytes() == (tmp_path / "b.json").read_bytes()
    assert names.read_sidecar(tmp_path / "a.json") == sorted(made, key=lambda s: s.function)
    (tmp_path / "c.json").write_text('{"version": 99, "suggestions": []}')
    with pytest.raises(ValueError, match="not a names file"):
        names.read_sidecar(tmp_path / "c.json")


def test_rule_suggester_is_repeatable_and_modest() -> None:
    loop = """uint32_t sum(int32_t param_1)
{
    uint32_t local_1;
    int32_t local_2;
    uint64_t local_3;

    local_1 = 0;
    for (local_2 = 1; local_2 <= param_1; local_2++) {
        local_1 += local_2;
    }
    local_3 = strlen(param_1);
    return local_1;
}
"""
    rules = registry.get("suggesters", "rules")
    first = rules.suggest(names.request(loop))
    assert first == rules.suggest(names.request(loop))
    assert json.loads(first) == {"names": {"local_2": "i", "local_3": "strlen_result"}}
    naming = decide({1: loop}, [Suggestion(1, content_hash(loop), rules.model, 1, first)])
    assert naming.dropped == [] and "for (i = 1; i <= param_1; i++)" in naming.apply(1, loop)


def test_suggest_command_stores_once_and_replays(tmp_path: Path, capsys) -> None:
    binary = tmp_path / "basic.O0"
    shutil.copy(CORPUS / "elf-x86_64" / "basic.O0", binary)
    sidecar = tmp_path / "names.json"
    assert main(["suggest", str(binary), "--export", str(sidecar)]) == 0
    assert " 0 functions asked" not in capsys.readouterr().err
    first = sidecar.read_bytes()
    # Asked again, nothing is asked: the answers are in the project file.
    assert main(["suggest", str(binary), "--export", str(sidecar)]) == 0
    assert "suggest: 0 functions asked" in capsys.readouterr().err
    assert sidecar.read_bytes() == first
    outputs = []
    for _ in range(2):
        out = tmp_path / "named.c"
        assert main(["decompile", str(binary), "--names", str(sidecar), "-o", str(out)]) == 0
        outputs.append(out.read_text())
    assert outputs[0] == outputs[1] and "for (i = 1; i <= param_1; i++)" in outputs[0]


def test_remote_suggester_needs_leave_and_only_proposes(tmp_path: Path, monkeypatch) -> None:
    seen = []

    class Service(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append(body)
            # A model that misbehaves: one good name, one keyword, and code it was not asked for.
            answer = {"names": {"param_1": "count", "local_1": "return"}, "code": "int main(){}"}
            reply = json.dumps({"choices": [{"message": {"content": json.dumps(answer)}}]})
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(reply.encode())

        def log_message(self, *arguments: object) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Service)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        monkeypatch.setenv("OURO_SUGGEST_URL", f"http://127.0.0.1:{server.server_port}/v1/chat")
        monkeypatch.setenv("OURO_SUGGEST_MODEL", "test-model")
        binary = tmp_path / "basic.O0"
        shutil.copy(CORPUS / "elf-x86_64" / "basic.O0", binary)
        # Without leave nothing is sent.
        assert main(["suggest", str(binary), "--provider", "http"]) == 1
        assert seen == []
        sidecar = tmp_path / "names.json"
        arguments = [
            "suggest",
            str(binary),
            "--provider",
            "http",
            "--yes",
            "--export",
            str(sidecar),
        ]
        assert main(arguments) == 0
    finally:
        server.shutdown()
    assert seen and all(body["temperature"] == 0 for body in seen)
    assert all(body["model"] == "test-model" for body in seen)
    out = tmp_path / "named.c"
    assert main(["decompile", str(binary), "--names", str(sidecar), "-o", str(out)]) == 0
    text = out.read_text()
    assert "uint32_t sum_to(int32_t count)" in text
    assert "int main(){}" not in text and "uint32_t return;" not in text


FAKE_CLAUDE = """#!/usr/bin/env python3
import argparse, json, sys
from pathlib import Path
parser = argparse.ArgumentParser()
parser.add_argument("--print", action="store_true")
for option in ("--model", "--tools", "--system-prompt", "--output-format", "--json-schema"):
    parser.add_argument(option)
given = parser.parse_args()
asked = json.loads(sys.stdin.read())
with (Path(__file__).parent / "seen.jsonl").open("a") as log:
    log.write(json.dumps({"given": vars(given), "function": asked["function"]}) + "\\n")
assert json.loads(given.json_schema)["additionalProperties"] is False
print(json.dumps({"is_error": False, "structured_output": {"names": {"param_1": "count"}}}))
"""


def test_claude_code_suggester_asks_with_a_schema_and_no_tools(tmp_path: Path, monkeypatch) -> None:
    tools = tmp_path / "bin"
    tools.mkdir()
    fake = tools / "claude"
    fake.write_text(FAKE_CLAUDE)
    fake.chmod(0o755)
    monkeypatch.setenv("OURO_CLAUDE", str(fake))
    monkeypatch.setenv("OURO_SUGGEST_MODEL", "test-model")
    binary = tmp_path / "basic.O0"
    shutil.copy(CORPUS / "elf-x86_64" / "basic.O0", binary)
    # Without leave nothing is asked.
    assert main(["suggest", str(binary), "--provider", "claude-code"]) == 1
    assert not (tools / "seen.jsonl").exists()
    sidecar = tmp_path / "names.json"
    asking = ["suggest", str(binary), "--provider", "claude-code", "--yes", "--export"]
    assert main([*asking, str(sidecar)]) == 0
    seen = [json.loads(line) for line in (tools / "seen.jsonl").read_text().splitlines()]
    assert seen
    for call in seen:
        given = call["given"]
        assert given["print"] and given["tools"] == "" and given["model"] == "test-model"
        assert given["output_format"] == "json"
        assert json.loads(given["json_schema"]) == suggesters.ANSWER_SCHEMA
    out = tmp_path / "named.c"
    assert main(["decompile", str(binary), "--names", str(sidecar), "-o", str(out)]) == 0
    assert "uint32_t sum_to(int32_t count)" in out.read_text()
    # A machine without the command says so and asks nothing.
    monkeypatch.setenv("OURO_CLAUDE", str(tools / "absent"))
    with pytest.raises(ValueError, match="claude"):
        registry.get("suggesters", "claude-code").suggest({"function": "f"})
