# A script's project and its program's file, as a Python script for Ghidra sees them.
# @runtime PyGhidra
#
# Run unchanged by Ghidra's PyGhidra (tools/golden/dump_objects.py) and by `ouro headless`
# (tests/unit/test_objects.py), on tests.support.equate_sample loaded raw at 0x10000, for each
# language of tests.support.OBJECT_LANGUAGES; what it prints is its golden under
# tests/corpus/golden/objects/. Ghidra gives it the names ruff does not know. The program is
# imported, and an import is saved after its scripts, so its file is that of a program not
# saved yet.
# ruff: noqa: F821

project = getState().getProject()
print("project", project, project.getName())
top = getProjectRootFolder()
print("top", top, top.getName(), top.getPathname(), top.getParent())
print("top holds", len(top.getFiles()), len(top.getFolders()))

domain_file = currentProgram.getDomainFile()
print("file", domain_file, domain_file.getName(), domain_file.getPathname())
print("exists", domain_file.exists(), "read-only", domain_file.isReadOnly())
print("parent", domain_file.getParent(), "content", domain_file.getContentType())
print("metadata", len(domain_file.getMetadata()))
