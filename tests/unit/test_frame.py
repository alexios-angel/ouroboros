"""Which bytes of the stack frame are one object."""

from ouroboros.passes.frame import joined, with_starts


def test_a_long_object_that_starts_at_no_word_is_the_inside_of_the_one_before() -> None:
    assert joined(with_starts({-40: -39, -39: -8}, 8)) == [(-40, 32)]
    # One at a word's start, one too short to be placed at one, and one after no object.
    for apart in ({-40: -32, -32: -8}, {-24: -23, -23: -8}, {-39: -8}):
        assert with_starts(apart, 8) == [(start, stop - start) for start, stop in apart.items()]
    # What starts where none may reach is one byte.
    assert with_starts({16: 16}, 8) == [(16, 1)]
