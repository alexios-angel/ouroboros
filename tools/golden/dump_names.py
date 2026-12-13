#!/usr/bin/env -S uv run
"""Write the names files of the corpus binaries, and the named C they give, as goldens.

No model is called here (CLAUDE.md section 7, rule 6). The answers were written
by the agent that did this work, reading the same request `ouro suggest` sends
for each function. They are kept in `names_answers.json`: per source program
and function, and per binary where one needs its own. An answer is cut down to
the slots the function really has before it is stored, so nothing is proposed
for a name that is not there.

A golden that exists is never written over. `--show` prints what there is to
name in each binary instead of writing anything.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from tests.support import decompile_binaries, golden_c, golden_named, golden_names  # noqa: E402

from ouroboros.__main__ import function_texts, opened  # noqa: E402
from ouroboros.__main__ import main as ouro  # noqa: E402
from ouroboros.codegen import names  # noqa: E402

ANSWERS = Path(__file__).with_name("names_answers.json")


def answer_for(authored: dict, binary: Path, asking: dict) -> dict | None:
    """The authored answer for one function of one binary, with only the slots it has."""
    function = asking["function"]
    found = authored["binaries"].get(binary.name, {}).get(function)
    if found is None:
        found = authored["sources"].get(binary.stem, {}).get(function)
    if found is None:
        return None
    kept = {slot: new for slot, new in found.get("names", {}).items() if slot in asking["slots"]}
    answer: dict = {"names": kept}
    if "comment" in found:
        answer["comment"] = found["comment"]
    return answer


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--show", action="store_true", help="print the slots of each function")
    parser.add_argument("--code", help="with --show: also print this function's code")
    args = parser.parse_args()
    authored = json.loads(ANSWERS.read_text(encoding="utf-8"))
    for binary in decompile_binaries():
        sidecar, named = golden_names(binary), golden_named(binary)
        if not args.show and sidecar.exists() and named.exists():
            print(f"kept   {sidecar.relative_to(ROOT)}")
            continue
        with tempfile.TemporaryDirectory() as scratch:
            project = Path(scratch) / "p.ouro"
            plain = Path(scratch) / "plain.c"
            status = ouro(["decompile", str(binary), "--project", str(project), "-o", str(plain)])
            if status:
                return status
            assert plain.read_text() == golden_c(binary).read_text(), binary
            arguments = argparse.Namespace(target=binary, project=project, loader=None)
            with opened(arguments) as analysis:
                texts = function_texts(analysis, "c")
            made = []
            for entry, text in texts.items():
                asking = names.request(text)
                if args.show:
                    print(f"{binary.parent.name}/{binary.name} {asking['function']}: "
                          f"{' '.join(asking['slots'])}")  # fmt: skip
                    if args.code == asking["function"]:
                        print(text)
                    continue
                answer = answer_for(authored, binary, asking)
                if answer is not None:
                    made.append(
                        names.Suggestion(
                            entry, names.content_hash(text), authored["model"],
                            names.PROMPT_VERSION, json.dumps(answer, sort_keys=True),
                        )
                    )  # fmt: skip
            if args.show:
                continue
            naming = names.decide(texts, made)
            if naming.dropped:
                print(f"{binary.name}: dropped {naming.dropped}", file=sys.stderr)
                return 1
            sidecar.parent.mkdir(parents=True, exist_ok=True)
            named.parent.mkdir(parents=True, exist_ok=True)
            names.write_sidecar(sidecar, made)
            status = ouro(["decompile", str(binary), "--project", str(project),
                           "--names", str(sidecar), "-o", str(named)])  # fmt: skip
            if status:
                return status
        print(f"wrote  {sidecar.relative_to(ROOT)} and {named.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
