// Draws the viewer over a real project made by `ouro decompile`.

import { beforeAll, expect, test } from "bun:test";
import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { renderToString } from "ink";
import { App } from "./app.tsx";
import { Project } from "./project.ts";
import { style } from "./styles.ts";

let project: Project;

beforeAll(() => {
  const path = join(mkdtempSync(join(tmpdir(), "ouro-tui-")), "basic.ouro");
  const made = Bun.spawnSync(
    ["uv", "run", "ouro", "decompile", "tests/corpus/elf-x86_64/basic.O0", "--project", path],
    { cwd: join(import.meta.dir, "../.."), stdout: "ignore", stderr: "pipe" },
  );
  if (made.exitCode !== 0) throw new Error(made.stderr.toString());
  project = new Project(path);
  // Bun gives 5 s, which is too short where much else runs, and ends the program.
}, 120_000);

test("the stylesheet becomes Ink properties", () => {
  expect(style("functions focused")).toEqual({
    flexDirection: "column",
    borderStyle: "round",
    borderColor: "cyan",
    paddingX: 1,
    overflow: "hidden",
    width: 30,
  });
  expect(() => style("missing")).toThrow();
});

test("the project is read a page at a time", () => {
  expect(project.functions(0, 3)).toHaveLength(3);
  const gcd = project.functions(0, 100).find((row) => row.name === "gcd");
  expect(gcd).toBeDefined();
  expect(project.instructions(gcd!.entry, 0, 2)).toHaveLength(2);
  expect(project.code(gcd!.entry).join("\n")).toContain("gcd(");
});

test("the three panes are drawn", () => {
  const screen = renderToString(<App project={project} />, { columns: 120 });
  expect(screen).toContain("Functions (");
  expect(screen).toContain("Listing");
  expect(screen).toContain("q: quit");
});
