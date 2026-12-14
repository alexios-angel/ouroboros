"""The grammar pieces every lark grammar here may import."""

import pytest

from ouroboros.core.grammar import Grammar, Words, compiled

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
