// Turns styles.scss into Ink properties, looked up by class name.

import { compile } from "sass";
import postcss from "postcss";

type Properties = Record<string, string | number | boolean>;

function value(text: string): string | number | boolean {
  if (text === "true" || text === "false") return text === "true";
  return /^-?\d+$/.test(text) ? Number(text) : text;
}

function load(): Map<string, Properties> {
  const css = compile(new URL("styles.scss", import.meta.url).pathname).css;
  const classes = new Map<string, Properties>();
  postcss.parse(css).walkRules((rule) => {
    const properties: Properties = {};
    rule.walkDecls((declaration) => {
      const name = declaration.prop.replace(/-(\w)/g, (_, letter: string) => letter.toUpperCase());
      properties[name] = value(declaration.value);
    });
    for (const selector of rule.selectors) {
      const name = selector.replace(/^\./, "");
      classes.set(name, { ...classes.get(name), ...properties });
    }
  });
  return classes;
}

const classes = load();

// The properties of the named classes, later names winning.
export function style(className: string): Properties {
  const merged: Properties = {};
  for (const name of className.split(/\s+/).filter(Boolean)) {
    const found = classes.get(name);
    if (found === undefined) throw new Error(`styles.scss has no class .${name}`);
    Object.assign(merged, found);
  }
  return merged;
}
