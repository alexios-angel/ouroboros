# Java's own objects, as a Python script for Ghidra makes and reads them through JPype:
# arrays, primitive numbers, strings, boxed numbers, collections and exceptions, and the
# names PyGhidra gives a script.
# @runtime PyGhidra
#
# Run unchanged by Ghidra's PyGhidra (tools/golden/dump_objects.py) and by `ouro headless`
# (tests/unit/test_objects.py), on tests.support.equate_sample loaded raw at 0x10000, for each
# language of tests.support.OBJECT_LANGUAGES; what it prints is its golden under
# tests/corpus/golden/objects/. Ghidra gives it the names ruff does not know.
# They are written as Java's lists are used, not as ruff would have Python's.
# ruff: noqa: F821, RUF005, RUF015
import argparse
import builtins
import os
import sys

import java
import jpype
import jpype.imports
from ghidra.program.flatapi import FlatProgramAPI
from ghidra.program.model.address import AddressOutOfBoundsException
from ghidra.program.model.listing import Function, Program
from ghidra.program.model.mem import MemoryAccessException
from ghidra.program.model.symbol import SourceType
from java.lang import IllegalArgumentException, IllegalStateException, Integer, Long
from java.util import (
    ArrayList,
    Arrays,
    HashMap,
    HashSet,
    LinkedHashMap,
    LinkedHashSet,
    LinkedList,
    TreeMap,
    TreeSet,
)
from jpype import JArray, JByte, JChar, JClass, JException, JInt, JPackage, JString
from jpype.types import JBoolean, JDouble, JFloat, JLong, JShort


def show(*parts):
    print(" | ".join(str(part) for part in parts))


def tried(label, thunk):
    """What `thunk` gives, with its type, or the error it raises, by its type and words."""
    try:
        value = thunk()
    except Exception as error:
        show(label, "raised", type(error).__name__, error)
    else:
        show(label, type(value), value)


# The script itself.
parser = argparse.ArgumentParser()
parser.add_argument("rest", nargs="*")
show("arguments", parser.prog, parser.parse_args().rest)
show("folder", os.path.basename(sys.path[0]), __name__, os.path.basename(__file__))
show("this", this, __this__ is this, this.getScriptName(), scriptName)
show("set", set is builtins.set)
state = getState()
show("state", state.getCurrentProgram().getName(), state.getCurrentAddress())
show("location", currentLocation, currentSelection, currentHighlight)
show("headless", isRunningHeadless(), jpype.isJVMStarted())
tried("start again", jpype.startJVM)

# Arrays of bytes: made, filled from memory, written to it.
memory = currentProgram.getMemory()
block = memory.getBlocks()[0]
start = toAddr(0x10000)
made = JArray(JByte)(8)
show("byte array", type(made), len(made), made.length, list(made), repr(made))
show("shortcut", type(JByte[3]), len(JByte[3]))
tried("memory read", lambda: memory.getBytes(start, made))
show("filled", list(made), bytes(made).hex())
tried("memory read part", lambda: memory.getBytes(start.add(2), made, 4, 3))
show("filled part", list(made))
tried("block read", lambda: block.getBytes(block.getStart(), made))
tried("block read end", lambda: block.getBytes(block.getEnd(), made))
show("filled end", list(made))
tried("block read outside", lambda: block.getBytes(toAddr(0x20000), made))
tried("memory read outside", lambda: memory.getBytes(toAddr(0x20000), made))
tried("read past array", lambda: block.getBytes(start, made, 6, 4))
show("element", made[0], made[-1], type(made[0]))
tried("element past", lambda: made[8])
for value in (-128, 127, 128, -129, 255, 1.5, "a"):
    tried(f"set {value!r}", lambda value=value: made.__setitem__(0, value))
show("after sets", list(made))
show("slice", type(made[1:3]), list(made[1:3]), list(made[::3]))
made[2:4] = (5, 6)
show("slice set", list(made))
tried("slice of other length", lambda: made.__setitem__(slice(0, 4), (1,)))
show("in", 5 in made, 99 in made)
show("equal", made == made, made == JArray(JByte)(list(made)), made == list(made))
show("from bytes", list(JArray(JByte)(b"\xff\x01Hi")), str(JArray(JByte)(b"Hi")))
tried("from too big", lambda: JArray(JByte)([200]))
show("truth", bool(made), bool(JArray(JByte)(0)))
tried("put", lambda: block.putBytes(start.add(0x20), b"Hi"))
show("after put", list(getBytes(start.add(0x20), 2)))
setBytes(start.add(0x22), JArray(JByte)([1, -1]))
show("after set", list(getBytes(start.add(0x22), 2)), type(getBytes(start, 2)))

# Arrays of other things.
ints = JArray(JInt)([1, 2, 3])
show("ints", type(ints), ints, repr(ints), ints[0] + 1, type(ints[0]))
tried("int too big", lambda: ints.__setitem__(0, 1 << 31))
show("others", JArray(JLong)([1 << 40]), JShort[2], JArray(JDouble)([1.5, 2]))
names = JArray(JString)(["a", "b"])
show("strings", type(names), names, names[0], JArray(JString)(2))
show("two deep", type(JArray(JInt, 2)(2)), JArray(JInt, 2)(2))
show("objects", JArray(java.lang.Object)([1, "a"]))

# Primitive numbers.
for maker, value in ((JByte, 200), (JShort, 1 << 15), (JInt, 1 << 31), (JLong, 1 << 63)):
    tried(f"{maker.__name__}({value})", lambda maker=maker, value=value: maker(value))
tried("JInt(2.5)", lambda: JInt(2.5))
tried("JInt('5')", lambda: JInt("5"))
tried("JDouble", lambda: JDouble(1.5))
tried("JFloat", lambda: JFloat(1.1))
tried("JBoolean", lambda: JBoolean(1))
tried("JChar", lambda: JChar("A"))
tried("JChar(66)", lambda: JChar(66))
show("as int", isinstance(JInt(5), int), JInt(5) + 1, type(JInt(5) + 1), JInt(5) == 5)

# Strings and boxed numbers.
text = JString("abc")
show("string", type(text), text, repr(text), text == "abc", len(text), text + "d")
show("string methods", text.length(), text.toUpperCase(), text[0], type(text[0]))
show("Integer", Integer.valueOf(5), Integer.valueOf(5) + 1, Integer.MAX_VALUE)
show("Integer text", Integer.toHexString(-1), Integer.parseInt("12"), Integer.parseInt("-ff", 16))
tried("parseInt", lambda: Integer.parseInt("zz"))
tried("parseInt radix", lambda: Integer.parseInt("zz", 16))
tried("parseInt wide", lambda: Integer.parseInt("2147483648"))
show("Long", Long.toHexString(255), Long.toHexString(-1), Long.parseLong("2147483648"))

# Lists.
numbers = LinkedList([1, 2, 3])
show("linked", numbers.__class__, numbers, numbers[0], numbers[-1], numbers[0:2])
show("linked walk", [one * 2 for one in numbers], len(numbers), 2 in numbers, 9 in numbers)
tried("linked past", lambda: numbers[5])
show("mixed", ArrayList([1, "a", 2.5, True, None]), repr(ArrayList([0.001, 1e7, 1e-5])))
items = ArrayList()
show("add", items.add("x"), items.append("y"), items.extend(["z", "w"]), items)
show("pop", items.pop(), items.pop(0), items)
del items[0]
show("del", items, items.index("z"), items.index("q"), items.size(), items.isEmpty())
tried("remove missing", lambda: items.remove("q"))
tried("past", lambda: items[3])
show("compare", ArrayList(["a"]) == ["a"], ArrayList(["a"]) == ArrayList(["a"]))
show("compare kinds", ArrayList(["a"]) == LinkedList(["a"]))
show("plus", ArrayList(["a"]) + ["b"], sorted(ArrayList(["b", "a"])))
show("reversed", list(reversed(ArrayList(["a", "b"]))), sum(ArrayList([1, 2, 3])))
show("hash", hash(ArrayList(["a"])), bool(ArrayList()), bool(ArrayList(["a"])))

# Maps and sets, in the order Java keeps them.
fruit = HashMap()
for key in ("banana", "apple", "cherry", "date", "elderberry", "fig", "grape"):
    fruit.put(key, len(key))
show("map", fruit, list(fruit), fruit.keys())
show("map views", fruit.values(), fruit.keySet(), fruit.entrySet())
show("map get", fruit.get("fig"), fruit["fig"], fruit.get("nope"), "fig" in fruit, len(fruit))
tried("map missing", lambda: fruit["nope"])
show("map items", [f"{key}:{value}" for key, value in fruit.items()])
show("map put", fruit.put("fig", 4), fruit.put("kiwi", 4), fruit.remove("kiwi"))
show("map remove again", fruit.remove("kiwi"))
del fruit["nope"]
show("map dict", dict(fruit))
by_number = HashMap()
for key in (100, 5, 17, 33, 1, 64, 1000, -3):
    by_number.put(key, str(key))
show("map numbers", by_number)
grown = HashMap()
for key in range(30):
    grown.put(f"k{key}", key)
show("map grown", list(grown))
show("map twelve", list(HashMap({f"s{key}": key for key in range(12)})))
show("set", HashSet(["banana", "apple", "cherry"]), HashSet([100, 5, 17, 33]))
show("set twelve", HashSet([f"s{key}" for key in range(12)]))
show("tree", TreeMap({"b": 1, "a": 2}), LinkedHashMap({"b": 1, "a": 2}))

# Exceptions.
try:
    memory.getByte(toAddr(1))
except JException as error:
    show("caught", type(error), type(error).__name__, error, repr(error))
    show("caught words", error.getMessage(), error.message(), error.toString())
    show("caught class", error.getClass().getName(), isinstance(error, java.lang.Exception))
    show("caught kinds", isinstance(error, MemoryAccessException), isinstance(error, Exception))
try:
    raise IllegalStateException("from python")
except java.lang.RuntimeException as error:
    show("raised", error, repr(error), error.getMessage())
try:
    raise IllegalArgumentException()
except JException as error:
    show("raised empty", error, repr(error), error.getMessage())
show("kinds", issubclass(IllegalArgumentException, java.lang.RuntimeException))
show("kinds checked", issubclass(MemoryAccessException, java.lang.RuntimeException))

# Classes, and the beans of Ghidra's objects.
show("class", JClass("ghidra.program.model.listing.Function"), Function.__name__)
show("class object", Function.class_, Function.class_.getName(), Function.class_.getSimpleName())
tried("no class", lambda: JClass("no.such.Thing"))
show("package", JPackage("ghidra").program.model.listing.Function)
show("program", isinstance(currentProgram, Program), currentProgram, repr(currentProgram))
show("program class", currentProgram.getClass().getName(), memory.getClass().getName())
show("block class", block.getClass().getName(), start.getClass().getName())
manager = currentProgram.getFunctionManager()
show("manager class", manager.getClass().getName())
show("table class", currentProgram.getSymbolTable().getClass().getName())
show("beans", currentProgram.name, [one.name for one in currentProgram.memory.blocks])
show("more beans", currentProgram.getGlobalNamespace().global_, block.start, repr(block))
function = createFunction(start, "java_function")
show("function", function, repr(function), function.getClass().getName())
function.comment = "set as a bean"
show("bean set", function.getComment(), manager.functionCount)

# Ghidra's flat interface, made by the script.
flat = FlatProgramAPI(currentProgram)
show("flat", FlatProgramAPI.MAX_REFERENCES_TO, flat.getCurrentProgram().getName())
show("flat more", flat.toAddr(0x10004), flat.currentProgram == currentProgram)

# More of Java's classes, each way a script may use them.
hello = JString("Hello")
show("string more", hello.charAt(1), hello.isEmpty(), hello.equals("Hello"), hello.toLowerCase())
show("string tests", hello.startsWith("He"), hello.endsWith("lo"), hello.contains("ll"))
show("string find", hello.indexOf("l"), hello.indexOf("z"), hello.hashCode(), JString("").isEmpty())
show("string parts", hello.substring(1), hello.substring(1, 3), hello.equals("hello"))
tried("string slice", lambda: hello[1:3])
show(
    "boxed", Integer.valueOf("42"), Integer.valueOf("-ff", 16), Long.valueOf("7"), Integer.MIN_VALUE
)
show("boxed text", Integer.toOctalString(8), Integer.toBinaryString(5), Long.toOctalString(-1))
show("boxed hash", Integer.valueOf(7).hashCode(), Long.valueOf(1 << 40).hashCode())
for text_in, radix in (("8", 8), ("+5", 10), ("-", 10), ("", 10), ("-80000000", 16)):
    tried(
        f"parse {text_in!r} {radix}",
        lambda text_in=text_in, radix=radix: Integer.parseInt(text_in, radix),
    )
tried("parseLong wide", lambda: Long.parseLong("9223372036854775808"))
doubles = JArray(JDouble)(2)
tried("double from text", lambda: doubles.__setitem__(0, "a"))
show("other arrays", JArray(JBoolean)([1, 0]), JArray(JBoolean)(2), doubles)
counted = JArray(JInt)([1, 2, 3])
show("int array more", counted.length, list(counted.clone()), counted.clone() == counted)
show(
    "int array part", list(counted[1:]), type(counted[1:]), counted == counted, counted == [1, 2, 3]
)
counted[0:2] = [7, 8]
show("int slice set", list(counted))
tried("int past", lambda: counted[5])
tried("int slice other length", lambda: counted.__setitem__(slice(0, 2), [1]))
names[0:1] = ["z"]
show("string slice set", names, len(names))
raw = JArray(JByte)(b"\xc3\xa9\xff")
show("byte more", -1 in raw, 255 in raw, str(JArray(JByte)("é".encode())), list(raw.clone()))
show("byte clone", raw.clone() == raw, raw.length)
walk = ArrayList(["a", "b"]).iterator()
show("iterator", walk.hasNext(), walk.next(), walk.next(), walk.hasNext())
tried("iterator past", walk.next)
more = ArrayList(10)
show("list sized", more.size(), more.isEmpty(), more)
more.add("a")
more.add(0, "b")
more.insert(1, "c")
show("list insert", more, more.set(0, "d"), more, more.contains("c"), more.contains("z"))
show("list parts", more.subList(0, 2), list(more.toArray()), type(more.toArray()))
more[-1] = "e"
more += "f"
show("list more", more, more.hashCode(), ArrayList() == ArrayList(), more != more.clone())
tried("list add past", lambda: more.add(9, "x"))
tried("list set past", lambda: more.set(9, "x"))
tried("list addAll past", lambda: more.addAll(9, ["x"]))
ends = LinkedList()
tried("linked empty first", ends.getFirst)
tried("linked empty last", ends.removeLast)
ends.addFirst("b")
ends.addFirst("a")
ends.addLast("c")
show("linked ends", ends, ends.getFirst(), ends.getLast(), ends.removeFirst(), ends.removeLast())
show("linked left", ends, Arrays.asList(1, 2), Arrays.asList("x"))
counts = HashMap()
show(
    "map absent",
    counts.putIfAbsent("a", 1),
    counts.putIfAbsent("a", 2),
    counts.getOrDefault("b", 0),
)
counts["b"] = 2
show("map has", counts.containsKey("a"), counts.containsValue(2), counts.containsValue(9))
show("map size", counts.isEmpty(), counts.size(), counts.hashCode(), HashMap().isEmpty())
tried("map setdefault", lambda: counts.setdefault("c", 3))
tried("map update", lambda: counts.update({"d": 4}))
tried("map pop", lambda: counts.pop("a"))
tried("map popitem", lambda: counts.popitem())
tried("map copy", lambda: counts.copy())
first = list(fruit.entrySet())[0]
show("entry", first.getKey(), first.getValue(), first, len(first), first[0], first[1])
tried("entry past", lambda: first[2])
odd = HashMap()
for key in (1.5, 0.1, None, True, False, 2.5, 1 << 40, -7, "x"):
    odd.put(key, 1)
show("map odd keys", odd)
show("doubles", ArrayList([1e-5, 1.2345e10, -1e7, 123456.0, 0.001, 1e21, 0.5]))
sized = HashMap(64)
for key in range(12):
    sized.put(f"s{key}", key)
show("map sized", list(sized))
merged = HashMap()
merged.put("s0", 0)
merged.putAll({f"s{key}": key for key in range(1, 30)})
show("map merged", list(merged))
picked = HashSet()
show("set add", picked.add("x"), picked.add("x"), picked.contains("x"), "x" in picked, len(picked))
show("set size", picked.size(), picked.isEmpty(), picked.remove("x"), picked.remove("x"), picked)
picked.addAll(["p", "q"])
show("set walk", [one for one in picked.iterator()], list(picked.toArray()), picked.hashCode())
show("set equal", picked == HashSet(["q", "p"]), picked == HashSet(["p"]))
picked.clear()
show("set cleared", picked, picked.isEmpty(), LinkedHashSet(["b", "a"]), TreeSet(["b", "a"]))
show("jclass", JClass(Function) is Function, JClass("java.lang.String"), jpype.java.lang.String)
show("objects made", type(jpype.JObject(5)), type(jpype.JObject("a")))
show("register", jpype.imports.registerDomain("mine"))


@jpype.JImplements("java.lang.Runnable")
class Runner:
    @jpype.JOverride
    def run(self):
        return "ran"


show("implements", Runner().run())
space = currentProgram.getAddressFactory().getDefaultAddressSpace()
show("more classes", space.getClass().getName(), block.getAddressRange().getClass().getName())
show("factory class", currentProgram.getAddressFactory().getClass().getName())
show("body class", function.getBody().getClass().getName())
show("spec class", currentProgram.getCompilerSpec().getClass().getName())
show("namespace class", currentProgram.getGlobalNamespace().getClass().getName())
label = createLabel(start.add(4), "java_label", True)
show("symbol classes", function.getSymbol().getClass().getName(), label.getClass().getName())
show("enums", repr(SourceType.ANALYSIS), repr(label.getSymbolType()), [SourceType.USER_DEFINED])
show("called", function.getCalledFunctions(monitor), repr(function.getCallingFunctions(monitor)))
tried("no attribute", lambda: currentProgram.noSuchThing)
tried("no attribute on block", lambda: block.noSuchThing)
memory.setBytes(start.add(0x24), JArray(JByte)([9, 8, 7]), 1, 2)
memory.setByte(start.add(0x26), -2)
show("memory set", list(getBytes(start.add(0x24), 3)))
tried("memory set outside", lambda: memory.setBytes(toAddr(0x20000), b"x"))
tried("put outside", lambda: block.putBytes(toAddr(0x20000), b"x"))
tried("memory read past array", lambda: memory.getBytes(start, made, 6, 4))
tried("put end", lambda: block.putBytes(block.getEnd(), b"xy"))


# Edges of the same: what each line above leaves unsaid.
show("class more", Function.class_ == Function.class_, Function.class_.equals(Function.class_))
show("class kind", Function.class_.isInterface())
show("entry class", first.getClass().getName(), first.getClass().getSimpleName())
show("entry equal", list(HashMap({"a": 1}).entrySet())[0] == list(HashMap({"a": 1}).entrySet())[0])
try:
    raise IllegalStateException("with no cause")
except JException as error:
    show("cause", error.getCause())
    tried("stacktrace", lambda: error.stacktrace().splitlines()[0])
tried("message none", lambda: IllegalArgumentException().message())
tried("message of a Java string", lambda: IllegalStateException(JString("x")).getMessage())
show(
    "kinds more",
    issubclass(java.lang.NumberFormatException, IllegalArgumentException),
    issubclass(java.lang.IndexOutOfBoundsException, java.lang.RuntimeException),
    issubclass(java.util.NoSuchElementException, java.lang.RuntimeException),
    issubclass(java.lang.RuntimeException, java.lang.Exception),
    issubclass(AddressOutOfBoundsException, java.lang.RuntimeException),
)
boxed = ArrayList(
    [JDouble(1.5), JFloat(1.5), JLong(1 << 40), JBoolean(True), JChar("A"), JByte(-1)]
)
show("primitive hashes", boxed.hashCode(), boxed)
tried("JFloat wide", lambda: JFloat(1e300))
tried("JFloat wide below", lambda: JFloat(-1e300))
show("float hashes", ArrayList([JFloat(float("nan")), JFloat(-0.0), JFloat(0.0)]).hashCode())
show("doubles more", ArrayList([float("nan"), float("inf"), -float("inf"), 0.0, -0.0]))
show("nan hash", ArrayList([float("nan")]).hashCode(), Integer.valueOf(-1).hashCode())
show("string wide", JString("a\U0001f600").length(), type(hello.charAt(1)), hello.equals(5))
tried("valueOf bad", lambda: Integer.valueOf("x"))
tried("valueOf wide", lambda: Integer.valueOf(1 << 31))
tried("Integer made wide", lambda: Integer(1 << 31))
tried("Integer made from text", lambda: Integer("12"))
tried("Integer made from bad text", lambda: Integer("x"))
tried("Long made wide", lambda: Long(1 << 63))
tried("Integer made from a float", lambda: Integer(1.5))
tried("Integer made past 64 bits", lambda: Integer(1 << 64))
tried("int set past 64 bits", lambda: counted.__setitem__(0, 1 << 64))
tried("objects cast wide", lambda: jpype.JObject(1 << 70))
for text_in in ("1_0", " 5"):
    tried(f"parse {text_in!r}", lambda text_in=text_in: Integer.parseInt(text_in))
show("arrays more", isinstance(ints, JArray(JInt)), ints != ints.clone(), made != made.clone())
show("arrays hash", hash(made) == hash(made), hash(ints) == hash(ints))
show("array by name", JArray("java.lang.String"), JArray("java.lang.String")(["a"]))
tried("array of a package", lambda: JArray("java.lang"))
tried("int slice too big", lambda: counted.__setitem__(slice(0, 1), [1 << 40]))
made[0:2] = (-1, -2)
show("byte slice negative", list(made))
tried("list get negative", lambda: more.get(-1))
tried("list add negative", lambda: more.add(-1, "x"))
show("list addAll none", more.addAll([]), more.clone() is more, ArrayList(["a"]) != ["a"])
more[0:1] = ["s"]
show("list slice set", more)
del more[0:1]
show("list slice del", more)
tried("list del past", lambda: more.__delitem__(9))
tried("list pop past", lambda: more.pop(9))
more.insert(-1, "n")
more += "gh"
show("list insert end", more)
show("list made", type(LinkedList(["a"]) + ["b"]), ArrayList(["a"]) * 2, type(ArrayList(["a"]) * 2))
assigned = HashMap()
assigned["b"] = 1
assigned["q"] = 2
show("map assigned", assigned, HashMap({"b": 1, "e": 2}))
grown20 = HashMap()
for key in range(20):
    grown20.put(f"k{key}", key)
show("map grown 20", list(grown20))
tried("map missing number", lambda: by_number[7])
gone = HashSet(["a", "b"])
del gone["a"]
show("set del", gone, type(gone.toArray()), HashSet([None, True, 1.5]))
show("set order", HashSet(["b", "e"]), TreeSet(["q", "b", "a"]), hash(HashSet(["a"])))
tried("no package", lambda: JPackage("no.such"))
tried("no package class", lambda: JPackage("no.such").Thing)
tried("no jpype name", lambda: jpype.nothing)
tried("objects cast true", lambda: jpype.JObject(True))
tried("objects cast int", lambda: jpype.JObject(5, JInt))
tried("objects cast long", lambda: jpype.JObject(5, JLong))
tried("flat close", lambda: flat.close())
show("location parts", currentLocation.getAddress(), currentLocation.getByteAddress())
show("location program", currentLocation.getProgram() == currentProgram)
show("state more", state.getCurrentSelection(), state.getCurrentHighlight())
show("state location", state.getCurrentLocation())
show(
    "plain object",
    repr(flat).partition("@")[0],
    0 <= flat.hashCode() < 1 << 31,
    flat.hashCode() != state.hashCode(),
)
tried("memory read negative", lambda: memory.getBytes(start, made, -1, 2))
tried("memory read none", lambda: memory.getBytes(start, made, 0, -1))
tried("block read negative", lambda: block.getBytes(start, made, -1, 2))
tried("block read none", lambda: block.getBytes(start, made, 0, -1))
tried("memory read end", lambda: memory.getBytes(block.getEnd(), made))
tried("memory read none at -1", lambda: memory.getBytes(start, made, -1, 0))
tried("block read none at -1", lambda: block.getBytes(start, made, -1, 0))
tried("memory set list", lambda: memory.setBytes(start.add(0x28), [1, 2]))
show("memory set list read", list(getBytes(start.add(0x28), 2)))
memory.setBytes(start.add(0x2C), JArray(JByte)([9, 8, 7, 6]), 1, 2)
show("memory set part", list(getBytes(start.add(0x2C), 3)))
tried("is bean", lambda: runningHeadless)
tried("doc", lambda: __doc__)


def annotated(value: int) -> None:
    pass


show("annotations", annotated.__annotations__)
tried("memory set none", lambda: memory.setBytes(start.add(0x2C), JArray(JByte)([5, 5]), 0, -1))
show("memory set none read", list(getBytes(start.add(0x2C), 3)))
show("package more", type(JPackage("ghidra").program), repr(JPackage("java.lang")))
tried("package no class", lambda: JPackage("java.lang").NoSuchThing)
tried("objects box boolean", lambda: jpype.JObject(JBoolean(True)))
tried("objects box int", lambda: jpype.JObject(JInt(5)))
tried("objects cast one to boolean", lambda: jpype.JObject(1, JBoolean))
truth = jpype.JObject(True)
show("boolean box", truth.booleanValue(), jpype.JObject(False).toString(), truth.hashCode())
show("boolean class", isinstance(truth, java.lang.Boolean), type(truth) is java.lang.Boolean)
show(
    "class not found kind",
    issubclass(java.lang.ClassNotFoundException, java.lang.RuntimeException),
    issubclass(java.lang.ClassNotFoundException, java.lang.Exception),
)
blank = createMemoryBlock("blank", toAddr(0x30000), None, 0x10, False)
tried("block read blank", lambda: blank.getBytes(blank.getStart(), made))


@jpype.JImplements("java.util.function.Supplier")
class Supplier:
    @jpype.JOverride(sticky=True)
    def get(self):
        return "got"


show("implements more", Supplier().get())
