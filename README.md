# Ouroboros (`ouro`)

A reverse engineering and decompilation suite in 100% pure Python, modelled on
Ghidra's architecture and written from scratch. No Java, C, C++ or Rust at
runtime: only the Python standard library and [xDSL](https://xdsl.dev).

**Status:** not started. Nothing here runs yet.

## Plan

- [SPEC.md](SPEC.md): what is being built, and the six phases.
- [CLAUDE.md](CLAUDE.md): the rules and milestone order for the agent doing the work.

The first target is x86-64 on ELF.

## Development

```bash
uv sync
uv run tools/check.py   # every gate; the project is done when this passes
```

`tools/check.py` does not exist yet; milestone 1 creates it.
