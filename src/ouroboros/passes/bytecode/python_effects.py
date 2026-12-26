"""How many values each instruction of Python 3.14's bytecode takes off the stack and puts on it."""

from __future__ import annotations

# What Python's values are called where a type is wanted: it has one kind.
PYTHON = "object"
# Python instructions that push or pop nothing.
PY_NOTHING = (
    "RESUME", "NOP", "NOT_TAKEN", "CACHE", "COPY_FREE_VARS", "MAKE_CELL", "SETUP_ANNOTATIONS",
    "JUMP_FORWARD", "JUMP_BACKWARD", "JUMP_BACKWARD_NO_INTERRUPT", "EXTENDED_ARG",
    "DELETE_FAST", "DELETE_NAME", "DELETE_GLOBAL", "DELETE_DEREF", "",
)  # fmt: skip
# How many values each of the others takes and gives, where its argument does not matter.
PY_FIXED = {
    "LOAD_CONST": (0, 1), "LOAD_SMALL_INT": (0, 1), "LOAD_FAST": (0, 1),
    "LOAD_FAST_BORROW": (0, 1), "LOAD_FAST_CHECK": (0, 1), "LOAD_FAST_AND_CLEAR": (0, 1),
    "LOAD_NAME": (0, 1), "LOAD_DEREF": (0, 1), "LOAD_LOCALS": (0, 1),
    "LOAD_BUILD_CLASS": (0, 1), "PUSH_NULL": (0, 1), "LOAD_COMMON_CONSTANT": (0, 1),
    "RETURN_GENERATOR": (0, 1), "LOAD_FAST_LOAD_FAST": (0, 2),
    "LOAD_FAST_BORROW_LOAD_FAST_BORROW": (0, 2),
    "LOAD_FROM_DICT_OR_DEREF": (1, 1), "LOAD_FROM_DICT_OR_GLOBALS": (1, 1),
    "STORE_FAST": (1, 0), "STORE_NAME": (1, 0), "STORE_GLOBAL": (1, 0), "STORE_DEREF": (1, 0),
    "POP_TOP": (1, 0), "POP_ITER": (1, 0), "END_FOR": (1, 0), "DELETE_ATTR": (1, 0),
    "STORE_FAST_STORE_FAST": (2, 0), "STORE_FAST_LOAD_FAST": (1, 1), "STORE_ATTR": (2, 0),
    "STORE_SUBSCR": (3, 0), "DELETE_SUBSCR": (2, 0), "STORE_SLICE": (4, 0),
    "BINARY_SLICE": (3, 1), "BINARY_OP": (2, 1), "COMPARE_OP": (2, 1), "CONTAINS_OP": (2, 1),
    "IS_OP": (2, 1), "UNARY_NEGATIVE": (1, 1), "UNARY_NOT": (1, 1), "UNARY_INVERT": (1, 1),
    "TO_BOOL": (1, 1), "GET_ITER": (1, 1), "GET_YIELD_FROM_ITER": (1, 1),
    "GET_AWAITABLE": (1, 1), "CONVERT_VALUE": (1, 1), "FORMAT_SIMPLE": (1, 1),
    "FORMAT_WITH_SPEC": (2, 1), "CALL_INTRINSIC_1": (1, 1), "CALL_INTRINSIC_2": (2, 1),
    "CALL_FUNCTION_EX": (4, 1), "MAKE_FUNCTION": (1, 1), "SET_FUNCTION_ATTRIBUTE": (2, 1),
    "IMPORT_NAME": (2, 1), "RETURN_VALUE": (1, 0), "YIELD_VALUE": (1, 1),
    "POP_JUMP_IF_FALSE": (1, 0), "POP_JUMP_IF_TRUE": (1, 0), "POP_JUMP_IF_NONE": (1, 0),
    "POP_JUMP_IF_NOT_NONE": (1, 0), "RERAISE": (1, 0),
    # These give back what they took as well as something new: the iterator
    # and its next value, the module and one name from it, a thing and its length.
    "FOR_ITER": (1, 2), "IMPORT_FROM": (1, 2), "GET_LEN": (1, 2),
    "SEND": (2, 2), "END_SEND": (2, 1), "CLEANUP_THROW": (3, 2),
}  # fmt: skip
# Instructions that add to a collection lying deeper on the stack. One that
# reaches just below itself takes the collection and gives the larger one.
PY_GROWS = ("LIST_EXTEND", "SET_UPDATE", "DICT_UPDATE", "DICT_MERGE")


def python_effect(mnemonic: str, argument: str) -> tuple[int, int]:
    """How many values an instruction of Python 3.14 takes off the stack and puts on it."""
    if mnemonic in PY_NOTHING:
        return 0, 0
    if mnemonic in PY_FIXED:
        return PY_FIXED[mnemonic]
    extra = int(argument.endswith(("+ NULL", "+ NULL|self")))
    if mnemonic in ("LOAD_GLOBAL", "LOAD_ATTR", "LOAD_SUPER_ATTR"):
        return {"LOAD_GLOBAL": 0, "LOAD_ATTR": 1, "LOAD_SUPER_ATTR": 3}[mnemonic], 1 + extra
    if not argument.isdecimal():
        raise LookupError("not an instruction that Python's table has")
    number = int(argument)
    match mnemonic:
        case "BUILD_LIST" | "BUILD_TUPLE" | "BUILD_SET" | "BUILD_STRING" | "BUILD_SLICE":
            return number, 1
        case "BUILD_MAP":
            return 2 * number, 1
        case "CALL" | "CALL_KW":
            return number + 2 + int(mnemonic == "CALL_KW"), 1
        case "UNPACK_SEQUENCE":
            return 1, number
        case "UNPACK_EX":
            return 1, (number & 0xFF) + (number >> 8) + 1
        case "RAISE_VARARGS":
            return number, 0
        case _ if mnemonic in PY_GROWS and number == 1:
            return 2, 1
    raise LookupError("not an instruction that Python's table has")
