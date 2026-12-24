import { marked } from "./vendor/marked.esm.js";
import { h } from "./ui.js";
export function richText(value, {passive = false} = {}) {
    const root = h("div", {
        class: "rich-text"
    });
    let remaining = 8000;
    let tooDeep = false;
    function tokens(list, depth = 0) {
        if (depth > 24) {
            tooDeep = true;
            return [];
        }
        const result = [];
        for (const token of list || []){
            if (--remaining < 0) break;
            const children = ()=>token.tokens ? tokens(token.tokens, depth + 1) : [
                    token.text || ""
                ];
            switch(token.type){
                case "space":
                    break;
                case "heading":
                    result.push(h("h" + Math.min(5, Math.max(3, token.depth + 2)), {}, children()));
                    break;
                case "text":
                case "escape":
                    result.push(...children());
                    break;
                case "paragraph":
                    result.push(h("p", {}, children()));
                    break;
                case "strong":
                    result.push(h("strong", {}, children()));
                    break;
                case "em":
                    result.push(h("em", {}, children()));
                    break;
                case "del":
                    result.push(h("del", {}, children()));
                    break;
                case "br":
                    result.push(h("br"));
                    break;
                case "hr":
                    result.push(h("hr"));
                    break;
                case "codespan":
                    result.push(h("code", {}, token.text));
                    break;
                case "code":
                    result.push(h("pre", {
                        class: "code"
                    }, h("code", {}, token.text)));
                    break;
                case "blockquote":
                    result.push(h("blockquote", {}, children()));
                    break;
                case "list":
                    result.push(h(token.ordered ? "ol" : "ul", token.ordered ? {
                        start: token.start
                    } : {}, token.items.map((item)=>h("li", {}, tokens(item.tokens, depth + 1)))));
                    break;
                case "image":
                    result.push(token.text || "");
                    break;
                case "link":
                    {
                        if (passive) {
                            result.push(...children());
                            break;
                        }
                        if (/^#\/[a-z]+(?:\/[a-zA-Z0-9_-]+)?$/.test(token.href) ||
                            ["/api/v1/me", "/api/v1/docs", "/api/v1/openapi.json"].includes(token.href)) {
                            result.push(h("a", {href:token.href, target:token.href.startsWith("/") ? "_blank" : null,
                                rel:"noopener noreferrer"}, children()));
                            break;
                        }
                        let href = null;
                        try {
                            const candidate = new URL(token.href);
                            if ([
                                "http:",
                                "https:"
                            ].includes(candidate.protocol)) href = candidate.href;
                        } catch  {}
                        if (href) result.push(h("a", {
                            href,
                            target: "_blank",
                            rel: "noopener noreferrer"
                        }, children()));
                        else result.push(...children());
                        break;
                    }
                case "table":
                    result.push(h("div", {
                        class: "table-scroll"
                    }, h("table", {
                        class: "data-table"
                    }, h("thead", {}, h("tr", {}, token.header.map((cell)=>h("th", {
                            scope: "col"
                        }, tokens(cell.tokens, depth + 1))))), h("tbody", {}, token.rows.map((row)=>h("tr", {}, row.map((cell)=>h("td", {}, tokens(cell.tokens, depth + 1)))))))));
                    break;
                default:
                    result.push(token.text || token.raw || "");
            }
        }
        return result;
    }
    root.append(...tokens(marked.lexer(String(value || ""), {
        gfm: true,
        breaks: true
    })));
    if (tooDeep || remaining < 0) {
        root.replaceChildren(h("pre", {class:"code"}, String(value || "")));
    }
    return root;
}

// Accept a small presentation-only HTML subset, without ever parsing a browser HTML document.
// Unknown tags (including any attributes) remain text. Never build a link from model output.
const tags = new Map([
    ["b", "**"], ["strong", "**"], ["i", "*"], ["em", "*"], ["del", "~~"], ["s", "~~"],
    ["code", "`"], ["pre", "\n```\n"], ["p", "\n\n"], ["br", "  \n"], ["ul", "\n"], ["ol", "\n"]
]);
function presentation(text) {
    return text.replace(/\x60\x60\x60[\s\S]*?(?:\x60\x60\x60|$)|\x60[^\x60\n]*\x60|<(\/?)([a-z0-9]+)\s*\/?>/gi,
        (raw, closing, name) => {
            if (!name) return raw;
            const tag = name.toLowerCase();
            if (tag === "li") return closing ? "\n" : "\n- ";
            if (tag === "blockquote") return closing ? "\n" : "\n> ";
            if (/^h[1-6]$/.test(tag)) return closing ? "\n\n" : "\n\n## ";
            return tags.get(tag) ?? raw;
        });
}

export function passiveText(value) {
    const text = String(value || "").slice(0, 26000);
    try {
        return richText(presentation(text), {passive:true});
    } catch {
        return h("div", {class:"help-answer"}, text);
    }
}
