// Reads a .ouro project file. The file is opened read-only, so the viewer can
// run while `ouro` is still writing to it.

import { Database } from "bun:sqlite";
import { inflateSync } from "node:zlib";

export type FunctionRow = { entry: bigint; address: string; name: string };
export type InstructionRow = { address: string; text: string };

export class Project {
  private db: Database;

  constructor(path: string) {
    // Addresses use all 64 bits, which a JavaScript number cannot hold.
    this.db = new Database(path, { readonly: true, safeIntegers: true });
  }

  close(): void {
    this.db.close();
  }

  functionCount(): number {
    const row = this.db.query("SELECT count(*) AS n FROM functions").get() as { n: bigint };
    return Number(row.n);
  }

  functions(offset: number, limit: number): FunctionRow[] {
    return this.db
      .query(
        "SELECT entry, printf('%08x', entry) AS address, name FROM functions" +
          " ORDER BY entry LIMIT ? OFFSET ?",
      )
      .all(limit, offset) as FunctionRow[];
  }

  instructionCount(entry: bigint): number {
    const row = this.db
      .query(
        "SELECT count(*) AS n FROM instructions AS i JOIN blocks AS b" +
          " ON i.address >= b.start AND i.address < b.stop WHERE b.function = ?",
      )
      .get(entry) as { n: bigint };
    return Number(row.n);
  }

  instructions(entry: bigint, offset: number, limit: number): InstructionRow[] {
    return this.db
      .query(
        "SELECT printf('%08x', i.address) AS address, i.text AS text" +
          " FROM instructions AS i JOIN blocks AS b" +
          " ON i.address >= b.start AND i.address < b.stop" +
          " WHERE b.function = ? ORDER BY i.address LIMIT ? OFFSET ?",
      )
      .all(entry, limit, offset) as InstructionRow[];
  }

  // The decompiled C of one function, or nothing when it has not been
  // decompiled yet.
  code(entry: bigint): string[] {
    const row = this.db
      .query("SELECT text FROM decompiled WHERE function = ? AND emitter = 'c'")
      .get(entry) as { text: Uint8Array } | null;
    return row === null ? [] : inflateSync(row.text).toString("utf8").trimEnd().split("\n");
  }
}
