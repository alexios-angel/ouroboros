#!/usr/bin/env bun
// Opens the viewer on a project file: bun run src/main.tsx program.ouro

import { parseArgs } from "node:util";
import { render } from "ink";
import { App } from "./app.tsx";
import { Project } from "./project.ts";

const { positionals } = parseArgs({ allowPositionals: true });
const path = positionals[0];
if (path === undefined) {
  console.error("usage: bun run src/main.tsx PROJECT.ouro");
  process.exit(2);
}
const project = new Project(path);
// The alternate screen gives the terminal back as it was on exit.
await render(<App project={project} />, { alternateScreen: true }).waitUntilExit();
project.close();
