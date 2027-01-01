"""Java source, read as the syntax tree the Java compiler makes of it. Nothing in it is run.

The compiler of a Java development kit can be asked for its tree: `com.sun.source.tree` has an
interface for each kind of node, and `com.sun.source.util` finds the type and the meaning of
one. The program below asks each node all that its interface has a question for and prints the
answers as JSON, so it needs no list of the kinds there are, and a kind a later Java adds is
printed as well. A file that already holds such a tree is read as it is, without Java.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from ouroboros.core.programs import on_path
from ouroboros.loaders.common import LoaderError

Node = dict[str, Any]

# How the tree of a file begins.
TREE = b'{"kind":"COMPILATION_UNIT"'
# The most memory the compiler may take.
MEMORY = "-Xmx512m"

PROGRAM = r"""
import com.sun.source.tree.*;
import com.sun.source.util.*;
import java.io.PrintStream;
import java.lang.reflect.Method;
import java.nio.charset.StandardCharsets;
import java.nio.file.Path;
import java.util.*;
import javax.lang.model.element.*;
import javax.lang.model.type.*;
import javax.lang.model.util.Types;
import javax.tools.*;

/** Prints the syntax tree of a Java file as JSON, with the types the compiler gave it. */
public class Dump {
    final Trees trees;
    final Types types;
    final javax.lang.model.util.Elements elements;
    final StringBuilder out = new StringBuilder();
    final Map<Element, Integer> locals = new HashMap<>();

    Dump(JavacTask task) {
        trees = Trees.instance(task);
        types = task.getTypes();
        elements = task.getElements();
    }

    /** Whether a tree could be had; what is wrong with the file goes to the error output. */
    static boolean sound(DiagnosticCollector<JavaFileObject> said) {
        boolean fine = true;
        for (Diagnostic<? extends JavaFileObject> one : said.getDiagnostics()) {
            if (one.getKind() != Diagnostic.Kind.ERROR) continue;
            System.err.println("line " + one.getLineNumber() + ": " + one.getMessage(Locale.ROOT));
            fine = false;
        }
        return fine;
    }

    public static void main(String[] names) throws Exception {
        JavaCompiler javac = ToolProvider.getSystemJavaCompiler();
        DiagnosticCollector<JavaFileObject> said = new DiagnosticCollector<>();
        StandardJavaFileManager files = javac.getStandardFileManager(null, null, null);
        // No annotation processor is run, and no plugin but one from our own folder, where
        // there is none. So nothing of the program is run.
        List<String> options = List.of("-proc:none", "-Xlint:none",
            "-processorpath", names[1], "-classpath", names[2]);
        JavacTask task = (JavacTask) javac.getTask(null, files, said, options, null,
            files.getJavaFileObjects(Path.of(names[0])));
        Iterable<? extends CompilationUnitTree> units = task.parse();
        if (!sound(said)) System.exit(1);
        task.analyze();
        Dump dump = new Dump(task);
        for (CompilationUnitTree unit : units) dump.node(unit, null);
        new PrintStream(System.out, true, StandardCharsets.UTF_8).println(dump.out);
    }

    void text(String text) {
        out.append('"');
        for (char c : text.toCharArray()) {
            if (c == '"' || c == '\\') out.append('\\').append(c);
            else if (c < ' ' || c > '~') out.append(String.format("\\u%04x", (int) c));
            else out.append(c);
        }
        out.append('"');
    }

    void key(String name) {
        if (out.charAt(out.length() - 1) != '{') out.append(',');
        text(name);
        out.append(':');
    }

    void put(String name, String value) {
        key(name);
        text(value);
    }

    /** A node, by asking it all that the interface of its kind has a question for. */
    void node(Tree tree, TreePath above) throws Exception {
        TreePath path = above == null ? new TreePath((CompilationUnitTree) tree)
            : new TreePath(above, tree);
        out.append('{');
        put("kind", tree.getKind().name());
        if (above != null) known(tree, path);
        Method[] asked = tree.getKind().asInterface().getMethods();
        Arrays.sort(asked, Comparator.comparing(Method::getName));
        for (Method one : asked) {
            String name = one.getName();
            boolean answers = name.startsWith("get") || name.startsWith("is");
            if (!answers || one.getParameterCount() > 0 || SKIPPED.contains(name)) continue;
            if (one.isAnnotationPresent(Deprecated.class)) continue;
            // What a type is made of is in its name.
            if (name.equals("getType") && !(tree instanceof InstanceOfTree)) continue;
            answer(name.startsWith("get") ? name.substring(3) : name, one.invoke(tree), path);
        }
        out.append('}');
    }

    static final Set<String> SKIPPED = Set.of("getKind", "getClass", "getAnnotations", "getImports",
        "getSourceFile", "getLineMap", "getPackage", "getPackageName", "getPackageAnnotations",
        "getModule", "getThrows", "getTypeParameters", "getDocComments", "getImplementsClause",
        "getPermitsClause", "getExtendsClause", "getTypeArguments",
        "getPrimitiveTypeKind", "getReturnType", "getTag");

    void answer(String name, Object value, TreePath path) throws Exception {
        name = name.substring(0, 1).toLowerCase(Locale.ROOT) + name.substring(1);
        if (value == null || value.equals(false)) return;
        if (value instanceof Tree tree) {
            key(name);
            node(tree, path);
        } else if (value instanceof Collection<?> several) {
            key(name);
            out.append('[');
            String between = "";
            for (Object one : several) {
                out.append(between);
                if (one instanceof Tree tree) node(tree, path);
                else text(one.toString());
                between = ",";
            }
            out.append(']');
        } else if (value instanceof Character letter) {
            key(name);
            out.append((int) letter);
        } else if (value instanceof Number || value instanceof Boolean) {
            key(name);
            out.append(value);
        } else {
            put(name, value.toString());
        }
    }

    /** What the compiler found out about a node: its type, and what a name means. */
    void known(Tree tree, TreePath path) {
        TypeMirror type = trees.getTypeMirror(path);
        if (type != null) {
            if (type instanceof ExecutableType method) taken(method);
            else put("typed", name(type));
        }
        if (tree instanceof EnhancedForLoopTree loop) {
            put("each", each(trees.getTypeMirror(new TreePath(path, loop.getExpression()))));
        }
        Element meant = trees.getElement(path);
        if (meant == null || tree instanceof CompilationUnitTree) return;
        put("is", meant.getKind().name());
        if (meant.getModifiers().contains(Modifier.STATIC)) put("static", "yes");
        if (meant instanceof VariableElement variable) variable(variable, tree, path);
        if (meant instanceof ExecutableElement method) method(method, tree, path);
        if (meant instanceof TypeElement held) {
            put("class", name(types.erasure(held.asType())));
            put("binary", elements.getBinaryName(held).toString().replace('.', '/'));
        }
    }

    /** What a loop over a value goes through: the elements of an array, or what the
     * `Iterable` it is says it has. */
    String each(TypeMirror type) {
        if (type instanceof ArrayType array) return name(array.getComponentType());
        if (type instanceof DeclaredType held
            && name(types.erasure(held)).equals("Iterable")) {
            List<? extends TypeMirror> given = held.getTypeArguments();
            return given.isEmpty() ? "Object" : name(given.get(0));
        }
        for (TypeMirror above : types.directSupertypes(type)) {
            String found = each(above);
            if (!found.isEmpty()) return found;
        }
        return "";
    }

    void taken(ExecutableType method) {
        key("takes");
        out.append('[');
        String between = "";
        for (TypeMirror one : method.getParameterTypes()) {
            out.append(between);
            text(name(one));
            between = ",";
        }
        out.append(']');
    }

    void variable(VariableElement variable, Tree tree, TreePath path) {
        if (tree instanceof VariableTree) put("typed", name(variable.asType()));
        if (variable.getEnclosingElement() instanceof TypeElement owner) {
            put("owner", name(types.erasure(owner.asType())));
            if (tree instanceof IdentifierTree) through(variable, owner, path);
        } else {
            key("local");
            out.append(locals.computeIfAbsent(variable, each -> locals.size()));
        }
        Object value = variable.getConstantValue();
        if (value != null) {
            key("constant");
            if (value instanceof Character letter) out.append((int) letter);
            else if (value instanceof Number || value instanceof Boolean) out.append(value);
            else text(value.toString());
        }
    }

    void method(ExecutableElement method, Tree tree, TreePath path) {
        TypeElement owner = (TypeElement) method.getEnclosingElement();
        put("owner", name(types.erasure(owner.asType())));
        if (method.isVarArgs()) put("varargs", "yes");
        if (tree instanceof NewClassTree) {
            DeclaredType made = (DeclaredType) trees.getTypeMirror(path);
            TypeMirror type = types.asMemberOf(made, method);
            if (type instanceof ExecutableType known) taken(known);
        }
        StringBuilder descriptor = new StringBuilder("(");
        for (VariableElement one : method.getParameters()) {
            descriptor.append(described(one.asType()));
        }
        descriptor.append(')').append(described(method.getReturnType()));
        String at = elements.getBinaryName(owner).toString().replace('.', '/');
        put("key", at + "." + method.getSimpleName() + ":" + descriptor);
        if (tree instanceof IdentifierTree) through(method, owner, path);
        if (tree instanceof MethodTree) {
            put("gives", name(method.getReturnType()));
            StringJoiner generic = new StringJoiner(", ", "<", ">").setEmptyValue("");
            for (TypeParameterElement one : method.getTypeParameters()) generic.add(parameter(one));
            put("generic", generic.toString());
        }
    }

    String parameter(TypeParameterElement one) {
        StringJoiner bounds = new StringJoiner(" & ", " extends ", "").setEmptyValue("");
        for (TypeMirror bound : one.getBounds()) {
            if (!name(bound).equals("Object")) bounds.add(name(bound));
        }
        return one.getSimpleName() + bounds.toString();
    }

    /** Which class around it a member is of that is named alone, where that is not the nearest. */
    void through(Element member, TypeElement owner, TreePath path) {
        boolean nearest = true;
        for (TreePath at = path; at != null; at = at.getParentPath()) {
            if (!(at.getLeaf() instanceof ClassTree)) continue;
            TypeMirror around = trees.getTypeMirror(at);
            if (types.isSubtype(types.erasure(around), types.erasure(owner.asType()))) {
                if (!nearest) put("outer", name(types.erasure(around)));
                return;
            }
            nearest = false;
        }
    }

    /** The descriptor a class file has for a type. */
    String described(TypeMirror type) {
        TypeMirror plain = types.erasure(type);
        switch (plain.getKind()) {
            case ARRAY: return "[" + described(((ArrayType) plain).getComponentType());
            case BOOLEAN: return "Z";
            case LONG: return "J";
            case BYTE: case CHAR: case SHORT: case INT: case FLOAT: case DOUBLE: case VOID:
                return plain.getKind().name().substring(0, 1);
            case DECLARED:
                TypeElement held = (TypeElement) ((DeclaredType) plain).asElement();
                return "L" + elements.getBinaryName(held).toString().replace('.', '/') + ";";
            default: return "Ljava/lang/Object;";
        }
    }

    /** Whether a type is one the compiler made up for a wildcard, which has no name. */
    static boolean captured(TypeMirror type) {
        return type.getKind() == TypeKind.TYPEVAR && type.toString().startsWith("capture");
    }

    /** A type as it stands between `<` and `>`. */
    String argument(TypeMirror type) {
        if (!captured(type)) return name(type);
        TypeMirror under = ((TypeVariable) type).getLowerBound();
        if (under.getKind() != TypeKind.NULL) return "? super " + name(under);
        String over = name(((TypeVariable) type).getUpperBound());
        return over.equals("Object") ? "?" : "? extends " + over;
    }

    /** A type as a program writes it, without the package of those that need none. */
    String name(TypeMirror type) {
        switch (type.getKind()) {
            case ARRAY: return name(((ArrayType) type).getComponentType()) + "[]";
            case NULL: return "Object";
            case INTERSECTION: return name(((IntersectionType) type).getBounds().get(0));
            // What a file needs besides itself may not be there.
            case ERROR: return "!" + type;
            case TYPEVAR:
                return captured(type) ? name(((TypeVariable) type).getUpperBound())
                    : ((TypeVariable) type).asElement().getSimpleName().toString();
            case WILDCARD:
                WildcardType wild = (WildcardType) type;
                TypeMirror over = wild.getExtendsBound(), under = wild.getSuperBound();
                if (over != null) return "? extends " + name(over);
                return under == null ? "?" : "? super " + name(under);
            case DECLARED:
                DeclaredType held = (DeclaredType) type;
                TypeElement element = (TypeElement) held.asElement();
                String whole = element.getQualifiedName().toString();
                String own = whole.startsWith("java.lang.") ? whole.substring(10) : whole;
                if (own.indexOf('.') < 0) whole = own;
                StringJoiner given = new StringJoiner(", ", "<", ">").setEmptyValue("");
                for (TypeMirror one : held.getTypeArguments()) given.add(argument(one));
                return whole + given;
            default: return type.getKind().isPrimitive() || type.getKind() == TypeKind.VOID
                ? type.getKind().name().toLowerCase(Locale.ROOT) : "!" + type;
        }
    }
}
"""


def tree_of(path: Path) -> Node:
    """The syntax tree the Java compiler makes of a file. It looks for the classes the file
    names where the variable `CLASSPATH` says, or else in the current folder, as `javac`
    does."""
    java = on_path("java")
    if java is None:
        raise LoaderError("reading Java source needs a JDK on the PATH, or the tree of the file")
    with TemporaryDirectory() as folder:
        program = Path(folder, "Dump.java")
        program.write_text(PROGRAM, encoding="utf-8")
        classes = os.environ.get("CLASSPATH") or os.curdir
        # Java itself takes what it runs from its own class path, which is our folder.
        command = [java, MEMORY, "-cp", folder, str(program)]
        command += [str(path.absolute()), folder, classes]
        ran = subprocess.run(command, capture_output=True, check=False)
    if ran.returncode:
        said = ran.stderr.decode("utf-8", "replace").strip() or "it says nothing"
        raise LoaderError(f"the Java compiler does not take it: {said.splitlines()[0]}")
    return dict(json.loads(ran.stdout))
