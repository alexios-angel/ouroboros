"""`ouro` as those who use Ghidra know it: the interface its scripts are written for, and the
commands `headless`, `pyghidra`, `bsim` and `sleigh`. The larger commands of `ouro` itself
are here too.

Its modules by what they are for:

- what scripts are written for: `script`, and `flat` with its parts `flat_data`,
  `flat_equates` and `flat_memory`; `references` and `symbol_table`;
- Java and its libraries as such scripts see them: `java`, `java_collections`, `jpype`;
- programs written for PyGhidra: `pyghidra`, `program_loader`, `project`;
- Ghidra's commands: `headless` with `headless_options` and `archives`, `pyghidra_command`,
  `sleigh`, `bsim` with `bsim_database`;
- a program with others: `libraries`, `workspace`;
- commands of `ouro` itself: `source`, `export`, `emulate`; `command` has what they share.
"""
