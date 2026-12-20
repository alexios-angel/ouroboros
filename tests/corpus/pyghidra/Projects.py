"""A program written for PyGhidra 3's functions for projects, run unchanged by PyGhidra's
command line (tools/golden/dump_pyghidra.py) and by `ouro pyghidra` (tests/unit/test_pyghidra.py):

    pyghidra Projects.py <out> <place> <binary> <sample>

It makes a project in <place>, loads <binary> into it twice and the bytes of <sample> once
as x86-64 code, and asks the project what it holds. It opens what it saved and changes it in
transactions, one of which is taken back; saves it, and drops a change it does not save. It
reads and sets a program's options, analyses it, walks the project, runs ProjectsScript.py
on a program and on none, and asks for what is not there. What it finds it writes to <out>,
its golden under tests/corpus/golden/pyghidra/.
"""

import argparse
from pathlib import Path

import jpype
import pyghidra

words = argparse.ArgumentParser()
words.add_argument("out")
words.add_argument("place")
words.add_argument("binary")
words.add_argument("sample")
args = words.parse_args()


def show(*parts):
    with open(args.out, "a") as out:
        text = " | ".join(str(part) for part in parts)
        print(text.replace(args.place, "<place>"), file=out)


def failed(label, work):
    try:
        work()
    except Exception as error:
        show(label, type(error).__name__, error)
    else:
        show(label, "no error")


pyghidra.start()
# Ghidra's packages are there to import once PyGhidra has started.
from ghidra.program.flatapi import FlatProgramAPI  # noqa: E402
from java.lang import Object  # noqa: E402

failed("open missing", lambda: pyghidra.open_project(args.place, "missing"))
monitor = pyghidra.task_monitor()
show("monitor", monitor.isCancelled(), pyghidra.task_monitor(5).isCancelled())
name = Path(args.binary).name
path = f"/bin/{name}"
with pyghidra.open_project(args.place, "proj", create=True) as project:
    data = project.getProjectData()
    root = data.getRootFolder()
    show("project", project.getName(), project.name, project.isClosed(), data.getFileCount())
    show("root", root.getName(), root.getPathname(), root.getParent(), root.isEmpty())

    # Loads, saved into the project
    loader = pyghidra.program_loader().project(project).source(args.binary)
    loader = loader.projectFolderPath("/bin")
    with loader.load() as results:
        primary = results.getPrimary()
        show("loaded", results.size(), primary.getName(), primary.getProjectFolderPath())
        results.save(monitor)
        show("saved", primary.getSavedDomainFile().getPathname())
    with loader.load() as results:
        results.save(monitor)
        show("saved again", results.getPrimary().getSavedDomainFile().getPathname())
    blob = jpype.JArray(jpype.JByte)(Path(args.sample).read_bytes())
    raw = pyghidra.program_loader().project(project).source(blob).name("blob")
    raw = raw.loaders("BinaryLoader").language("x86:LE:64:default")
    consumer = Object()
    with raw.load() as results:
        program = results.getPrimaryDomainObject(consumer)
        show("bytes", program.getName(), program.getLanguageID(), program.isChanged())
        results.save(monitor)
        show("bytes saved", program.getDomainFile().getPathname(), program.isChanged())
    program.release(consumer)
    show("bytes released", program.isClosed())
    failed("no name", lambda: pyghidra.program_loader().project(project).source(blob).load())
    failed("no source", lambda: pyghidra.program_loader().project(project).load())
    failed("no loader", lambda: pyghidra.program_loader().loaders("NoSuchLoader"))

    # What the project holds
    folder = data.getFolder("/bin")
    files = [one.getName() for one in folder.getFiles()]
    show("folder", folder, folder.getName(), folder.getPathname(), folder.getParent(), *files)
    show("folders", *(one.getName() for one in root.getFolders()), data.getFileCount())
    file = data.getFile(path)
    show("file", file, file.getName(), file.getPathname(), file.getContentType())
    show("file parent", file.getParent(), file.exists(), file.isOpen(), file.isReadOnly())
    metadata = file.getMetadata()
    keys = ("Executable Format", "Compiler ID", "Executable MD5", "Language ID")
    show("metadata", *(metadata.get(key) for key in keys))
    show("absent", data.getFile("/bin/none"), data.getFolder("/none"), folder.getFile("none"))

    # Transactions, kept and taken back, and a program saved
    with pyghidra.program_context(project, "/blob") as program:
        flat = FlatProgramAPI(program)
        place = flat.toAddr(0x20)
        show("opened", program.getName(), program.getDomainFile(), program.isChanged())
        with pyghidra.transaction(program, "kept"):
            flat.createLabel(place, "kept_label", True)
        try:
            with pyghidra.transaction(program, "taken back"):
                flat.createLabel(place, "lost_label", True)
                raise RuntimeError("stop")
        except RuntimeError:
            pass
        outer = program.startTransaction("outer")
        inner = program.startTransaction("inner")
        flat.createLabel(place, "nested_label", True)
        program.endTransaction(inner, False)
        program.endTransaction(outer, True)
        labels = sorted(str(one.getName()) for one in program.getSymbolTable().getSymbols(place))
        show("labels", program.isChanged(), *labels)
        program.save("Labelled", monitor)
        show("saved program", program.isChanged())

    # A change that is not saved is dropped
    program, consumer = pyghidra.consume_program(project, "/blob")
    again, other = pyghidra.consume_program(project, "/blob")
    flat = FlatProgramAPI(program)
    with pyghidra.transaction(program):
        flat.createLabel(flat.toAddr(0x10), "unsaved_label", True)
    show("consumed", program.equals(again), program.isUsedBy(consumer), program.isChanged())
    program.release(consumer)
    show("released once", program.isClosed(), program.isUsedBy(other))
    again.release(other)
    show("released", program.isClosed())
    with pyghidra.program_context(project, "/blob") as program:
        flat = FlatProgramAPI(program)
        show("reopened", flat.getSymbolAt(flat.toAddr(0x10)), flat.getSymbolAt(flat.toAddr(0x20)))

    # Options, and analysis
    with pyghidra.program_context(project, path) as program:
        info = pyghidra.program_info(program)
        found = [info.getString(key, None) for key in ("Executable Format", "Compiler ID")]
        show("info", info.getName(), *found, info.getBoolean("Analyzed", False))
        analysis = pyghidra.analysis_properties(program)
        with pyghidra.transaction(program):
            info.setString("PyGhidra Property", "Set by PyGhidra!")
            analysis.setBoolean("Made Up Analyzer", False)
        made_up = (analysis.getBoolean("Made Up Analyzer", True), analysis.contains("Made Up"))
        show("analysis options", analysis.getName(), *made_up)
        log = pyghidra.analyze(program, pyghidra.task_monitor(600))
        found = [str(one.getName()) for one in FlatProgramAPI(program).getGlobalFunctions("main")]
        show("analyzed", type(log).__name__, found, info.getBoolean("Analyzed", False))
        program.save("Analyzed", monitor)
    with pyghidra.program_context(project, path) as program:
        info = pyghidra.program_info(program)
        mains = len(FlatProgramAPI(program).getGlobalFunctions("main"))
        show("kept", info.getString("PyGhidra Property", None), mains)

    # The project walked
    seen = []
    pyghidra.walk_project(project, lambda one: seen.append(one.getPathname()))
    show("walk project", *seen)
    # A program keeps the name it was loaded with, whatever its file is named.
    named = []
    pyghidra.walk_programs(
        project,
        lambda one, program: named.append(f"{one.getName()}={program.getName()}"),
        start="/bin",
    )
    show("walk programs", *named)
    named = []
    pyghidra.walk_programs(
        project,
        lambda one, program: named.append(f"{one.getName()}={program.getName()}"),
        program_filter=lambda one, program: one.getName() != name,
    )
    show("walk programs not named", name, *named)
    failed("walk missing", lambda: pyghidra.walk_project(project, print, start="/none"))
    failed("consume missing", lambda: pyghidra.consume_program(project, "/none"))

    # A script run on a program and on none
    script = str(Path(__file__).with_name("ProjectsScript.py"))
    quiet = {"echo_stdout": False, "echo_stderr": False}
    with pyghidra.program_context(project, "/blob") as program:
        out, err = pyghidra.ghidra_script(script, project, program, ["one", "two"], **quiet)
    show("script out", *out.splitlines())
    show("script err", *err.splitlines())
    out, err = pyghidra.ghidra_script(script, project, **quiet)
    show("script with no program", *out.splitlines())
    failed("script missing", lambda: pyghidra.ghidra_script(args.place + "/none.py", project))
show("project closed", project.isClosed())
with pyghidra.open_project(args.place, "proj") as again:
    show("reopened project", again.getProjectData().getFileCount())
