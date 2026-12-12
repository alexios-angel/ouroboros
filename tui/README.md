# The Ouroboros viewer

A terminal viewer for a `.ouro` project file: functions, the listing of the
chosen one and its decompiled C, side by side. It is built with
[Ink](https://github.com/vadimdemedes/ink) (React for the terminal),
TypeScript and SCSS, and runs on [bun](https://bun.sh).

```bash
uv run ouro decompile program          # writes program.ouro
cd tui && bun install
bun run src/main.tsx ../program.ouro
```

| Key | Does |
| --- | --- |
| Tab | move to the next pane |
| Up, Down, `j`, `k`, Page Up, Page Down | move in the focused pane |
| `q` | quit |

It only reads the project file, one screenful at a time, and can run while
`ouro` is still working on it. `ouro tui` is the plain standard-library
viewer for machines without bun.

- `src/styles.scss` holds the look. A class's properties are Ink's own
  `<Box>` and `<Text>` properties written with dashes.
- `src/app.tsx` is the markup. Ink draws to a terminal and has no document,
  so the markup is JSX with `<Div>` and `<Span>` elements that take a class.
- `bun test` and `bun run typecheck` check it.
