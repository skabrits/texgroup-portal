// Run with node tests/assistant-render.mjs. No browser globals or external packages required.
import assert from "node:assert/strict";
import {passiveText, richText} from "../portal/static/markdown.js";

class Element {
    constructor(name) { this.tag = name; this.attrs = {}; this.children = []; }
    setAttribute(k, v) { this.attrs[k] = v; }
    append(...children) { this.children.push(...children.map(c => typeof c === "string" ? document.createTextNode(c) : c)); }
    replaceChildren(...children) { this.children = children; }
    nodes() { return [this, ...this.children.flatMap(child => child.nodes())]; }
}
globalThis.Node = Element;
globalThis.document = {
    createElement: name => new Element(name),
    createTextNode: text => Object.assign(new Element("#text"), {text})
};
const hostile = [
    "## План", "", "**Звук** и <b>свет</b> с `code`.", "",
    "1. Подготовить", "2. Включить", "",
    "| Имя | Статус |", "|---|---|", "| Зал | Готов |", "",
    "[click](javascript:alert) [remote](https://example.org) [internal](#/iam) [api](/api/v1/me)",
    "![external](https://example.org/pixel) <a href='/auth/login'>go</a>",
    "<form action='/api/v1/agent/decision'><button>Подтвердить</button></form>",
    "<svg onload=alert(1)><use href='https://example.org'/></svg>",
    "<img onerror='alert(1)' src='https://example.org/'>",
    "<script>alert(1)</script><style>body{color:red}</style>"
].join("\n");
const nodes = passiveText(hostile).nodes();
const tags = new Set(nodes.map(n => n.tag));
for (const tag of ["ol", "h4", "table", "strong", "li", "code"]) assert(tags.has(tag), tag);
assert.equal(nodes.filter(n => n.tag === "strong").length, 2);
for (const tag of ["a", "button", "img", "svg", "form", "script", "style", "iframe", "input"]) {
    assert(!tags.has(tag), tag);
}
for (const node of nodes) {
    assert(!Object.keys(node.attrs).some(k => /^(src|href|on|form|style)/.test(k)));
}
assert(richText("[wiki](#/guide)").nodes().some(n => n.attrs.href === "#/guide"));
console.log("OK Markdown, HTML, noninteractive model output, wiki links");
