import {act, actions, asyncButton, field, formDialog, grid, h, icon, modal, notice, refresh, repeater} from "./ui.js";

const note = text => h("p", {class:"iam-hint"}, text);
const entry = id => "portal:app:" + id;

export function rolePicker(data, selected, focus) {
    const help = data.explanations;
    const search = h("input", {class:"standalone", type:"search", placeholder:"Найти роль или приложение", "aria-label":"Поиск прав"});
    const root = h("div", {class:"iam-categories"}, search);
    const blocks = [];
    const reads = [];
    let target;
    function category(title, ids, children, read, expanded = false) {
        const count = h("span", {class:"iam-badge"});
        const block = h("details", {open:expanded}, h("summary", {}, title, " ", count), children);
        const choices = children.className === "checks" ? children : null;
        function update() {
            const direct = read().length;
            const inherited = choices ? Array.from(choices.querySelectorAll("input:checked"))
                .filter(input => input.disabled).length : 0;
            count.textContent = (direct + inherited) + " / " + ids.length;
            count.title = inherited ? "Назначено напрямую · " + direct + ", через роли · " + inherited : "";
        }
        block.addEventListener("change", update);
        update();
        reads.push(read);
        root.append(block);
        blocks.push({block, title, ids, choices, update});
        return block;
    }
    for (const [name, ids] of Object.entries(help.categories)) {
        const choices = Object.fromEntries(ids.map(id => [id, data.roles[id]]));
        const list = field(name, "many", selected, {choices, descriptions:help.roles});
        // Inherited boxes are display-only. Persist just the group's own assignments.
        const direct = () => Array.from(list.control.querySelectorAll("input:checked"))
            .filter(input => !input.disabled).map(input => input.value);
        category(name, ids, list.control, direct, !focus && name === "Работа в портале");
    }
    const appsHeading = h("h4", {}, "Приложения");
    root.append(appsHeading);
    for (const [slug, app] of Object.entries(data.applications)) {
        const key = entry(slug);
        const ids = app.actions.map(op => key + ":" + op.id);
        const login = field("Разрешить вход", "check", selected.includes(key), {description:app.description});
        const ops = field("Разрешённые действия", "many", selected, {
            choices:Object.fromEntries(app.actions.map((op,i) => [ids[i],op.name])), descriptions:help.roles});
        function update() { ops.el.hidden = !login.read() || !ids.length; }
        update();
        login.control.addEventListener("change", update);
        const title = app.name + (app.enabled ? "" : " · отключено");
        const block = category(title, [key,...ids], [login.el, ops.el],
            () => login.read() ? [key,...ops.read()] : [], focus === slug);
        block.className = "iam-app-group";
        if (focus === slug) target = block;
    }
    const empty = note("Совпадений нет");
    empty.hidden = true;
    root.append(empty);
    search.addEventListener("keydown", e => { if (e.key === "Enter") e.preventDefault(); });
    let previousOpen;
    search.addEventListener("input", () => {
        const q = search.value.trim().toLocaleLowerCase();
        if (q && !previousOpen) previousOpen = new Set(blocks.filter(({block}) => block.open).map(b => b.block));
        for (const {block,title,ids,choices} of blocks) {
            const whole = title.toLocaleLowerCase().includes(q);
            const matches = ids.map(id => whole || (data.roles[id] + " " + help.roles[id]).toLocaleLowerCase().includes(q));
            if (choices) Array.from(choices.children).forEach((label,i) => { label.hidden = !matches[i]; });
            block.hidden = !matches.some(Boolean);
            if (q && !block.hidden) block.open = true;
            if (!q && previousOpen) block.open = previousOpen.has(block);
        }
        if (!q) previousOpen = null;
        appsHeading.hidden = !blocks.some(({block}) => block.className === "iam-app-group" && !block.hidden);
        empty.hidden = blocks.some(({block}) => !block.hidden);
    });
    if (target) requestAnimationFrame(() => target.scrollIntoView({block:"center"}));
    return {el:root, control:root, read:() => reads.flatMap(read => read()),
        refreshCounts:() => blocks.forEach(item => item.update())};
}

function showSecret(result) {
    if (!result.gateway_key) { notice("Настройки сохранены"); refresh(); return; }
    const secret = h("textarea", {readonly:true, class:"standalone", "aria-label":"Ключ шлюза", value:result.gateway_key});
    modal("Ключ шлюза · " + result.id, h("div", {}, note("Скопируйте ключ сейчас. Передайте его серверу приложения в защищённой настройке X-Gateway-Key. Повторный просмотр недоступен."),
        secret, navigator.clipboard && asyncButton("Скопировать", async () => {
            await navigator.clipboard.writeText(secret.value);
            notice("Ключ скопирован");
        }, "primary"), note("После подключения откройте группу и включите вход в приложение.")), false, refresh);
}

function code(label, value, example) {
    const input = field(label, "text", value, {required:true, placeholder:example, hint:"До 48 символов. Строчные латинские буквы, цифры и дефис. Начните с буквы."});
    input.control.readOnly = !!value;
    input.control.maxLength = 48;
    return input;
}

export function appDialog(data, save, id = "") {
    const app = data.applications[id];
    const slug = code("Код приложения", id, "reports");
    const name = field("Название", "text", app?.name, {required:true, placeholder:"Отчёты"});
    const origin = field("Адрес шлюза", "url", app?.origin,
        {required:true, wide:true, placeholder:"https://reports.example.org", hint:"Отдельный HTTPS-домен без пути. Код и адрес закрепляются при создании."});
    origin.control.readOnly = !!app;
    const description = field("Что даёт вход", "textlong", app?.description,
        {required:true, wide:true, placeholder:"Просматривать отчёты своего направления"});
    const active = field("Включить приложение", "check", app?.enabled ?? true,
        {hint:"При отключении сеансы шлюза отзываются. Назначения в группах сохраняются."});
    const ops = repeater("Дополнительные права", "Добавить действие", app?.actions, item => ({
        id:code("Код действия", item.id, "export"),
        name:field("Название", "text", item.name, {required:true, placeholder:"Экспорт"}),
        description:field("Что разрешает", "textlong", item.description, {required:true, placeholder:"Скачивать данные в CSV"})
    }));
    formDialog(app ? app.name : "Подключить приложение", [
        note("Портал создаст категорию прав во всех группах. Шлюз сервиса должен поддерживать проверку IAM и проверять коды действий перед выполнением."),
        grid(slug, name, origin, description), ops.el, active.el
    ], key => save(data, "application.save", {id:slug.read(), name:name.read(), origin:origin.read(),
        description:description.read(), actions:ops.read(), enabled:active.read(), version:app?.version || 0}, key),
    app ? "Сохранить" : "Создать и получить ключ", {wide:true, after:showSecret});
}

export function appRow(data, [id, app], save, editGroup) {
    const groups = Object.entries(data.groups).sort((a,b) => a[1].name.localeCompare(b[1].name,"ru"));
    const assignments = groups.filter(([,g]) => g.roles.includes(entry(id)));
    const group = field("Настроить группу", "select", "", {choices:{"":"Выберите группу",
        ...Object.fromEntries(groups.map(([key,g]) => [key,g.name]))}});
    const configure = act("Открыть права", () => editGroup(data, group.read(), id), "small primary");
    configure.disabled = true;
    group.control.addEventListener("change", () => { configure.disabled = !group.read(); });
    const rotate = () => formDialog("Заменить ключ · " + app.name, [
        note("Предыдущий ключ и активные сеансы шлюза перестанут действовать. Установите новый ключ на сервере приложения.")
    ], key => save(data, "application.rotate", {id, version:app.version}, key),
    "Заменить ключ", {danger:true, after:showSecret});
    const mark = id === "fusion" ? "equipment" : id === "bambuddy" ? "print" : "grid";
    const access = assignments.map(([key, g]) => {
        const names = app.actions.filter(op => g.roles.includes(entry(id) + ":" + op.id)).map(op => op.name);
        const title = [g.name, ...names].join(" · ");
        return h("button", {type:"button", title:"Изменить права · " + title,
            onclick:() => editGroup(data, key, id)}, title);
    });
    const card = h("article", {class:"iam-application", "aria-label":app.name},
        h("header", {},
            h("span", {class:"app-symbol " + mark}, icon(mark)),
            h("div", {}, h("h3", {}, app.name),
                h("small", {}, app.origin?.replace(/^https:\/\//, "") || "Адрес задаётся при установке")),
            h("span", {class:"app-status" + (app.enabled ? "" : " off")},
                app.enabled ? "Включено" : "Отключено")),
        h("p", {}, app.description),
        app.actions.length > 0 && h("details", {class:"app-operations"},
            h("summary", {}, "Действия в приложении · " + app.actions.length),
            h("dl", {}, app.actions.map(op => [h("dt", {}, op.name, " · ", h("code", {}, op.id)),
                h("dd", {}, op.description)]))),
        h("div", {class:"app-access"}, h("h4", {}, "Вход через группы · " + assignments.length),
            access.length ? h("div", {class:"app-groups"}, access) : h("small", {}, "Группы пока не назначены")),
        h("footer", {}, group.control, configure,
            !app.builtin && h("div", {class:"app-manage"},
                act("Настройки", () => appDialog(data, save, id), "small subtle", "settings"),
                act("Заменить ключ", rotate, "small subtle", "key"))));
    return card;
}
