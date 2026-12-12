// The viewer: functions on the left, the listing of the chosen one in the
// middle and its decompiled C on the right.

import { Box, Text, useApp, useInput, useWindowSize } from "ink";
import { useMemo, useState, type ReactNode } from "react";
import type { Project } from "./project.ts";
import { style } from "./styles.ts";

type Marked = { className: string; children?: ReactNode };

// Markup in the shape of XHTML: a block and a run of text, styled by class.
export function Div({ className, children }: Marked) {
  return <Box {...style(className)}>{children}</Box>;
}

export function Span({ className, children }: Marked) {
  return <Text {...style(className)}>{children}</Text>;
}

const PANES = ["functions", "listing", "code"] as const;
type Pane = (typeof PANES)[number];

// Lines taken by borders, pane titles and the status line.
const CHROME = 5;

function clamp(value: number, count: number): number {
  return Math.max(0, Math.min(value, count - 1));
}

export function App({ project }: { project: Project }) {
  const { exit } = useApp();
  const { rows } = useWindowSize();
  const height = Math.max(1, rows - CHROME);
  const [focus, setFocus] = useState<Pane>("functions");
  const [chosen, setChosen] = useState(0);
  const [scroll, setScroll] = useState({ listing: 0, code: 0 });

  const total = useMemo(() => project.functionCount(), [project]);
  // Only the page on screen is read from the file.
  const first = Math.floor(chosen / height) * height;
  const page = project.functions(first, height);
  const current = page[chosen - first];
  const code = useMemo(() => (current ? project.code(current.entry) : []), [project, current?.entry]);
  const length = current ? project.instructionCount(current.entry) : 0;
  const listing = current ? project.instructions(current.entry, scroll.listing, height) : [];

  useInput((input, key) => {
    if (input === "q") return exit();
    if (key.tab) return setFocus(PANES[(PANES.indexOf(focus) + 1) % PANES.length] ?? "functions");
    const step =
      key.downArrow || input === "j" ? 1
      : key.upArrow || input === "k" ? -1
      : key.pageDown ? height
      : key.pageUp ? -height
      : 0;
    if (step === 0) return;
    if (focus === "functions") {
      setChosen(clamp(chosen + step, total));
      setScroll({ listing: 0, code: 0 });
    } else {
      const count = focus === "listing" ? length : code.length;
      setScroll({ ...scroll, [focus]: clamp(scroll[focus] + step, count) });
    }
  });

  const pane = (name: Pane) => (focus === name ? `${name} focused` : name);
  return (
    <Div className="screen">
      <Div className="panes">
        <Div className={pane("functions")}>
          <Span className="title">Functions ({total})</Span>
          {page.map((row, index) => (
            <Span key={row.address} className={first + index === chosen ? "selected" : "line"}>
              {row.address} {row.name}
            </Span>
          ))}
        </Div>
        <Div className={pane("listing")}>
          <Span className="title">Listing</Span>
          {listing.map((row) => (
            <Span key={row.address} className="line">
              <Span className="address">{row.address}</Span> {row.text}
            </Span>
          ))}
        </Div>
        <Div className={pane("code")}>
          <Span className="title">C</Span>
          {code.length === 0 && <Span className="status">not decompiled yet: run ouro decompile</Span>}
          {code.slice(scroll.code, scroll.code + height).map((line, index) => (
            <Span key={scroll.code + index} className="line">
              {line || " "}
            </Span>
          ))}
        </Div>
      </Div>
      <Span className="status">tab: next pane   up/down, j/k, page up/down: move   q: quit</Span>
    </Div>
  );
}
