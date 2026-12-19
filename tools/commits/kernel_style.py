#!/usr/bin/env -S uv run --script
# /// script
# requires-python = "==3.13.*"
# dependencies = [
#     "gitlint-core>=0.19,<0.20",
#     "spacy>=3.8,<3.9",
#     "en-core-web-sm @ https://github.com/explosion/spacy-models/releases/download/en_core_web_sm-3.8.0/en_core_web_sm-3.8.0-py3-none-any.whl",
#     "pygit2>=1.21,<2",
# ]
# ///
"""Commit messages in the style of the Linux kernel: check them, and put drafts into it.

    kernel_style.py lint [<revisions>]      check a commit, or each one of a range A..B
                                            (default HEAD), with gitlint's checks
    kernel_style.py lint --message <file>   check one message, as a commit-msg hook would
    kernel_style.py fix <file> [--commit <revision>]
                                            print a draft put into the style, then what it
                                            leaves for a person to settle

The style is the one the kernel's Documentation/process/submitting-patches.rst asks for. The
subject is "<prefix>: <summary>" in at most 72 characters: the prefix is the part of the
tree the change is in, and the summary says what the change does, in the imperative ("add",
not "adds" or "added"). Then a blank line, and a body that says why and what, wrapped at 72
columns, citing another commit as commit <12 hex digits> ("<its subject>").

What is data is in kernel_style.toml beside this file: the prefix each path is filed under,
what is code in a sentence, the verbs a summary may begin with, and what a message may not
say. Grammar is read with spaCy's small English model, taught by `english` to read each
piece of code as one name: each word's part of speech and lemma, how the words of a
sentence hang together, and where sentences end. pygit2 reads the repository, and gitlint
runs the checks, its own and the ones here, on what pygit2 read, so no git process is
started. A Signed-off-by line is its author's own certificate (the Developer's Certificate
of Origin), so nothing here writes one.
"""

import argparse
import ast
import functools
import re
import sys
import textwrap
import tomllib
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import FunctionType

import pygit2
import spacy
from gitlint import rules
from gitlint.config import LintConfig
from gitlint.git import GitCommit, GitCommitMessage, GitContext
from gitlint.lint import GitLinter
from pygit2.enums import DeltaStatus, RevSpecFlag, SortMode
from spacy.language import Language
from spacy.matcher import Matcher
from spacy.tokenizer import Tokenizer  # ty: ignore[import-not-found]  (compiled, no stub)
from spacy.tokens import Doc, Span, Token
from spacy.util import compile_prefix_regex, compile_suffix_regex

STYLE = tomllib.loads(Path(__file__).with_suffix(".toml").read_text())
CODE = STYLE["code"]
GRAMMAR = STYLE["grammar"]
REFERENCES = STYLE["references"]
SUBJECT_ROOM = STYLE["limits"]["subject"]
BODY_WIDTH = STYLE["limits"]["body"]
SUBJECT = re.compile(r"(?P<prefix>[\w.][\w./-]*): (?P<summary>\S.*)")
COMMIT_ID = re.compile(r"\b[0-9a-f]{7,40}\b")
FIXES = re.compile(r'Fixes: [0-9a-f]{12,40} \(".+"\)')
VERBS = frozenset(GRAMMAR["verbs"])
# Tags of a verb that is not in the imperative: "adds", "added", "adding".
NOT_IMPERATIVE = {"VBZ", "VBD", "VBN", "VBG"}
# Dependency labels of the subject of a clause.
SUBJECTS = {"nsubj", "csubj", "nsubjpass", "csubjpass"}


# Prefixes


def prefix_of(path: str) -> str:
    """The prefix a path's changes are filed under, or "" for one that counts for none."""
    for rule in STYLE["paths"]:
        if found := re.fullmatch(rule["match"], path):
            return rule["prefix"].format(**found.groupdict())
    return ""


def choose_prefix(changes: Mapping[str, int]) -> str:
    """The most specific prefix that holds most of the lines a change adds and removes.

    `changes` gives each path's count of lines (a binary file counts as one). A prefix holds
    the lines of every file filed under it: `passes/mba` its own, `passes` those of all the
    passes. Where no prefix holds the share kernel_style.toml asks for, the part of the tree
    with the most lines is taken.
    """
    held: Counter[str] = Counter()
    for path, lines in changes.items():
        parts = prefix_of(path).split("/")
        if parts == [""]:
            continue
        for depth in range(1, len(parts) + 1):
            held["/".join(parts[:depth])] += max(lines, 1)
    if not held:
        return STYLE["fallback"]
    whole = sum(lines for prefix, lines in held.items() if "/" not in prefix)
    covering = [prefix for prefix, lines in held.items() if lines >= STYLE["share"] * whole]
    if covering:
        return max(covering, key=lambda prefix: (prefix.count("/"), held[prefix]))
    return max((prefix for prefix in held if "/" not in prefix), key=held.__getitem__)


# Code in English: what one word of code looks like


CODE_WORDS: dict[str, Callable[[str], bool]] = {}


def code_word[Check: FunctionType](check: Check) -> Check:
    """Add a check to those that say whether one word is code. The tokenizer keeps a word
    whole that one of them says is, the model reads it as a name, and a pattern in
    kernel_style.toml may ask for it as `_.is_<the check's name>`."""
    CODE_WORDS[check.__name__] = check
    return check


def is_code_word(word: str) -> bool:
    return any(check(word) for check in CODE_WORDS.values())


def name_like(text: str) -> bool:
    """Whether a text is a name of code: parts that are identifiers, with dots or dashes
    between them."""
    return all(part.isidentifier() for part in text.replace("-", "_").split("."))


@code_word
def listed(word: str) -> bool:
    """A word kernel_style.toml lists as code: x86-64."""
    return word in CODE["words"]


@code_word
def file_name(word: str) -> bool:
    """A file's name with an extension kernel_style.toml lists: check.py, .sla, .gitignore."""
    stem, dot, extension = word.rpartition(".")
    return dot == "." and extension in CODE["extensions"] and (stem == "" or name_like(stem))


@code_word
def path(word: str) -> bool:
    """A path: tools/check.py, tests/corpus/, /proc/meminfo; not two words like "and/or"."""
    parts = word.split("/")
    named = [part for part in parts if part]
    if len(parts) < 2 or not named or not all(name_like(part) for part in named):
        return False
    return len(named) > 2 or "" in parts or any(file_name(part) or "_" in part for part in named)


@code_word
def call(word: str) -> bool:
    """A call: _free_memory(), os.sysconf()."""
    return word.endswith("()") and name_like(word[:-2])


@code_word
def dotted_name(word: str) -> bool:
    """A name with dots in it: PassPipeline.decompile, x.foo."""
    return "." in word and name_like(word)


@code_word
def inner_capital(word: str) -> bool:
    """A name with a capital inside it: toAddr, BinaryBuffer, MemAvailable."""
    return (
        word.isidentifier()
        and any(c.isupper() for c in word[1:])
        and any(c.islower() for c in word)
    )


@code_word
def snake_case(word: str) -> bool:
    """A name with an underscore in it: known_bits, SC_AVPHYS_PAGES, __init__."""
    return "_" in word and word.isidentifier() and any(c.isalnum() for c in word)


@code_word
def option(word: str) -> bool:
    """An option: -j, --to, -loader-baseAddr."""
    name = word.removeprefix("-").removeprefix("-")
    return name != word and name[:1].isalpha() and name_like(name)


# Code in English: the model


@functools.cache
def english() -> Language:
    """spaCy's small English model, taught to read each piece of code as one proper noun.

    - The tokenizer keeps a word whole that a check of `CODE_WORDS` says is code, and leaves
      the characters that join the parts of a name (kernel_style.toml's `joining`) on it.
    - A span ruler finds the code before the model reads anything: such a word, and the
      runs of words kernel_style.toml's patterns match. `merge_entities` makes each one token,
      labelled CODE.
    - The attribute ruler tags each as a proper noun, after the model's tagger.
    """
    nlp = spacy.load("en_core_web_sm", exclude=["ner"])
    for name, check in CODE_WORDS.items():
        Token.set_extension(
            f"is_{name}", getter=lambda token, check=check: check(token.text), force=True
        )
    Token.set_extension("is_code", getter=lambda token: is_code_word(token.text), force=True)
    Token.set_extension("opens_code", getter=opens_code, force=True)
    joining = set(CODE["joining"])
    tokenizer = nlp.tokenizer
    assert isinstance(tokenizer, Tokenizer)
    tokenizer.prefix_search = compile_prefix_regex(
        [p for p in nlp.Defaults.prefixes or () if p not in joining]
    ).search
    tokenizer.suffix_search = compile_suffix_regex(
        [s for s in nlp.Defaults.suffixes or () if s not in joining]
    ).search
    tokenizer.token_match = is_code_word
    ruler = nlp.add_pipe(
        "span_ruler",
        name="code",
        before="tok2vec",
        config={"annotate_ents": True, "spans_key": None},
    )
    ruler.add_patterns(CODE["patterns"])  # ty: ignore[missing-attribute]
    nlp.add_pipe("merge_entities", after="code")
    proper = {"TAG": "NNP", "POS": "PROPN"}
    attributes = nlp.get_pipe("attribute_ruler")
    attributes.add([[{"ENT_TYPE": "CODE"}], [{"TEXT": {"IN": GRAMMAR["names"]}}]], proper)  # ty: ignore[missing-attribute]
    return nlp


def is_code(token: Token) -> bool:
    return token.ent_type_ == "CODE"


def opens_code(token: Token) -> bool:
    """Whether a backtick opens a quotation of code: it begins the text, or follows a blank or
    an opening bracket. One straight after a word closes the quotation before it, even with
    punctuation after it (`a`; then `b`)."""
    if token.text != "`":
        return False
    if token.i == 0:
        return True
    before = token.doc[token.i - 1]
    return bool(before.whitespace_) or before.is_space or before.is_left_punct


@functools.cache
def known_verbs() -> frozenset[str]:
    """The verbs WordNet knows, from the table spaCy's English lemmatizer carries."""
    lemmatizer = english().get_pipe("lemmatizer")
    return frozenset(lemmatizer.lookups.get_table("lemma_index")["verb"])  # ty: ignore[missing-attribute]


# Grammar


def lower_first(text: str) -> str:
    return text[:1].lower() + text[1:]


def upper_first(text: str) -> str:
    return text[:1].upper() + text[1:]


def render(tokens: Iterable[Token], edits: Mapping[int, str]) -> str:
    """The tokens' text, with token `i` written as `edits[i]` (an empty edit drops it)."""
    out = []
    for token in tokens:
        text = edits.get(token.i, token.text)
        if text:
            out.append(text + token.whitespace_)
    return "".join(out).strip()


def conjoined(verb: Token) -> list[Token]:
    """The verbs joined to `verb` by "and" or a comma, in order."""
    found = []
    for child in verb.children:
        if child.dep_ == "conj" and child.pos_ in ("VERB", "AUX"):
            found += [child, *conjoined(child)]
    return found


def common(token: Token) -> str:
    """A token that begins a phrase, written as it is inside a sentence: "The" is "the", but
    a name ("Ghidra"), an acronym ("ELF") and code stay as they are."""
    if is_code(token) or token.tag_ in ("NNP", "NNPS") or token.text[1:2].isupper():
        return token.text
    return lower_first(token.text)


def leads_with_verb(text: str) -> Doc | None:
    """The parse of a clause that begins with its verb and has no subject ("Reads the file",
    "print the loops"), read after an "I" so that the model sees its first word as a verb;
    None when that word is not a verb.

    The first word is a verb where kernel_style.toml lists it, or where the model reads it as
    one without the "I" too and WordNet knows it as one: "Command line with X" is a noun
    phrase, as are "Goldens for X". A listed verb counts wherever the model tags it as a
    verb, even where the parse hangs it on the next word ("print loops that test first").
    """
    plain = english()(text)
    if not len(plain) or is_code(plain[0]):
        return None
    probe = english()("I " + lower_first(text))
    verb = probe[1]
    lemma = verb.lemma_.lower()
    if not verb.tag_.startswith("VB") or (verb.dep_ != "ROOT" and lemma not in VERBS):
        return None
    if plain[0].dep_ in ("nsubjpass", "csubjpass"):
        return None  # "Writes to the block are named": the first word is what is named
    if verb.tag_ in ("VBD", "VBN", "VBG") and plain[0].dep_ == "amod":
        return None  # "Shared expressions", "Floating point": a participle says what kind
    if lemma in VERBS or (plain[0].pos_ in ("VERB", "AUX") and lemma in known_verbs()):
        return probe
    return None


def in_imperative(probe: Doc, tags: set[str] = NOT_IMPERATIVE) -> str:
    """The clause of a probe that `leads_with_verb` made, without its "I", with its verb and
    the verbs joined to it in the imperative where their tags are among `tags`: "reads X and
    prints it" is "read X and print it"."""
    verb = probe[1]
    edits = {each.i: each.lemma_.lower() for each in [verb, *conjoined(verb)] if each.tag_ in tags}
    return render(probe[1:], edits)


def clause_in_imperative(text: str, scope: set[str], noun_verb: str | None) -> str | None:
    """A summary put in the imperative; None where that takes a person.

    - One that begins with its verb has the verb in the imperative: "Adds X" is "add X".
    - A passive one is turned round: "Writes to X are named and reported" is "name and report
      writes to X".
    - One that begins with its subject, then its verb in the present, is told to its subject:
      "Packing rules skip X" is "make packing rules skip X", or "skip X" where the subject only
      names the prefix's part of the tree. ("Conditions, commands at a stop" is a list.)
    - A noun phrase gets `noun_verb` ("add" for a change that adds files): "Flat scripting
      API" is "add flat scripting API".
    """
    if probe := leads_with_verb(text):
        return in_imperative(probe)
    doc = english()(text)
    root = doc[:].root
    subject = next((child for child in root.children if child.dep_ in SUBJECTS), None)
    if root.pos_ in ("VERB", "AUX") and subject is not None and subject.left_edge.i == 0:
        thing = doc[subject.left_edge.i : subject.right_edge.i + 1]
        verbs = [root, *conjoined(root)]
        between = doc[thing.end : root.i]
        if any(token.is_punct or token.pos_ not in ("ADV", "AUX", "PART") for token in between):
            return None
        if root.tag_ == "VBN" and any(child.dep_ == "auxpass" for child in root.children):
            if any(verb.tag_ != "VBN" for verb in verbs):
                return None  # "X is listed, and holds Y" turns round only in part
            done = " and ".join(verb.lemma_.lower() for verb in verbs)
            kept = {*range(thing.start, thing.end), *(verb.i for verb in verbs)}
            rest = [
                token
                for token in doc
                if token.i not in kept
                and token.dep_ not in ("auxpass", "aux")
                and not (token.dep_ == "cc" and token.head in verbs)
                and not (token.dep_ == "advmod" and token.lower_ in GRAMMAR["dropped"])
            ]
            after = render(rest, {})
            gap = "" if after[:1] in (",", ";", ":", ".") else " "
            return f"{done} {render(thing, {thing.start: common(thing[0])})}{gap}{after}".strip()
        if root.tag_ not in ("VBZ", "VBP"):
            return None  # "Slots folded", "Breakages no test noticed": a participle, or a list
        edits = {
            verb.i: verb.lemma_.lower() for verb in verbs if verb.tag_ in NOT_IMPERATIVE | {"VBP"}
        }
        for child in root.children:
            if (
                child.dep_ == "advmod" and child.lower_ in GRAMMAR["dropped"]
            ) or child.dep_ == "aux":
                edits[child.i] = ""
        if root.lemma_ == "be":
            edits[root.i] = ""
        named = words_of(thing.text)
        if named and named <= scope:
            edits.update({token.i: "" for token in thing})
        else:
            edits[thing.start] = "make " + common(thing[0])
        return render(doc, edits)
    if noun_verb:
        return f"{noun_verb} {common(doc[0])}{doc[0].whitespace_}{doc[1:].text}".strip()
    return None


def trailing_phrase(doc: Doc) -> Span | None:
    """The shortest phrase at the end of a clause that only adds to what comes before it ("as
    Ghidra does", "with the module copied from ctcompile"), with the comma before it, to the
    end of the clause. A last piece the parser read as a sentence of its own comes first."""
    sentences = list(doc.sents)
    if len(sentences) > 1 and sentences[-1].start > 1:
        return doc[sentences[-1].start :]
    end = len(doc)
    while end and (doc[end - 1].is_punct or doc[end - 1].dep_ == "punct"):
        end -= 1
    found = [
        token
        for token in doc
        if token.dep_ in GRAMMAR["trailing"] and token.i > 1 and token.right_edge.i == end - 1
    ]
    if not found:
        return None
    start = max(token.left_edge.i for token in found)
    while start and doc[start - 1].dep_ in ("punct", "cc"):
        start -= 1
    return doc[start:] if start > 1 else None


def parenthesis(doc: Doc) -> Span | None:
    """The last parenthesis of a clause, with the blank before it."""
    closes = [token.i for token in doc if token.text == ")"]
    if not closes:
        return None
    opens = [token.i for token in doc[: closes[-1]] if token.text == "("]
    return doc[opens[-1] : closes[-1] + 1] if opens else None


def fit(summary: str, room: int) -> tuple[str, list[str]]:
    """`summary` cut down to `room` characters by taking whole phrases off its end, a
    parenthesis first; and what was taken off. It may still be too long."""
    left: list[str] = []
    while len(summary) > room:
        doc = english()(summary)
        if (cut := parenthesis(doc)) is not None:
            left.append(cut.text)
            summary = (doc[: cut.start].text_with_ws + doc[cut.end :].text).strip()
            continue
        if (cut := trailing_phrase(doc)) is None:
            break
        left.insert(0, cut.text.strip(" ,;"))
        summary = doc[: cut.start].text.rstrip(" ,;")
    return summary, left


def is_topic(words: str) -> bool:
    """Whether the part of an old subject before its colon names a topic ("Emulator", "SLEIGH
    compiler", "ouro describe") and is not a clause of its own ("Solvers are plugins")."""
    doc = english()(words)
    return len(doc) <= 5 and not any(token.tag_ in ("VBZ", "VBP", "VBD", "MD") for token in doc)


def words_of(text: str) -> set[str]:
    """The lemmas of the words of a text that carry its meaning, code as it is written."""
    return {
        token.text.lower() if is_code(token) else token.lemma_.lower()
        for token in english()(text)
        if is_code(token) or (token.is_alpha and not token.is_stop)
    }


def in_style(prose: str) -> str:
    """Prose with each sentence that tells what a change does put in the imperative.

    - One with no subject that begins with its verb: "Reads the file and prints it" is "Read
      the file and print it".
    - One that says what something now does: "The check now reads X" is "Make the check read X".
    """
    out = []
    for sentence in english()(prose).sents:
        out.append(sentence_in_style(sentence.text) + sentence.text_with_ws[len(sentence.text) :])
    return "".join(out)


def sentence_in_style(sentence: str) -> str:
    # Only a verb in the third person: "Checked against Wine" notes a test, and stays.
    if (probe := leads_with_verb(sentence)) is not None and probe[1].tag_ == "VBZ":
        return upper_first(in_imperative(probe, {"VBZ"}))
    doc = english()(sentence)
    root = doc[:].root
    now = next(
        (child for child in root.children if child.dep_ == "advmod" and child.lower_ == "now"), None
    )
    subject = next((child for child in root.children if child.dep_ == "nsubj"), None)
    if now is None or subject is None or root.tag_ not in ("VBZ", "VBP") or now.i > root.i:
        return sentence
    edits = {now.i: "", subject.left_edge.i: "Make " + common(subject.left_edge)}
    edits.update(
        {
            verb.i: verb.lemma_.lower()
            for verb in [root, *conjoined(root)]
            if verb.tag_ in ("VBZ", "VBP")
        }
    )
    if root.lemma_ == "be":
        edits[root.i] = ""
    return render(doc, edits)


def first_sentence(text: str) -> str:
    paragraph = " ".join(text.split("\n\n")[0].split())
    return next(english()(paragraph).sents).text if paragraph else ""


# Bodies


def pieces(body: str) -> Iterator[list[tuple[str, str]]]:
    """The body's paragraphs, each as its pieces in order: ("text", prose), ("item", a list
    item without its dash) or ("code", a line indented by four spaces, kept as it is)."""
    for paragraph in re.split(r"\n[ \t]*\n", body.strip("\n")):
        found: list[tuple[str, str]] = []
        for line in paragraph.split("\n"):
            last = found[-1][0] if found else None
            if line.startswith("    ") and last != "item":
                found.append(("code", line))
            elif line.startswith("- "):
                found.append(("item", line[2:].strip()))
            elif last == "text" or (last == "item" and line.startswith("  ")):
                kind, text = found[-1]
                found[-1] = (kind, f"{text} {line.strip()}")
            elif line.strip():
                found.append(("text", line.strip()))
        yield found


def wrapped(kind: str, text: str) -> str:
    if kind == "code":
        return text
    first, rest = ("- ", "  ") if kind == "item" else ("", "")
    return textwrap.fill(
        text,
        BODY_WIDTH,
        initial_indent=first,
        subsequent_indent=rest,
        break_long_words=False,
        break_on_hyphens=False,
    )


def cite(text: str, citations: Mapping[str, str]) -> str:
    """Each commit `citations` knows, cited as it says (`commit <id> ("<subject>")`)."""

    def replaced(found: re.Match[str]) -> str:
        return citations.get(found["id"][:7], found[0])

    return re.sub(r"(?:\bcommit )?\b(?P<id>[0-9a-f]{7,40})\b", replaced, text)


@functools.cache
def references() -> Matcher:
    """kernel_style.toml's `references` patterns: the notes files and places in them."""
    matcher = Matcher(english().vocab)
    matcher.add("reference", REFERENCES["patterns"] + REFERENCES["in_messages"])
    return matcher


def without_references(prose: str) -> str:
    """Prose without a parenthesis that only points into the notes files, which git does not
    track: "rank the same on every machine (section 12 item 16)." is "rank the same on every
    machine." A place named anywhere else is left for the Banned rule to find."""
    doc = english()(prose)
    covered = {i for _, start, end in references()(doc) for i in range(start, end)}
    filler = set(REFERENCES["filler"])
    dropped: set[int] = set()
    opened: int | None = None
    for token in doc:
        if token.text == "(":
            opened = token.i
        elif token.text == ")" and opened is not None:
            inside = doc[opened + 1 : token.i]
            if any(each.i in covered for each in inside) and all(
                each.i in covered or each.is_punct or each.like_num or each.lower_ in filler
                for each in inside
            ):
                dropped.update(range(opened, token.i + 1))
            opened = None
    if not dropped:
        return prose
    kept = [token for token in doc if token.i not in dropped]
    out = []
    for token, after in zip(kept, [*kept[1:], None], strict=True):
        # "machine (section 12)." is "machine.": no blank is left before the stop.
        tight = token.i + 1 in dropped and (after is None or (after.is_punct and after.text != "("))
        out.append(token.text + ("" if tight else token.whitespace_))
    return "".join(out)


def body_in_style(body: str, citations: Mapping[str, str] = {}) -> str:
    """A body rewrapped at the width kernel_style.toml gives, its prose put in the imperative
    where it tells what the change does, without a parenthesis that only points into the
    notes files, and other commits cited by id and subject."""
    paragraphs = []
    for paragraph in pieces(body):
        out = []
        for kind, text in paragraph:
            if kind != "code":
                text = cite(in_style(without_references(text)), citations)
            out.append(wrapped(kind, text))
        paragraphs.append("\n".join(out))
    return "\n\n".join(paragraph for paragraph in paragraphs if paragraph)


def described(before: pygit2.Tree | None, after: pygit2.Tree, paths: Iterable[str]) -> list[str]:
    """What the docstrings of a change say of the Python it adds: for a new module its own,
    and for each new class or function its first sentence, as "<name>: <sentence>" (a private
    one's without its name). `before` and `after` are the trees on either side of it."""

    def tree(snapshot: pygit2.Tree | None, path: str) -> ast.Module | None:
        if snapshot is None or path not in snapshot:
            return None
        try:
            return ast.parse(snapshot[path].read_raw())
        except SyntaxError:
            return None

    def defined(module: ast.Module | None) -> dict[str, str]:
        found: dict[str, str] = {}
        if module is None:
            return found
        for node in ast.walk(module):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                found[node.name] = ast.get_docstring(node) or ""
        return found

    lines = []
    for path in paths:
        if not path.endswith(".py") or path.startswith("tests/"):
            continue
        old, new = tree(before, path), tree(after, path)
        if new is None:
            continue
        if old is None and (docstring := ast.get_docstring(new)):
            lines.append(f"{path}: {first_sentence(docstring)}")
            continue
        known = defined(old)
        for name, docstring in defined(new).items():
            if name not in known and docstring:
                said = first_sentence(docstring)
                lines.append(said if name.startswith("_") else f"{name}: {said}")
    return lines


@dataclass
class Draft:
    """A message put into the style, and what it leaves for a person to settle."""

    subject: str
    body: str
    problems: list[str] = field(default_factory=list)

    def __str__(self) -> str:
        return f"{self.subject}\n\n{self.body}\n" if self.body else f"{self.subject}\n"


def rewrite(
    message: str,
    changes: Mapping[str, int],
    *,
    adds: bool,
    notes: Iterable[str] = (),
    citations: Mapping[str, str] = {},
) -> Draft:
    """`message` (no trailers) put into the style, for a change of the lines `changes` gives.

    `adds` says the change adds files, so that a subject that is a noun phrase is what it
    adds. `notes` are lines to make a body of where the message has none (`described` gives
    them). `citations` cites commits the message names by their old ids.
    """
    title, _, body = message.strip("\n").partition("\n")
    problems: list[str] = []
    prefix = choose_prefix(changes)
    scope = set(re.split(r"[/_-]", prefix))
    head, colon, tail = title.partition(": ")
    summary, left = title, []
    if colon and is_topic(head):
        summary = tail
        scope |= words_of(head)
    summary, *more = summary.split("; ")
    left += more
    for reason in GRAMMAR["reasons"]:
        summary, found, why = summary.partition(reason)
        if found:
            left.insert(0, found.strip(" ,") + " " + why)
    if ": " in summary:
        summary, after = summary.split(": ", 1)
        left.insert(0, after)
    summary = summary.rstrip(".")
    noun_verb = GRAMMAR["noun_verbs"].get(prefix.split("/")[0]) or ("add" if adds else None)
    imperative = clause_in_imperative(summary, scope, noun_verb)
    if imperative is None:
        problems.append(f"no verb in {summary!r}: write the summary by hand")
        imperative = lower_first(summary)
    summary, cut = fit(imperative, SUBJECT_ROOM - len(prefix) - 2)
    left = cut + left
    if len(prefix) + 2 + len(summary) > SUBJECT_ROOM:
        problems.append(f"subject over {SUBJECT_ROOM} characters: shorten it by hand")
    notes = list(notes)
    body = body.strip("\n") or (
        notes[0] if len(notes) == 1 else "\n".join(f"- {note}" for note in notes)
    )
    if not body:
        problems.append("no body, and no docstring to make one of: write it by hand")
    known = words_of(body)
    for phrase in left:
        said = words_of(phrase)
        if len(said - known) > len(said) / 3:
            problems.append(f"the body does not say what the subject left out: {phrase!r}")
    return Draft(f"{prefix}: {summary}", body_in_style(body, citations), problems)


# Checks


class SubjectPrefix(rules.LineRule):
    """The subject is "<prefix>: <summary>"."""

    name = "kernel-subject-prefix"
    id = "UT1"
    target = rules.CommitMessageTitle

    def validate(self, line: str, _commit: object) -> list[rules.RuleViolation] | None:
        if SUBJECT.fullmatch(line):
            return None
        return [rules.RuleViolation(self.id, 'Title is not "<prefix>: <summary>"', line)]


class SubjectImperative(rules.LineRule):
    """The summary begins with a verb in the imperative, written in lower case."""

    name = "kernel-subject-imperative"
    id = "UT2"
    target = rules.CommitMessageTitle

    def validate(self, line: str, _commit: object) -> list[rules.RuleViolation] | None:
        found = SUBJECT.fullmatch(line)
        if found is None:
            return None
        summary = found["summary"]
        probe = leads_with_verb(summary)
        # "read", "set" and "put" are spelled alike in the past: only a word that is not its
        # own base form is in another tense.
        verb = probe[1] if probe is not None else None
        if verb is None or (verb.tag_ in NOT_IMPERATIVE and verb.lower_ != verb.lemma_.lower()):
            return [
                rules.RuleViolation(
                    self.id, "Summary does not begin with a verb in the imperative", summary
                )
            ]
        if summary[:1].isupper():
            return [rules.RuleViolation(self.id, "Summary does not begin in lower case", summary)]
        return None


class BodyLineLength(rules.BodyMaxLineLength):
    """gitlint's B1, but a Fixes: line is kept whole however long it is, as the kernel's
    checkpatch.pl keeps it, so that the subject it cites can be searched for."""

    name = "kernel-body-max-line-length"
    id = "UB1"

    def validate(self, line: str, _commit: GitCommit) -> list[rules.RuleViolation] | None:
        if FIXES.fullmatch(line):
            return None
        return super().validate(line, _commit)


@functools.cache
def banned() -> Matcher:
    """kernel_style.toml's `banned` patterns, each under the reason it gives."""
    matcher = Matcher(english().vocab)
    for ban in STYLE["banned"]:
        matcher.add(ban["reason"], [ban["pattern"]])
    matcher.add(REFERENCES["reason"], REFERENCES["patterns"] + REFERENCES["in_messages"])
    return matcher


class Banned(rules.CommitRule):
    """Nothing kernel_style.toml bans is said."""

    name = "kernel-banned-words"
    id = "UC1"

    def validate(self, commit: GitCommit) -> list[rules.RuleViolation]:
        message = commit.message
        doc = english()(" ".join([message.title, *message.body]))
        return [
            rules.RuleViolation(self.id, english().vocab.strings[reason], doc[start:end].text)
            for reason, start, end in banned()(doc)
        ]


def names_commit(repo: pygit2.Repository, word: str) -> bool:
    """Whether a word of hex digits is the start of a commit's id in the repository."""
    try:
        return isinstance(repo.revparse_single(word), pygit2.Commit)
    except (KeyError, ValueError, pygit2.GitError):
        return False


class Citation(rules.CommitRule):
    """Another commit is cited as commit <12 or more hex digits> ("<its subject>"), or in a
    Fixes: line the same way. A line that begins with Fixes: is always such a tag, since
    the tools that read a history take it for one."""

    name = "kernel-commit-citation"
    id = "UC2"

    def validate(self, commit: GitCommit) -> list[rules.RuleViolation]:
        body = " ".join(commit.message.body)
        problems = [
            rules.RuleViolation(
                self.id,
                'A line that begins Fixes: is a tag: Fixes: <12 hex digits> ("<subject>")',
                line,
            )
            for line in commit.message.body
            if line.startswith("Fixes:") and not FIXES.fullmatch(line)
        ]
        for found in COMMIT_ID.finditer(body):
            word = found[0]
            if not (re.search("[a-f]", word) and re.search("[0-9]", word)):
                continue
            repo = getattr(commit.context, "repo", None)
            if repo is not None and not names_commit(repo, word):
                continue  # a number such as 7fffffffffffffff: no commit has that id
            before, after = body[: found.start()], body[found.end() :]
            if (
                len(word) < 12
                or not re.search(r"(?:\bcommit|Fixes:) $", before)
                or not after.startswith(' ("')
            ):
                problems.append(
                    rules.RuleViolation(
                        self.id, 'Cite a commit as commit <12 hex digits> ("<subject>")', word
                    )
                )
        return problems


def linter() -> GitLinter:
    config = LintConfig()
    config.set_rule_option("title-max-length", "line-length", SUBJECT_ROOM)
    config.ignore = [rules.BodyMaxLineLength.id]  # BodyLineLength checks the body instead
    for rule in (SubjectPrefix, SubjectImperative, BodyLineLength, Banned, Citation):
        config.rules.add_rule(rule, rule.id)
    config.set_rule_option(BodyLineLength.id, "line-length", BODY_WIDTH)
    return GitLinter(config)


class Context(GitContext):
    """gitlint's view of a repository, answered from pygit2, so that linting starts no git
    process (gitlint's own asks `git config` for the comment character)."""

    def __init__(self, repo: pygit2.Repository | None = None) -> None:
        super().__init__(repo.workdir if repo is not None else None)
        self.repo = repo

    @property
    def commentchar(self) -> str:
        if self.repo is not None and "core.commentChar" in self.repo.config:
            return self.repo.config["core.commentChar"] or "#"
        return "#"


def problems_of(message: str, repo: pygit2.Repository | None = None, **about: str) -> list[str]:
    """What the checks find wrong with one message, a line each. `about` is what gitlint's
    GitCommit is told of the commit besides (sha, author_name, author_email)."""
    context = Context(repo)
    commit = GitCommit(context, GitCommitMessage.from_full_message(context, message), **about)
    return [
        f"{violation.line_nr or '-'}: {violation.rule_id} {violation.message}"
        + (f': "{violation.content}"' if violation.content else "")
        for violation in linter().lint(commit)
    ]


# The command


def diff_of(commit: pygit2.Commit) -> pygit2.Diff:
    """What a commit changes against its first parent, or against nothing if it has none."""
    if commit.parents:
        return commit.parents[0].tree.diff_to_tree(commit.tree)
    return commit.tree.diff_to_tree(swap=True)


def changes(diff: pygit2.Diff) -> tuple[dict[str, int], list[str]]:
    """The lines a diff adds and removes in each path (one for a binary file), and the paths
    it adds. Renames are not looked for: a moved file is one path removed and one added."""
    lines: dict[str, int] = {}
    added: list[str] = []
    for delta, patch in zip(diff.deltas, diff, strict=True):
        if patch is None or patch.delta.is_binary:  # no lines to count; git's numstat says "-"
            lines[delta.new_file.path] = 1
        else:
            _, plus, minus = patch.line_stats
            lines[delta.new_file.path] = plus + minus
        if delta.status == DeltaStatus.ADDED:
            added.append(delta.new_file.path)
    return lines, added


def commits_in(repo: pygit2.Repository, revisions: str) -> Iterator[pygit2.Commit]:
    """The commit `revisions` names, or each commit of the range A..B it names, newest first."""
    spec = repo.revparse(revisions)
    if spec.flags & RevSpecFlag.MERGE_BASE:
        raise ValueError(f"{revisions}: give a range as A..B, not A...B")
    if spec.to_object is None:
        yield spec.from_object.peel(pygit2.Commit)
        return
    walker = repo.walk(spec.to_object.id, SortMode.TOPOLOGICAL)
    walker.hide(spec.from_object.id)
    yield from walker


def split_trailers(message: str) -> tuple[str, str]:
    """A message without its trailers ("Co-Authored-By: ..."), and the trailers: its last
    paragraph, if each line of it is one. The paragraph is taken as written, because pygit2
    reads trailers only into a dict, which keeps one line of each key."""
    text = message.rstrip("\n")
    rest, _, last = text.rpartition("\n\n")

    def trailer(line: str) -> bool:
        key, colon, _ = line.partition(": ")
        return bool(colon) and key.replace("-", "").isalnum()

    if rest and all(trailer(line) for line in last.splitlines()):
        return rest, last
    return text, ""


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    commands = parser.add_subparsers(dest="command", required=True)
    lint = commands.add_parser("lint", help="check commits or one message")
    lint.add_argument(
        "revisions", nargs="?", default="HEAD", help="a commit, or a range A..B (default HEAD)"
    )
    lint.add_argument("--message", type=Path, help="check this message file instead")
    fix = commands.add_parser("fix", help="print a draft message put into the style")
    fix.add_argument("file", type=Path, help="the draft, as git writes COMMIT_EDITMSG")
    fix.add_argument("--commit", help="take the change from this commit (default: what is staged)")
    args = parser.parse_args()
    repo = pygit2.Repository(Path.cwd())

    if args.command == "fix":
        if args.commit:
            diff = diff_of(repo.revparse_single(args.commit).peel(pygit2.Commit))
        else:
            diff = repo.index.diff_to_tree(repo.head.peel(pygit2.Tree))
        lines, added = changes(diff)
        text = GitCommitMessage.from_full_message(Context(repo), args.file.read_text()).full
        message, trailers = split_trailers(text)
        draft = rewrite(message, lines, adds=any(not path.startswith("tests/") for path in added))
        print(draft, end="")
        if trailers:
            print(f"\n{trailers}")
        for problem in draft.problems + problems_of(str(draft), repo):
            print(f"kernel_style: {problem}", file=sys.stderr)
        return 1 if draft.problems else 0

    if args.message:
        found = problems_of(args.message.read_text(), repo)
        for problem in found:
            print(problem)
        return 1 if found else 0
    checked = 0
    bad = 0
    for commit in commits_in(repo, args.revisions):
        about = {
            "sha": str(commit.id),
            "author_name": commit.author.name,
            "author_email": commit.author.email,
        }
        found = problems_of(commit.message, repo, **about)
        for problem in found:
            print(f"{str(commit.id)[:12]} {problem}")
        checked += 1
        bad += bool(found)
    print(f"{checked} commits checked, {bad} with problems")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
