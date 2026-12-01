// The Markdown pipeline of the frontend that a pinned Home Assistant series uses, rebuilt with the
// same libraries, on the cards the dashboard's contract test renders with the hostile corpus
// (docs/testing.md, "The dashboard in the frontend's Markdown pipeline"; ADR 0034). From the
// frontend's sources at each version in WORKERS:
//   src/resources/markdown-worker.ts: the allow list, each token filtered on its own, tables
//   wrapped in a <div>, and since 20261028.4 <picture> and <source> with a checked srcset
//   src/components/ha-markdown-element.ts: marked with breaks and gfm
//   src/panels/lovelace/cards/hui-markdown-card.ts: <ha-markdown breaks>, without rewriteUrl, so
//   no relative URLs and no SVG
// with marked and xss at the versions of the frontend's package.json, from the series' lock.
//
// Usage: node home-assistant/tests/markdown_pipeline.mjs <folder> <outputs.json>...
// <folder> holds the series' package.json, which names its frontend, and the node_modules that
// `npm ci` installed from its package-lock.json. Exits 1 when a card's HTML holds an element its
// Markdown did not hold as raw HTML, or a URL attribute that the template did not write.
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { join, resolve } from "node:path";
import { pathToFileURL } from "node:url";

// what each frontend adds to xss's default allow list for a Markdown card
const WORKERS = {
  "20260930.4": {},
  "20261028.4": { picture: [], source: ["src", "srcset", "sizes", "media", "type"] },
};
const URL_ATTRIBUTES = new Set([
  "href", "src", "srcset", "poster", "data", "action", "formaction", "cite", "background",
  "xlink:href", "ping", "longdesc", "manifest", "icon", "codebase", "archive", "lowsrc", "dynsrc",
]);

const [folder, ...inputs] = process.argv.slice(2);
if (!folder || inputs.length === 0) {
  console.error("usage: node markdown_pipeline.mjs <folder> <outputs.json>...");
  process.exit(2);
}
const root = resolve(folder);
const { frontend } = JSON.parse(readFileSync(join(root, "package.json"), "utf-8"));
if (!(frontend in WORKERS)) {
  console.error(`no allow list for frontend ${frontend}: compare its markdown-worker.ts`);
  process.exit(2);
}
const modules = join(root, "node_modules");
const { marked } = await import(pathToFileURL(join(modules, "marked", "lib", "marked.esm.js")).href);
const xss = createRequire(join(modules, "/"))("xss");
const { escapeAttrValue, filterXSS, friendlyAttrValue, getDefaultWhiteList, safeAttrValue } = xss;

const defaults = getDefaultWhiteList();
const whiteList = {
  ...defaults,
  table: [...(defaults.table ?? []), "role"],
  input: ["type", "disabled", "checked"],
  ...WORKERS[frontend],
  "ha-icon": ["icon"],
  "ha-svg-icon": ["path"],
  "ha-alert": ["alert-type", "title"],
  "ha-qr-code": ["data", "scale", "width", "margin", "error-correction-level", "center-image"],
};
marked.setOptions({ breaks: true, gfm: true });
marked.use({
  renderer: {
    table(...args) {
      return `<div>${new marked.Renderer().table.apply(this, args)}</div>`; // as the worker wraps it
    },
  },
});

// the worker's sanitizeSrcset (20261028.4): every part between commas and spaces a descriptor or
// a URL xss would keep in an img's src
const cssFilter = { process: (css) => css };
const srcset = (value) => {
  const decoded = friendlyAttrValue(value).replace(/&amp;/g, "&");
  const allowed = decoded
    .split(/[\s,]+/)
    .every(
      (part) =>
        !part ||
        /^\d+(?:\.\d+)?[wx]$/.test(part) ||
        (friendlyAttrValue(part) === part && safeAttrValue("img", "src", part, cssFilter) !== "")
    );
  return allowed ? `srcset="${escapeAttrValue(decoded.replace(/&/g, "&amp;"))}"` : "";
};

const render = (content) =>
  marked
    .lexer(content)
    .map((token) =>
      filterXSS(marked.parser([token]), {
        whiteList,
        onTagAttr: (tag, name, value) => {
          if (tag === "input") {
            const kept = (name === "type" && value === "checkbox") || name === "checked" || name === "disabled";
            return kept ? undefined : "";
          }
          if (tag === "source" && name === "srcset" && "source" in whiteList) {
            return srcset(value);
          }
          return undefined;
        },
      })
    )
    .join("");

// the opening tags of a piece of HTML, each with its URL attributes as the browser reads them
const elements = (html) =>
  [...html.matchAll(/<([a-zA-Z][\w:-]*)([^>]*)>/g)].map(([, tag, attributes]) => ({
    tag: tag.toLowerCase(),
    urls: [...attributes.matchAll(/([^\s"'>\/=]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+)))?/g)]
      .filter(([, name]) => URL_ATTRIBUTES.has(name.toLowerCase()))
      .map(([, name, ...value]) => `${name.toLowerCase()}=${friendlyAttrValue(value.join(""))}`),
  }));

// what a card's HTML holds that its Markdown did not hold as raw HTML
const findings = (markdown, html) => {
  const raw = [];
  marked.walkTokens(marked.lexer(markdown), (token) => {
    if (token.type === "html") raw.push(token.raw);
  });
  const held = elements(raw.join(""));
  const left = new Map();
  for (const { tag } of held) left.set(tag, (left.get(tag) ?? 0) + 1);
  const written = new Set(held.flatMap(({ tag, urls }) => urls.map((url) => `${tag} ${url}`)));
  const found = [];
  for (const { tag, urls } of elements(html)) {
    left.set(tag, (left.get(tag) ?? 0) - 1);
    if (left.get(tag) < 0) found.push(`<${tag}>`);
    found.push(...urls.filter((url) => !written.has(`${tag} ${url}`)).map((url) => `<${tag} ${url}>`));
  }
  return { found, held: held.length };
};

let failed = false;
for (const input of inputs) {
  const cards = JSON.parse(readFileSync(input, "utf-8"));
  const totals = { cards: 0, elements: 0, a: 0, img: 0, "ha-alert": 0 };
  for (const [name, markdown] of Object.entries(cards)) {
    const html = render(markdown);
    const { found, held } = findings(markdown, html);
    totals.cards += 1;
    totals.elements += held;
    for (const { tag } of elements(html)) if (tag in totals) totals[tag] += 1;
    if (found.length) {
      failed = true;
      console.log(`${input}: ${name.slice(0, 60)}: ${found.join(", ")}`);
    }
  }
  console.log(`${input}: frontend ${frontend}: ${JSON.stringify(totals)}`);
  failed ||= totals.cards === 0;
}
process.exit(failed ? 1 : 0);
