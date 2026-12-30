"""The handles of `ouroboros.ir`: a function looked at and changed from Python."""

import pytest
from tools.ir_stub import STUB, stub

from ouroboros import ir
from ouroboros.ir.handles import CLASS_OF

SPACES = ("const", "unique", "ram", "register")
# r = (x ^ x) + (x & 0xff), stored at y
TEXT = """
func.func @f() {
  %x = "pcode.input"() <{varnode = #pcode.varnode<"register", 0, 4>}> : () -> i32
  %y = "pcode.input"() <{varnode = #pcode.varnode<"register", 8, 8>}> : () -> i64
  %m = "pcode.const"() <{value = 255 : i32}> : () -> i32
  %a = "pcode.int_xor"(%x, %x) : (i32, i32) -> i32
  %b = "pcode.int_and"(%x, %m) : (i32, i32) -> i32
  %r = "pcode.int_add"(%a, %b) : (i32, i32) -> i32
  "pcode.store"(%y, %r) : (i64, i32) -> ()
  "pcode.return"() : () -> ()
}
"""
LOOP = """
func.func @f() {
  %n = "pcode.input"() <{varnode = #pcode.varnode<"register", 0, 4>}> : () -> i32
  cf.br ^turn(%n : i32)
^turn(%i: i32):
  %one = "pcode.const"() <{value = 1 : i32}> : () -> i32
  %next = "pcode.int_sub"(%i, %one) : (i32, i32) -> i32
  %more = "pcode.int_notequal"(%next, %one) : (i32, i32) -> i8
  %go = "pcode.bool"(%more) : (i8) -> i1
  cf.cond_br %go, ^turn(%next : i32), ^out
^out:
  "pcode.return"() : () -> ()
}
"""


@pytest.fixture
def function() -> ir.Function:
    return ir.Function.read(TEXT, SPACES)


def only(function: ir.Function, what: type[ir.Operation]) -> ir.Operation:
    (found,) = function.find(what)
    return found


def test_a_pass_is_written_with_match(function: ir.Function) -> None:
    for op in function.walk():
        match op:
            case ir.Xor(a, b) if a.same_as(b):
                op.replace_with(ir.Const(0, bits=op.bits))
            case ir.And(ir.Input() as whole, ir.Const(0xFF)):
                low = ir.SubPiece(whole, ir.Const(0, bits=32), bits=8)
                op.replace_with(ir.ZExt(low, bits=32))
    function.check()
    match only(function, ir.Store):
        case ir.Store(ir.Input(at), ir.Add(ir.Const(0), ir.ZExt(ir.SubPiece(x, ir.Const(0))))):
            assert (at, x.varnode) == (ir.Place(3, 8, 8), ir.Place(3, 0, 4))
        case other:
            pytest.fail(f"{other}: {function}")
    assert not list(function.find(ir.Xor)) and not list(function.find("pcode.int_and"))


def test_one_operation_is_one_object(function: ir.Function) -> None:
    add = only(function, ir.Add)
    assert add is only(function, ir.Add) and add.left is only(function, ir.Xor)
    assert add.left.left is add.right.left
    assert {*add.operands} == {only(function, ir.Xor), only(function, ir.And)}
    assert add.left.readers == (add,)
    assert add.left.left.readers == (add.right, add.left, add.left)
    new = add.insert_after(ir.Not(add))
    assert new is only(function, ir.Not) and new.input is add


def test_what_was_removed_says_so(function: ir.Function) -> None:
    add, xor = only(function, ir.Add), only(function, ir.Xor)
    with pytest.raises(ir.IrError, match="read"):
        xor.remove()
    assert xor.is_there
    xor.replace_with(xor.left)
    assert not xor.is_there and "removed" in repr(xor)
    asked = [
        lambda: xor.operands,
        lambda: xor.left,
        lambda: xor.bits,
        lambda: xor.block,
        lambda: xor.readers,
        lambda: xor.same_as(add),
        lambda: xor.remove(),
        lambda: xor.replace_with(add),
        lambda: xor.insert_before(ir.Const(0, bits=8)),
        lambda: add.set_operand(0, xor),
        lambda: add.insert_before(ir.Not(xor, bits=32)),
    ]
    for ask in asked:
        with pytest.raises(ir.RemovedError, match=r"pcode\.int_xor"):
            ask()
    function.check()


def test_a_function_may_be_changed_while_it_is_walked(function: ir.Function) -> None:
    met = []
    for op in function.walk():
        met.append(op.name)
        if isinstance(op, ir.Xor):
            later = only(function, ir.And)
            only(function, ir.Add).set_operand(1, op.left)
            later.remove()
            op.insert_after(ir.Undef(bits=8))
    assert "pcode.int_and" not in met and "pcode.undef" not in met
    assert met[-3:] == ["pcode.int_add", "pcode.store", "pcode.return"]
    function.check()


def test_a_refused_change_leaves_the_function_as_it_was(function: ir.Function) -> None:
    before = str(function)
    add, store = only(function, ir.Add), only(function, ir.Store)
    fresh = ir.Const(3, bits=64)
    with pytest.raises(ir.IrError):
        add.insert_before(ir.Sub(add.left, fresh, bits=32))
    with pytest.raises(ir.IrError):
        add.insert_before(ir.Not(add))  # read before it is made
    with pytest.raises(ir.IrError):
        store.replace_with(add)
    with pytest.raises(ir.IrError):
        add.set_operand(2, add.left)
    assert str(function) == before
    # What was not put in can still be.
    assert store.insert_before(fresh).is_there


def test_blocks_and_what_they_are_handed() -> None:
    function = ir.Function.read(LOOP, SPACES)
    first, turn, out = function.blocks
    (i,) = turn.arguments
    assert isinstance(i, ir.Argument) and i.block is turn and i.index == 0 and i.bits == 32
    branch = turn.operations[-1]
    assert isinstance(branch, ir.CfCondBranch) and branch.successors == (turn, out)
    assert branch.handed == (only(function, ir.Sub),)
    assert only(function, ir.Sub).left is i and first.operations[-1].successors == (turn,)
    new = out.append(ir.CallOther([i], userop="hint", bits=()))
    assert out.operations[0] is new and new.inputs == (i,) and new.block is out
    function.check()


def test_the_check_finds_a_value_read_where_it_is_not_made() -> None:
    function = ir.Function.read(LOOP, SPACES)
    function.check()
    branch = function.blocks[0].operations[-1]
    with pytest.raises(ir.IrError):
        branch.set_operand(0, only(function, ir.Sub))
        function.check()


def test_text_is_read_back(function: ir.Function) -> None:
    again = ir.Function.read(str(function), SPACES)
    assert str(again) == str(function)
    with pytest.raises(ir.IrError, match="line 2"):
        ir.Function.read("func.func @f() {\n  %x = 3\n}", SPACES)


def test_new_operations_are_told_how_wide_they_are(function: ir.Function) -> None:
    x = only(function, ir.Xor)
    assert ir.Not(x).bits == 32 and ir.Equal(x, x).bits == 8
    assert ir.Piece(x, x).bits == 64 and ir.Bool(ir.Equal(x, x)).bits == 1
    minus = x.insert_after(ir.Const(-1, bits=8))
    assert minus.value == 0xFF
    for much in (-129, 256):
        with pytest.raises(ir.IrError, match="fit"):
            x.insert_after(ir.Const(much, bits=8))
    wrong = [
        lambda: ir.ZExt(x),
        lambda: ir.Xor(x),
        lambda: ir.Xor(x, x, x),
        lambda: ir.Xor(x, x, left=x),
        lambda: ir.Xor(x, wrong=x),
        lambda: ir.Xor(x, 3),
        lambda: ir.Const(bits=8),
        lambda: ir.Operation(),
        lambda: ir.Open("pcode.int_xor", [x, x]),
    ]
    for make in wrong:
        with pytest.raises(TypeError):
            make()


def test_an_operation_no_table_has(function: ir.Function) -> None:
    add = only(function, ir.Add)
    # What it carries may be called as what every new operation is told: `bits`.
    carried = {"to_bits": 8, "bits": 16}
    new = ir.Open("mine.saturate", [add], {"does": "computes", **carried}, bits=32)
    match add.insert_after(new):
        case ir.Open("mine.saturate", (ir.Add(),)):
            assert new.properties == carried and new.bits == 32
        case _:
            pytest.fail(str(new))
    add.readers[-1].set_operand(1, new)
    assert "mine.saturate" in str(function)
    function.check()


def test_every_operation_has_a_class_of_its_own() -> None:
    assert len({kind.__name__ for kind in CLASS_OF.values()}) == len(CLASS_OF)
    own = {name for name in dir(ir.Operation) if not name.startswith("__")}
    for kind in CLASS_OF.values():
        assert kind.__doc__ and getattr(ir, kind.__name__) is kind
        assert own.isdisjoint(kind.__match_args__), kind
        assert len({*kind.__match_args__}) == len(kind.__match_args__), kind


def test_the_stub_is_what_the_table_gives() -> None:
    assert STUB.read_text(encoding="utf-8") == stub(), "run tools/ir_stub.py"
