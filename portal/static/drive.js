import {session, h, icon, act, actions, api, field, formDialog, grid, when, link, nav, panel,
    sectionHead, modal, notice, refresh, empty, url, asyncButton} from "./ui.js";

const endpoint = "/api/v1/drive";
const change = (action, row, fields = {}) => api(endpoint + "/change", {method:"POST",
    body:{action, id:row?.id, version:row?.version, ...fields}});
const size = bytes => bytes < 1024 ? bytes + " Б" : bytes < 1024**2 ? Math.ceil(bytes / 1024) + " КиБ"
    : (bytes / 1024**2).toLocaleString("ru", {maximumFractionDigits:1}) + " МиБ";
const download = (row, revision = row.revision) => h("a", {class:"btn small", download:row.name,
    href:endpoint + "/" + row.id + "/download/" + revision}, "Скачать");
const order = (a, b) => Number(b.kind === "folder") - Number(a.kind === "folder") || a.name.localeCompare(b.name, "ru");

function tree(items) {
    const index = new Map(items.map(row => [row.id, row]));
    function path(row) {
        const trail = [];
        for (let node = row; node; node = index.get(node.parent)) trail.unshift(node);
        return trail;
    }
    return {index, path, label:row => path(row).map(r => r.name).join(" / ")};
}

async function copyLink(row, markdown = false) {
    const route = url("drive", row.id);
    const value = markdown ? "[Открыть материал](" + route + ")" : location.origin + "/" + route;
    try {
        await navigator.clipboard.writeText(value);
        notice("Ссылка скопирована. Доступ проверяется при открытии.");
    } catch {
        const box = h("textarea", {readOnly:true, "aria-label":"Ссылка", value});
        modal("Скопируйте ссылку", box);
        box.select();
    }
}

function share(row) {
    const readers = field("Читатели", "many", row.readers, {choices:session.me.iam_groups,
        hint:"Могут скачивать текущую и предыдущие версии."});
    const editors = field("Редакторы", "many", row.editors, {choices:session.me.iam_groups,
        hint:"С правом записи могут добавлять, менять и перемещать в корзину."});
    formDialog("Доступ · " + row.name, [
        h("p", {}, "Доступ действует на всё содержимое и историю. Отмените выбор всех групп, чтобы оставить доступ только себе."),
        grid(readers, editors)
    ], () => change("share", row, {readers:readers.read(), editors:editors.read()}), "Сохранить доступ", {wide:true});
}

function editName(action, row, parent = "") {
    const title = field("Название", "text", row?.name || "", {required:true});
    const labels = {rename:"Переименовать", folder:"Новая папка", restore:"Восстановить из корзины"};
    formDialog(labels[action], title.el, () => change(action, row, {name:title.read(), parent}));
}

function move(row, items, directory) {
    const root = directory.index.get(row.root);
    const personal = !root.shared && root.owner === session.me.id;
    const choices = personal ? {"":"Мой диск"} : {};
    for (const entry of items) {
        if (entry.kind !== "folder" || entry.removed || !entry.write || directory.path(entry).includes(row)) continue;
        if (entry.root === root.id || (personal && !entry.shared)) choices[entry.id] = directory.label(entry);
    }
    const destination = field("Папка назначения", "select", row.parent, {choices,
        hint:"Общие материалы перемещаются в пределах той же общей папки."});
    formDialog("Переместить · " + row.name, destination.el,
        () => change("move", row, {parent:destination.read()}), "Переместить");
}

function trash(row, current) {
    formDialog("В корзину · " + row.name, h("p", {}, "Ссылка перестанет открываться до восстановления. " +
        (row.kind === "folder" ? "Переместится вся папка с содержимым." : "Версии сохранятся.")),
        () => change("trash", row), "В корзину", {danger:true, after:() => {
            if (current === row.id) nav("drive", row.parent);
            else refresh();
        }});
}

function uploadButton(parent, limit, currentFile, shared) {
    const input = h("input", {type:"file", multiple:!currentFile, hidden:true});
    const label = currentFile ? "Новая версия" : "Загрузить";
    const button = act(label, () => input.click(), "primary", "plus");
    const progress = h("span", {class:"tiny", role:"status"});
    input.onchange = async () => {
        const files = Array.from(input.files);
        if (!files.length) return;
        const failed = [];
        button.disabled = true;
        for (const [i, file] of files.entries()) {
            progress.textContent = (i+1) + " / " + files.length + " · " + file.name;
            const query = new URLSearchParams(currentFile ? {item:currentFile.id, version:currentFile.version}
                : {parent, name:file.name});
            try {
                if (file.size > limit) throw Error("Максимум " + size(limit));
                await api(endpoint + "/upload?" + query, {method:"POST", body:file, headers:{"Content-Type":"application/octet-stream"}});
            } catch (error) {
                failed.push(file.name + " · " + error.message);
            }
        }
        input.value = "";
        progress.textContent = "";
        button.disabled = false;
        if (!button.isConnected) return;
        if (failed.length) modal("Не удалось загрузить", failed.map(msg => h("p", {}, msg)), false, refresh);
        else {
            notice(currentFile ? "Версия добавлена" : "Загружено файлов · " + files.length);
            refresh();
        }
    };
    return h("div", {class:"actions"}, input, button, shared && h("small", {}, "Общий доступ"), progress);
}

export async function drivePage(id) {
    const trashView = id === "trash";
    const {items, limit, history} = await api(endpoint + (id && !trashView ? "?item=" + encodeURIComponent(id) : ""));
    const directory = tree(items);
    const current = directory.index.get(id);
    const file = current?.kind === "file";
    const write = current ? current.write : session.me.drive.includes("drive.write");
    const crumb = h("nav", {class:"wiki-crumbs", "aria-label":"Путь к файлу"}, link("Мой диск", "drive"),
        directory.path(current).map(r => [icon("right"), link(r.name, "drive", r.id)]));
    const tools = row => actions(
        row.kind === "file" && download(row),
        row.share && act("Доступ", () => share(row), "small", "user"),
        act("Ссылка", () => copyLink(row), "small"),
        act("Ещё", () => modal(row.name, actions(
            act("Ссылка для вики", () => copyLink(row, true)),
            row.write && act("Переименовать", () => editName("rename", row)),
            row.write && (!row.shared || row.parent) && act("Переместить", () => move(row, items, directory)),
            row.write && act("В корзину", () => trash(row, id), "danger")
        )), "small"));
    const heading = sectionHead(trashView ? "Корзина" : current?.name || "Диск",
        current ? crumb : trashView ? link("Мой диск", "drive") : "Личные файлы и материалы групп",
        !trashView && actions(!id && link("Корзина", "drive", "trash", "btn"),
            write && !file && act("Новая папка", () => editName("folder", null, id), "", "folder"),
            write && uploadButton(id, limit, file ? current : null, current?.shared)));
    const info = row => (row.kind === "file" ? size(row.bytes) + " · версия " + row.revision : "Папка")
        + " · " + when(row.updated) + (row.shared ? " · Общий доступ" : " · Личное") + (!row.write ? " · Только чтение" : "");
    const summary = current && h("div", {class:"drive-row"}, h("div", {class:"muted"}, info(current),
        current.parent && link("Доступ через папку «" + directory.index.get(current.root).name + "»", "drive", current.root, "drive-via")),
        tools(current));
    if (file) return [heading, panel("Файл", summary), panel("История версий", history.map(version =>
        h("div", {class:"drive-row"}, h("div", {}, h("strong", {}, "Версия " + version.revision + " · " + size(version.bytes)),
            h("div", {class:"tiny"}, when(version.created) + " · " + (version.author || "Участник"))),
            actions(download(current, version.revision), current.write && version.revision !== current.revision &&
                act("Восстановить", () => formDialog("Вернуть версию " + version.revision,
                    h("p", {}, "Версия будет сохранена как новая. Все предыдущие останутся в истории."),
                    () => change("revert", current, {revision:version.revision}), "Восстановить"), "small")))))];
    const list = h("div", {class:"drive-list"});
    const search = h("input", {type:"search", "aria-label":"Искать на Диске",
        placeholder:trashView ? "Искать в корзине" : "Поиск по всему Диску", oninput:draw});
    function draw() {
        const query = search.value.toLowerCase().trim();
        const rows = items.filter(r => !!r.removed === trashView &&
            (query ? r.name.toLowerCase().includes(query) : trashView || r.parent === id)).sort(order);
        list.replaceChildren();
        if (!rows.length) list.append(empty(query ? "Ничего не найдено" : trashView ? "Корзина пуста" : "Пока пусто",
            !query && !trashView && write ? "Загрузите файл или создайте папку." : ""));
        for (const row of rows) {
            const title = query || trashView ? directory.label(row) : row.name;
            list.append(h("div", {class:"drive-row"},
                h("div", {class:"drive-entry"}, icon(row.kind), h("div", {},
                    trashView ? h("strong", {}, title) : link(title, "drive", row.id),
                    h("div", {class:"tiny"}, info(row)))),
                trashView ? row.write && act("Восстановить", () => editName("restore", row), "small") : tools(row)));
        }
    }
    draw();
    return [heading, panel(null, [summary, search, list])];
}

// Inline picker keeps the parent editor and its unsaved text mounted.
export function drivePicker(onPick, filesOnly = false) {
    if (!session.me.drive?.includes("drive.read")) return null;
    const box = h("div", {class:"drive-picker", hidden:true});
    const open = asyncButton("С Диска", async () => {
        if (!box.hidden) { box.hidden = true; return; }
        const {items} = await api(endpoint);
        const directory = tree(items);
        const choices = items.filter(row => !row.removed && (!filesOnly || row.kind === "file")).sort(order);
        const search = h("input", {type:"search", placeholder:filesOnly ? "Найти файл" : "Найти файл или папку", oninput:draw});
        const results = h("div", {class:"drive-results"});
        function draw() {
            const query = search.value.toLowerCase().trim();
            results.replaceChildren();
            for (const row of choices) {
                const text = directory.label(row);
                if (text.toLowerCase().includes(query)) results.append(act(text, () => {
                    onPick(url("drive", row.id), row);
                    box.hidden = true;
                }, "small", row.kind));
            }
            if (!results.childElementCount) results.append(h("small", {}, "Нет доступных материалов"));
        }
        draw();
        box.replaceChildren(search, results, !filesOnly && h("small", {}, "Ссылка сохраняет ограничения Диска."));
        box.hidden = false;
        search.focus();
    }, "small", "folder");
    return h("div", {}, open, box);
}
