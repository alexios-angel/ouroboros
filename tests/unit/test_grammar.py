"""The grammar pieces every lark grammar here may import."""

import pytest
from lark import Token

from ouroboros.core.grammar import Grammar, Words, abbreviated, compiled

CASES = [
    ("NAME", "_a1", True),
    ("NAME", "a$b", False),
    ("DOLLAR_NAME", "$a1", True),
    ("NUMBER", "-12", True),
    ("NUMBER", "+12", False),
    ("SINGLE_QUOTED", "'a\\'b'", True),
    ("DOUBLE_QUOTED", '"a\\"b"', True),
    ("DOUBLE_QUOTED", '"a\nb"', False),
    ("OPEN_QUOTED", '"a b', True),
    ("CARET_ESCAPED", "^&", True),
    ("ANY_COMMENT", "/* a\nb */", True),
    ("ANY_COMMENT", "# a", True),
    ("BLANK", " \t\r", True),
    ("BLANK", "\n", False),
]


@pytest.mark.parametrize(("terminal", "text", "whole"), CASES)
def test_a_shared_terminal_takes_what_it_says(terminal: str, text: str, whole: bool) -> None:
    lexer = compiled(f"start: {terminal}\n%import ouro.{terminal}", parser=None, lexer="basic")
    try:
        tokens = list(lexer.lex(text))
    except Exception:
        tokens = []
    assert ([str(one) for one in tokens] == [text]) is whole


def test_a_piece_may_be_taken_under_another_name() -> None:
    parser = compiled("start: WORD+\n%import ouro.NAME -> WORD\n%import ouro.BLANK\n%ignore BLANK")
    assert [one.type for one in parser.parse("ab  c_d").children] == ["WORD", "WORD"]


def test_a_grammar_over_words_tells_a_keyword_from_a_word_by_where_it_stands() -> None:
    grammar = Words(
        """
        start: _ADD WORD* -> add
            | WORD* -> other
        _ADD.2: "add"i Z
        """
    )
    made = grammar.read(["ADD", "a b", "", "add"])
    assert (made.data, [str(one) for one in made.children]) == ("add", ["a b", "", "add"])
    assert grammar.read(["x", "add"]).data == "other"
    assert grammar.read(["adder"]).data == "other"
    assert grammar.read([]).children == []


def test_a_grammar_is_built_when_it_first_reads() -> None:
    grammar = Grammar("start: NAME\n%import ouro.NAME")
    assert "parser" not in vars(grammar)
    assert grammar.parse("a1").children == ["a1"]
    assert "parser" in vars(grammar)


def test_a_token_is_changed_even_when_its_terminal_has_keywords() -> None:
    """lark's own lexer callbacks lose the one for `NAME` here, where `if` is one of the
    words `NAME` takes and `NAME` is not the last terminal named."""

    def upper(token: Token) -> Token:
        return token.update(value=token.upper())

    text = 'start: (_IF | NAME | OTHER)+\n_IF: "if"\nNAME: /[a-z]+/\nOTHER: /[0-9]+[a-z]/\n'
    parser = compiled(text + '%ignore " "', lexer_callbacks={"NAME": upper, "OTHER": upper})
    assert parser.parse("if ab 1x cd").children == ["AB", "1X", "CD"]


def test_a_keyword_may_be_cut_short_and_a_word_may_be_passed_over() -> None:
    assert abbreviated("file", 2) == '"fi"i ("l"i ("e"i)?)?'
    grammar = Words(
        rf"""
        start: (told | _WORD)*
        ?told: _FILE WORD -> file | VALUE -> value | _NAME WORD -> name
        _FILE.2: {abbreviated("file", 2)} Z
        VALUE.2: "v="i /[^\x00]/* Z
        _NAME.2: "name="i
        """,
        whole=["VALUE"],
    )
    made = grammar.read(["FI", "a.txt", "skipped", "fil", "b", "v=1", "name=x", "f"])
    assert [(one.data, str(one.children[0])) for one in made.children] == [
        ("file", "a.txt"), ("file", "b"), ("value", "v=1"), ("name", "x"),
    ]  # fmt: skip
