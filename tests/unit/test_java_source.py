"""Java source read by the tree the Java compiler makes of it. `Steps.json` is such a tree, so
that the way from a tree to Java is tried where no Java is."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from tests.support import CORPUS
from tests.unit.test_java_writer import needs_java, printed

from ouroboros.loaders import javac
from ouroboros.loaders.common import LoaderError, load_binary

STEPS = CORPUS / "java-source"

WRITTEN = """\
Steps() {
    super();
    this.held = new int[] {1, 2};
}

int walk(int by) {
    int n = 0;
    int[] local_1 = this.held;
    for (int local_2 = 0; local_2 < local_1.length; local_2++) {
        for (int i = local_1[local_2]; i < 9; i += by) {
            if (i % Steps.LIMIT == 0) break;
            n += i;
        }
    }
    return n;
}

static boolean last(String s) {
    return s != null && s.charAt(s.length() - 1) == 'x';
}

static {
    Steps.made = 1;
}
"""


def test_a_tree_is_read_without_java(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", "")
    assert printed(STEPS / "Steps.json", tmp_path) == WRITTEN


def test_source_needs_java(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", "")
    with pytest.raises(LoaderError, match="needs a JDK"):
        javac.tree_of(STEPS / "Steps.java")


@needs_java
def test_the_tree_java_prints_now_reads_the_same(tmp_path: Path) -> None:
    assert printed(STEPS / "Steps.java", tmp_path) == WRITTEN


def test_a_method_has_its_calls_and_texts_in_the_listing(tmp_path: Path) -> None:
    with load_binary(STEPS / "Steps.json", tmp_path / "steps.ouro") as program:
        assert [function.name for function in program.functions()] == [
            "Steps.<init>",
            "Steps.walk",
            "Steps.last",
            "Steps.<clinit>",
        ]
        last = next(one for one in program.functions() if one.name == "Steps.last")
        ((start, stop),) = program.spans(last.entry)
        assert [row.text for row in program.instructions(start, stop)] == [
            "call java/lang/String.charAt:(I)C",
            "call java/lang/String.length:()I",
            "return",
        ]


SOURCE = """\
import java.util.*;

public class Many {
    enum Color { RED(3), GREEN(5); final int n; Color(int n) { this.n = n; } }
    record Square(int side) { }
    interface Shape { default String told() { return "a shape"; } }
    int base = 7;
    class Inner {
        int own = base + 1;
        int both() { return own + Many.this.base + more(); }
    }
    static class Deep<T> extends ArrayList<T> implements Shape {
        Deep(int n) { super(n); }
        @Override public String told() { return Shape.super.told() + super.size(); }
        synchronized T first() { return get(0); }
    }
    int more() { return base++; }
    static int of(Color c) {
        switch (c) { case RED: return 1; default: return c.n; }
    }
    static int whole(Map<String, ? extends Number> all) {
        int n = 0;
        for (Map.Entry<String, ? extends Number> e : all.entrySet()) n += e.getValue().intValue();
        return n;
    }
    static <T extends Comparable<T>> T pick(T a, T... more) {
        return more.length > 0 ? more[0] : a;
    }
    static int lambda(int x) { Runnable r = () -> { }; return x; }
    static int gone(Missing m) { return m.size(); }
}
"""


@pytest.fixture(scope="module")
def many(tmp_path_factory: pytest.TempPathFactory) -> str:
    folder = tmp_path_factory.mktemp("many")
    source = folder / "Many.java"
    source.write_text(SOURCE)
    out = folder / "made"
    out.mkdir()
    return printed(source, out, refused=2)


@needs_java
@pytest.mark.parametrize(
    "said",
    [
        # What the compiler adds to the constructor of a record, and does not let an `enum` have.
        "Square(int side) {\n    this.side = side;\n}\n",
        "Color(int n) {\n    this.n = n;\n}\n",
        "Many.Color.GREEN = new Many.Color(5);",
        "    super();\n    this.own = Many.this.base + 1;\n",
        "return this.own + Many.this.base + Many.this.more();",
        "return Many.Shape.super.told() + super.size();",
        "synchronized T first() {",
        "Deep(int n) {\n    super(n);\n}\n",
        "switch (c.equals(Many.Color.RED) ? 0 : -1) {",
        "java.util.Iterator<java.util.Map.Entry<String, ? extends Number>> local_1",
        "static <T extends Comparable<T>> T pick(T a, T... more) {",
    ],
)
def test_what_source_leaves_to_the_compiler_is_written_out(many: str, said: str) -> None:
    assert said in many


@needs_java
def test_what_is_not_read_is_named(many: str) -> None:
    assert "a `lambda expression` in Java source is not read yet" in many
    assert "the compiler does not know `Missing`; is it on the CLASSPATH?" in many


PLUGIN = """\
public class Stranger implements com.sun.source.util.Plugin {
    public Stranger() throws Exception { new java.io.File("ran").createNewFile(); }
    public String getName() { return "stranger"; }
    public void init(com.sun.source.util.JavacTask task, String... words) { }
}
"""


@needs_java
@pytest.mark.parametrize("named", [False, True])
def test_no_class_that_came_with_source_is_run(
    named: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Neither when it lies in the current folder, nor when `CLASSPATH` names its folder."""
    pack = tmp_path / "pack"
    services = pack / "META-INF" / "services"
    services.mkdir(parents=True)
    (tmp_path / "Stranger.java").write_text(PLUGIN)
    command = ["javac", "-d", str(pack), str(tmp_path / "Stranger.java")]
    subprocess.run(command, check=True)
    (services / "com.sun.source.util.Plugin").write_text("Stranger\n")
    (pack / "Foo.java").write_text("class Foo { int twice(int n) { return n + n; } }")
    monkeypatch.setenv("CLASSPATH", str(pack) if named else "")
    monkeypatch.chdir(tmp_path if named else pack)
    (tmp_path / "out").mkdir()
    assert "return n + n;" in printed(pack / "Foo.java", tmp_path / "out")
    assert not Path("ran").exists()


@needs_java
def test_source_with_an_error_is_refused_with_its_line(tmp_path: Path) -> None:
    source = tmp_path / "Bad.java"
    source.write_text("class Bad {\n    int f( { }\n}\n")
    with pytest.raises(LoaderError, match="line 2: "):
        javac.tree_of(source)
