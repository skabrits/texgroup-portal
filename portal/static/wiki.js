import { session, h, link, url, nav, api, icon, field, grid, act, actions, asyncButton,
    modal, formDialog, notice, refresh, when, empty } from "./ui.js";
import {drivePicker} from "./drive.js";
import { richText } from "./markdown.js";

export const topics = {
    drive: "drive-files", support: "task-visibility", board: "task-visibility", tasks: "task-visibility", timeline: "planning", equipment: "qr", rooms: "catalog",
    bookings: "reserve", movements: "inventory", requests: "request", calendar: "organizing",
    messages: "discuss", events: "organizing", series: "rehearsal", archive: "rehearsal",
    documents: "finance", purchases: "finance", compensations: "finance", profile: "telegram",
    iam: "access", guide: "editing", roster: "team-profiles"
};

export function helpLink(page) {
    if (!session.me.wiki?.guide) return null;
    const dev = session.me.wiki.dev && ["sources", "external", "jobs", "dev"].includes(page);
    const dest = dev ? url("dev", page === "jobs" ? "delivery" : page === "dev" ? "wiki" : "sources")
        : topics[page] ? url("guide", topics[page]) : url("tour");
    return h("a", {href: dest, class: "btn icon", title: "Помощь по разделу",
        "aria-label": "Помощь по разделу"}, icon("help"));
}

function hierarchy(tree, current) {
    const byId = new Map(tree.map(node => [node.id, node]));
    const children = new Map();
    for (const node of tree) {
        if (!children.has(node.parent)) children.set(node.parent, []);
        children.get(node.parent).push(node);
    }
    function path(id) {
        const crumbs = [];
        for (let row = byId.get(id); row; row = byId.get(row.parent)) crumbs.unshift(row);
        return crumbs;
    }
    return {tree, children, path, trail: path(current)};
}

function contents(space, index, current) {
    const active = new Set(index.trail.map(row => row.id));
    function branch(node) {
        const here = node.id === current;
        const item = h("a", {href:url(space, node.id), "aria-current":here ? "page" : null}, node.title);
        const nested = index.children.get(node.id);
        if (!nested) return h("div", {class:"leaf"}, item);
        return h("details", {open:active.has(node.id)}, h("summary", {}, item),
            h("div", {class:"subtree"}, nested.map(branch)));
    }
    return h("nav", {class:"wiki-tree", "aria-label":"Страницы раздела"},
        index.children.get(null).map(branch));
}

function library(space, index, current) {
    const tree = contents(space, index, current);
    const results = h("div", {class:"wiki-results", "aria-live":"polite"});
    const input = h("input", {type:"search", class:"standalone", placeholder:"Найти страницу или текст",
        "aria-label":"Поиск по базе знаний", maxlength:160});
    let timer, sequence = 0;
    input.addEventListener("input", () => {
        clearTimeout(timer);
        const request = ++sequence;
        const q = input.value.trim();
        tree.hidden = !!q;
        results.replaceChildren();
        if (!q) return;
        timer = setTimeout(async () => {
            try {
                const rows = await api("/api/v1/wiki/" + space + "/search?q=" + encodeURIComponent(q));
                if (request !== sequence) return;
                results.replaceChildren(...rows.map(row => h("a", {href:url(space, row.id)},
                    h("strong", {}, row.title), h("small", {}, row.snippet))));
                if (!rows.length) results.textContent = "Совпадений нет. Попробуйте другое слово.";
            } catch (error) {
                if (request === sequence) results.textContent = error.message;
            }
        }, 180);
    });
    return h("details", {class:"wiki-nav", open: !matchMedia("(max-width: 840px)").matches},
        h("summary", {}, "Поиск и разделы"), input, tree, results);
}

function pageEditor(space, data, index, create, previous = null) {
    const {page, rights} = data;
    const value = previous || (create ? {} : page);
    const title = field("Заголовок", "text", value.title || "", {required:true, placeholder:"Например, Настройка микрофона"});
    title.control.maxLength = 160;
    const choices = {"": "Верхний уровень"};
    for (const node of index.tree) {
        const path = index.path(node.id);
        if (create || !path.some(row => row.id === page.id)) {
            choices[node.id] = path.map(row => row.title).join(" / ");
        }
    }
    const parent = field("Родительская страница", "select", create ? page.id : page.parent, {choices});
    if (!create && (page.id === rights.home || previous)) parent.control.disabled = true;
    const body = field("Текст страницы", "textlong", value.body || "",
        {placeholder:"Напишите инструкцию или оставьте пустой раздел для дочерних страниц."});
    const area = body.control;
    area.maxLength = 100000;
    function insert(left, right, example) {
        const start = area.selectionStart, end = area.selectionEnd;
        const text = area.value.slice(start, end) || example;
        area.setRangeText(left + text + right, start, end);
        area.focus();
        area.setSelectionRange(start + left.length, start + left.length + text.length);
    }
    const tools = actions(
        act("Раздел", () => insert("\n## ", "\n", "Заголовок"), "small"),
        act("Подраздел", () => insert("\n### ", "\n", "Подзаголовок"), "small"),
        act("Жирный", () => insert("**", "**", "Текст"), "small"),
        act("Список", () => insert("\n- ", "\n", "Пункт"), "small"),
        act("Ссылка", () => insert("[", "](https://)", "Название"), "small"),
        drivePicker(route => insert("[", "](" + route + ")", "Открыть материал")),
        act("Код", () => insert("\n```\n", "\n```\n", "Код"), "small"));
    const preview = h("div", {class:"wiki-preview", hidden:true});
    const toggle = act("Предпросмотр", () => {
        preview.hidden = !preview.hidden;
        body.el.hidden = tools.hidden = !preview.hidden;
        toggle.textContent = preview.hidden ? "Предпросмотр" : "К тексту";
        if (!preview.hidden) preview.replaceChildren(h("h2", {}, title.read()), richText(area.value));
    }, "small");
    const edit = create ? {} : {id:page.id, version:page.version};
    formDialog(create ? "Новая страница" : previous ? "Восстановить текст" : "Изменить страницу", [
        previous && h("p", {}, "Версия " + previous.version + " будет сохранена как новая редакция в текущем разделе."),
        h("div", {class:"wiki-editor"}, grid(title, parent), actions(toggle, tools), body.el, preview)
    ], key => api("/api/v1/wiki/" + space, {method:"POST", body:{
        key, ...edit, parent:parent.read() || null, title:title.read(), body:area.value
    }}), "Сохранить", {wide:true, after: result => {
        notice("Страница сохранена · версия " + result.version);
        if (location.hash === url(space, result.id)) refresh();
        else nav(space, result.id);
    }});
}

function revisions(space, data, index) {
    const {page, history, rights} = data;
    const view = h("div", {class:"wiki-preview"});
    const list = h("div", {class:"wiki-versions"}, history.map(entry => {
        const label = "Версия " + entry.version + " · " + when(entry.at) + " · " + (entry.author || "TeXgroup");
        if (entry.version === page.version) return h("div", {}, label + " · текущая");
        return asyncButton(label, async () => {
            const result = await api("/api/v1/wiki/" + space + "?page=" + page.id + "&version=" + entry.version);
            if (!view.isConnected) return;
            view.replaceChildren(h("h3", {}, result.previous.title), h("p", {class:"muted"}, label),
                richText(result.previous.body));
            if (rights.edit) view.append(act("Восстановить текст",
                () => pageEditor(space, data, index, false, result.previous), "primary"));
            view.scrollIntoView({block:"nearest"});
        }, "small");
    }));
    modal("История страницы", h("div", {class:"wiki-log"}, list, view), true);
}

function outline(article) {
    const headings = [...article.querySelectorAll("h3,h4,h5")];
    if (headings.length < 2) return null;
    return h("details", {class:"wiki-outline"}, h("summary", {}, "На этой странице"),
        headings.map(heading => act(heading.textContent, () => {
            heading.tabIndex = -1;
            heading.focus({preventScroll:true});
            heading.scrollIntoView({block:"start"});
        }, "small subtle")));
}

export async function wikiPage(space, id) {
    const data = await api("/api/v1/wiki/" + space + "?page=" + encodeURIComponent(id));
    const {page, rights} = data;
    const index = hierarchy(data.tree, page.id);
    const children = index.children.get(page.id) || [];
    const article = richText(page.body);
    const heading = space === "guide" ? "Инструкции" : "Разработчикам";
    const crumbs = index.trail.slice(0,-1).map(row => [link(row.title, space, row.id), icon("right")]);
    return [
        h("div", {class:"wiki-tabs"},
            h("nav", {"aria-label":"База знаний"},
                link("Обучение", "tour"),
                link("Пользователям", "guide", "", space === "guide" ? "here" : ""),
                session.me.wiki.dev && link("Разработчикам", "dev", "", space === "dev" ? "here" : "")),
            rights.create && act("Новая страница", () => pageEditor(space, data, index, true), "primary", "plus")),
        h("div", {class:"wiki-layout"}, library(space, index, page.id),
            h("article", {class:"wiki-article"},
                h("nav", {class:"wiki-crumbs", "aria-label":"Путь к странице"}, link(heading, space), icon("right"), crumbs, page.title),
                h("h1", {}, page.title),
                h("div", {class:"wiki-meta"},
                    h("span", {}, (page.author || "TeXgroup") + " · версия " + page.version + " · " + when(page.updated)),
                    actions(rights.edit && act("Изменить", () => pageEditor(space, data, index, false), "small", "edit"),
                        act("История", () => revisions(space, data, index), "small", "clock"))),
                outline(article), article,
                !page.body && !children.length && empty("Раздел пока пуст"),
                children.length > 0 && h("section", {class:"wiki-children"}, h("h2", {}, "Подразделы"),
                    children.map(row => h("a", {href:url(space,row.id)}, icon("file"), row.title, icon("right"))))))
    ];
}
