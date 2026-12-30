import {appDialog, appRow, rolePicker} from "./iam-apps.js";
import {directionManager} from "./task-access.js";
import { h, api, act, actions, session, asyncButton, explainPermission, labels, directions, modal, field, formDialog, grid, sectionHead, icon, empty, refresh, when, url, notice } from "./ui.js";

const endpoint = "/api/v1/iam";
const sorted = (obj, title) => Object.entries(obj).sort((a, b) => title(a).localeCompare(title(b), "ru"));
const small = (str) => h("small", {}, str);
const muted = (str) => h("p", { class: "iam-hint" }, str);
const badge = (text, kind = "") => h("span", { class: "iam-badge " + kind }, text);
const tags = (labels) => h("div", { class: "iam-tags" }, labels.length ? labels.map(x => badge(x)) : small("Нет назначений"));
const collection = (data, key) => data.collections[key] || "Коллекция " + key.slice(0, 8);
function account(data, key) {
    const user = data.observed.people[key] || {};
    return user.name ? user : {...user, name:data.people[key]?.name};
}
const initials = (name) => name.split(/\s+/).slice(0, 2).map(s => s[0]).join("").toUpperCase();
const groupChoices = (data, allowed) => Object.fromEntries(sorted(data.groups, ([, g]) => g.name)
    .filter(([key]) => !allowed || allowed.includes(key)).map(([key, g]) => [key, g.name]));

function save(data, action, body, key) {
    return api(endpoint + "/commands", {method: "POST", body: {key, revision: data.revision, action, data: body}});
}

function after(data, page) {
    return () => {
        notice(data.demo ? "Сохранено в деморежиме" : "Сохранено в портале. Идёт синхронизация.");
        const next = url("iam", page);
        if (location.hash === next) refresh();
        else location.hash = next;
    };
}

function groupsField(data, selected = [], action = "invite") {
    const picker = field("Группы", "many", selected, {choices: groupChoices(data, data.delegation?.[action]), wide: true});
    const preview = h("div", {class: "iam-preview", "aria-live": "polite"});
    function update() {
        const rows = picker.read().map(k => data.groups[k]);
        const resources = new Set(rows.flatMap(r => r.collections.map(v => collection(data, v.id))));
        const roles = new Set(rows.flatMap(r => r.roles.map(v => data.roles[v])));
        const actionNames = Object.assign({}, ...Object.values(data.operation_sections));
        const restrictions = rows.filter(group => group.operations || group.resources);
        preview.replaceChildren(
            small("Права через выбранные группы"),
            h("div", {}, "Портал · " + ([...roles].join(", ") || "без дополнительных ролей")),
            ...rows.filter(r => r.delegation).map(r => small("Делегировано управление приглашениями · " + r.name)),
            ...restrictions.map(group => h("details", {}, h("summary", {}, group.name + " · ограничения"),
                group.resources && small("Разделы · " + (group.resources.map(k => labels.kinds[k]).join(", ") || "нет")),
                group.operations && small("Действия · " + (group.operations.map(op => actionNames[op]).join(", ") || "только чтение")))),
            h("div", {}, "Vaultwarden · " + ([...resources].join(", ") || "без коллекций"))
        );
    }
    picker.control.addEventListener("change", update);
    update();
    return {...picker, preview};
}

function invitationName(value = "") {
    const name = field("Имя в списках", "text", value, {
        wide: true, placeholder: "Например, Иван Петров", hint: "Необязательно. Коллеги увидят это имя при выборе участника."
    });
    name.control.maxLength = 100;
    return name;
}

function invite(data) {
    const mail = field("Адрес OAuth", "email", "", {required: true, placeholder: "name@gmail.com"});
    const name = invitationName();
    const manual = field("Вход через", "select", "", {
        required: true, choices: {"": "Выберите сервис", ...Object.fromEntries(data.providers.map(name => [name, name]))}
    });
    const provider = h("div", {"aria-live": "polite"});
    let domain;
    function resolveProvider() {
        const next = mail.read().trim().toLowerCase().split("@")[1] || "";
        if (next === domain) return;
        domain = next;
        manual.control.value = "";
        if (Object.hasOwn(data.provider_domains, domain)) {
            provider.replaceChildren(h("div", {class: "field"}, h("span", {}, "Вход по домену"),
                h("strong", {}, data.provider_domains[domain])));
        } else if (/\.[a-z]{2,}$/.test(domain)) {
            provider.replaceChildren(manual.el);
        } else {
            provider.replaceChildren(muted("Сервис входа определится по адресу."));
        }
    }
    mail.control.addEventListener("input", resolveProvider);
    mail.control.addEventListener("change", resolveProvider);
    resolveProvider();
    const groups = groupsField(data);
    formDialog("Пригласить участника", [
        grid(mail, provider, name, groups), groups.preview,
        muted("Группы назначаются сразу. Портал также создаст приглашение в организацию Vaultwarden, даже если коллекции не выбраны. Вход через выбранный сервис действует до отзыва приглашения. Отправьте человеку адрес портала."),
        data.delegation && muted("Выберите хотя бы одну из порученных вам групп.")
    ], key => {
        resolveProvider();
        const body = {email: mail.read().trim(), groups: groups.read()};
        if (name.read().trim()) body.name = name.read().trim();
        if (manual.read()) body.source = manual.read();
        return save(data, "invite", body, key);
    },
    "Пригласить", {after: after(data, "pending")});
}

async function reviewRemoval(data, id, page) {
    const person = data.people[id];
    const check = await api(endpoint + "/removals/preview", {method: "POST", body: {id}});
    const {counts, blockers, plan} = check;
    const identity = h("strong", {}, person.email);
    const date = check.created && muted("Создано " + when(check.created));
    if (blockers.length) {
        modal("Удаление недоступно", h("div", {class: "form"}, identity, date,
            h("ul", {}, blockers.map(reason => h("li", {}, reason))),
            act("Вернуться", () => editPerson(data, id, page))));
        return;
    }
    const confirm = field("Повторите адрес для удаления", "email", "", {required: true});
    const extra = [counts.bio && "Bio", counts.signature && "зашифрованная подпись",
        counts.tokens > 0 && "ключи API · " + counts.tokens].filter(Boolean);
    formDialog("Удалить без восстановления?", [
        identity, date,
        h("p", {}, "Будут удалены профиль портала, учётная запись Authentik при наличии и приглашение в организацию Vaultwarden."),
        h("div", {}, "Личные файлы · " + counts.files + " · папки · " + counts.folders +
            " · версии · " + counts.versions + " · " + (counts.bytes / 1048576).toLocaleString("ru", {maximumFractionDigits: 2}) + " МиБ"),
        extra.length > 0 && muted("Также удаляются " + extra.join(", ")),
        muted("Сеансы закроются сразу. Для нового входа потребуется новое приглашение. В журнале сохранится факт удаления."),
        confirm.el
    ], () => api(endpoint + "/removals/confirm", {method: "POST", body: {id, plan, email: confirm.read()}}),
    "Удалить навсегда", {danger: true, after: () => {
        notice("Удаление принято. Результат появится в журнале Центра доступа.");
        refresh();
    }});
}

function editPerson(data, id, page) {
    const person = data.people[id], user = account(data, id);
    const name = !user.uuid && !data.delegation && invitationName(person.name);
    const groups = groupsField(data, person.groups, "membership");
    const details = [person.email, person.source, "ID " + id.slice(0, 8)].filter(Boolean);
    const direct = directRights(user);
    formDialog(user.name || "Приглашение", [
        muted(details.join(" · ")), name && name.el, groups.el, groups.preview,
        direct && muted("Отдельные права Vaultwarden · " + direct),
        (!data.delegation || person.pending_actions.includes("access")) &&
        act(person.enabled ? (user.uuid ? "Приостановить доступ" : "Отозвать приглашение") : "Возобновить доступ",
            () => confirmAccess(data, id, page), "iam-text"),
        !data.delegation && !data.demo && asyncButton("Удалить навсегда…", () => reviewRemoval(data, id, page), "iam-text danger")
    ], key => {
        const body = {id, groups: groups.read()};
        if (name && name.read().trim() !== (person.name || "")) body.name = name.read().trim();
        return save(data, "membership", body, key);
    }, name ? "Сохранить" : "Сохранить группы", {after: after(data, page)});
}

function confirmAccess(data, id, page) {
    const person = data.people[id], enabled = !person.enabled;
    const message = enabled ? "Разрешить OAuth и вернуть назначения групп?" :
        "Закрыть доступ через Google и Mail.ru во всех приложениях этого источника и убрать назначения управляемых групп? Отдельные права Vaultwarden и уже открытые сеансы требуют отдельной проверки.";
    formDialog(enabled ? "Возобновить доступ" : "Отозвать доступ", [
        h("strong", {}, person.email), h("p", {}, message)
    ], key => save(data, "access", {id, enabled}, key), enabled ? "Возобновить" : "Отозвать",
    {danger: !enabled, after: after(data, page)});
}

function directRights(user) {
    return [user.direct ? "прямых коллекций " + user.direct : "",
        user.role === 0 ? "владелец" : user.role === 1 ? "администратор" : "",
        user.all ? "полный доступ" : ""].filter(Boolean).join(", ");
}

function permissionPicker(data, selected) {
    const controls = [];
    const rows = sorted(data.collections, ([key]) => collection(data, key)).map(([id]) => {
        const current = selected.find(v => v.id === id);
        const options = {off: "Нет доступа", read: "Чтение", write: "Изменение", manage: "Управление"};
        const mode = !current ? "off" : current.manage ? "manage" : current.readOnly ? "read" : "write";
        const name = collection(data, id);
        const level = field(name, "select", mode, {choices: options});
        const hidden = field("Скрыть пароли", "check", current?.hidePasswords, {description:"Скрывает отображение пароля в клиенте. Автозаполнение остаётся доступным."});
        const note = h("span", {});
        const help = {off:"Группа не даёт прав на эту коллекцию.", read:"Просмотр записей без изменения.",
            write:"Просмотр и изменение записей.", manage:"Изменение записей и управление доступом к коллекции."};
        const update = () => {
            note.textContent = help[level.read()];
            hidden.control.disabled = ["off", "manage"].includes(level.read());
        };
        level.control.addEventListener("change", update);
        update();
        controls.push(() => {
            const value = level.read();
            if (value === "off") return [];
            if (current && mode === value && current.hidePasswords === hidden.read()) return [current];
            return [{id, readOnly: value === "read", hidePasswords: value !== "manage" && hidden.read(),
                manage: value === "manage"}];
        });
        return h("div", {class: "iam-grant"}, h("div", {title: id}, h("strong", {}, name),
            data.collections[id] && small(id.slice(0, 8))), explainPermission(level.control, name, note, level.control), hidden.el);
    });
    return {el: h("div", {class: "iam-matrix"}, rows), read: () => controls.flatMap(fn => fn())};
}

function operationPicker(data, roles, initial, resources) {
    const customize = field("Ограничить чтение по разделам", "check", resources != null, {
        description:"Выберите разделы, доступные по этой группе. Если снять раздел, его действия тоже отключатся. Другие группы могут дать к нему доступ."
    });
    const areas = h("div", {});
    let areaField;
    const kinds = () => new Set([...data.personal_resources, ...roles.read().flatMap(r => data.role_resources[r] || [])]);
    const currentAreas = new Set(resources ?? kinds());
    const readAreas = () => customize.read() ? areaField.read() : null;
    function drawAreas() {
        const names = Object.fromEntries([...kinds()].map(k => [k,labels.kinds[k]]));
        areaField = field("Доступные разделы", "many", [...currentAreas], {
            choices:names, descriptions:data.explanations.resources, hint:"Права на конкретные записи зависят от роли и направления."
        });
        areaField.control.addEventListener("change", e => {
            if (e.target.checked) currentAreas.add(e.target.value);
            else currentAreas.delete(e.target.value);
            draw();
        });
        areas.replaceChildren(...(customize.read() ? [areaField.el] : []));
    }
    drawAreas();
    const available = () => {
        const selected = readAreas();
        const candidates = [...data.personal_operations, ...roles.read().flatMap(r => data.role_operations[r] || [])];
        return new Set(candidates.filter(op => !selected ||
            (["tokens","profile","wiki","agent","drive",...selected].includes(data.action_kind[op]) &&
            (!data.operation_sections["Самообслуживание"]?.[op] || selected.includes("equipment")) &&
            (!["stock.deliver","stock.collect"].includes(op) || selected.includes("rooms")))));
    };
    const mode = field("Разрешения на действия", "select", initial == null ? "preset" : initial.length ? "custom" : "read", {
        choices: {preset: "Все действия выбранных ролей", custom: "Выбрать отдельные действия", read: "Только чтение"}
    });
    const current = new Set(initial ?? available());
    let initialized = initial != null;
    const sections = h("div", {class: "iam-operations"});
    const count = h("strong", {"aria-live": "polite"});
    const selected = () => [...available()].filter(op => current.has(op));
    function total() {
        count.textContent = "Отмечено " + selected().length + " из " + available().size;
    }
    function toggle(value) {
        for (const op of available()) {
            if (value) current.add(op);
            else current.delete(op);
        }
        draw();
    }
    function draw() {
        const allowed = available();
        const assigned = roles.read();
        const descriptions = {};
        for (const op of allowed) {
            const sources = assigned.filter(r => data.role_operations[r]?.includes(op)).map(r => data.roles[r]);
            const origin = sources.length ? "Через " + sources.join(", ") : "Личное право";
            descriptions[op] = [data.explanations.actions[op],origin].filter(Boolean).join(" ");
        }
        if (mode.read() === "preset") {
            const list = h("details", {class:"iam-help"}, h("summary", {}, "Действия по ролям до проверки условий · " + allowed.size));
            for (const [name, options] of Object.entries(data.operation_sections)) {
                const items = Object.entries(options).filter(([op]) => allowed.has(op));
                if (items.length) list.append(h("h4", {}, name), h("div", {class:"checks"}, items.map(([id, title]) =>
                    explainPermission(h("span", {}, title), title, descriptions[id]))));
            }
            sections.replaceChildren(list);
            return;
        }
        if (mode.read() === "read") {
            sections.replaceChildren(muted("Отключены рабочие операции группы. Сохраняются отзыв своего ключа и отвязка Telegram. Отдельно действуют права IAM, делегирование, приложения и коллекции."));
            return;
        }
        const views = [];
        for (const [title, options] of Object.entries(data.operation_sections)) {
            const choices = Object.fromEntries(Object.entries(options).filter(([op]) => allowed.has(op)));
            if (!Object.keys(choices).length) continue;
            let hint = "";
            if (choices["equipment.autoapprove"]) hint = "Для автосогласования владельцу нужно также право «Согласовывать выдачу своей вещи».";
            if (title === "Самообслуживание") hint = "Для проверенных участников и сотрудников склада. Для переноса по QR откройте также раздел «Помещения».";
            const picker = field(title, "many", [...current], {choices, hint, descriptions});
            picker.control.addEventListener("change", e => {
                if (e.target.checked) current.add(e.target.value);
                else current.delete(e.target.value);
                total();
            });
            views.push(picker.el);
        }
        sections.replaceChildren(actions(count, act("Выбрать все", () => toggle(true), "small"),
            act("Снять все", () => toggle(false), "small")), h("div", {}, views),
            muted("Другие группы могут дать дополнительные права. Для ответа или решения требуется доверенный участник с доступом к направлению."));
        total();
    }
    mode.control.addEventListener("change", () => {
        if (!initialized && mode.read() === "custom") {
            initialized = true;
            toggle(true);
        } else draw();
    });
    customize.control.addEventListener("change", () => {
        if (resources == null && customize.read()) kinds().forEach(k => currentAreas.add(k));
        drawAreas();
        draw();
    });
    roles.control.addEventListener("change", () => {
        drawAreas();
        draw();
    });
    draw();
    return {el: h("div", {}, customize.el, areas, mode.el, sections), readAreas,
        read: () => mode.read() === "preset" ? null : mode.read() === "read" ? [] : selected()};
}

function delegatedInvites(data, group, id) {
    const choices = groupChoices(data, data.assignable.filter(k => k !== id));
    const selectors = Object.entries(data.pending_actions).map(([action, label]) => [
        action, field(label, "many", group?.delegation?.[action] || [], {choices, description:data.explanations.delegation[action]})
    ]);
    return {
        el: h("details", {class:"iam-roles", open: !!group?.delegation},
            h("summary", {}, "Делегировать приглашения"),
            muted("Выберите группы для каждого действия с приглашениями. Проверьте, какие права в портале и Vaultwarden получат приглашённые. После входа доступом управляет администратор."),
            ...selectors.map(([, field]) => field.el)),
        read: () => Object.fromEntries(selectors.map(([action, field]) => [action, field.read()]).filter(([, keys]) => keys.length))
    };
}

function hierarchy(data, roles, operations) {
    const status = h("span", {"aria-live":"polite"});
    const tree = h("div", {class:"iam-tree"});
    const panel = h("details", {class:"iam-hierarchy"},
        h("summary", {}, "Иерархия прав ", status), tree);
    const names = Object.assign({}, ...Object.values(data.operation_sections));
    const title = code => data.roles[code] || names[code] || code;
    const open = new Set();
    const markers = new Map();
    for (const input of roles.control.querySelectorAll("input[type=checkbox]")) {
        const label = input.closest("label");
        const code = input.value;
        if (!label || !data.roles[code]) continue;
        const tag = h("small", {class:"iam-via", hidden:true});
        const caption = h("span", {class:"iam-role-label"}, title(code), tag);
        label.replaceChildren(input,caption);
        markers.set(code,{input, label, tag});
    }

    function branch(code, includes, actions, conditions) {
        const details = h("details", {open:open.has(code)},
            h("summary", {}, code ? title(code) : "Личные права",
                h("span", {}, [includes.length && "включает " + includes.length,
                    actions.length && "действий " + actions.length].filter(Boolean).join(" · "))));
        details.addEventListener("toggle", () => {
            if (!details.isConnected) return;
            if (details.open) open.add(code);
            else open.delete(code);
        });
        if (conditions[code]) details.append(h("small", {class:"iam-needs"}, conditions[code]));
        if (includes.length) details.append(h("div", {class:"iam-includes"},
            includes.map(k => h("span", {}, title(k), conditions[k] && h("small", {class:"iam-needs"}, conditions[k])))));
        if (actions.length) details.append(h("ul", {}, actions.map(k => h("li", {}, title(k)))));
        if (!actions.length && !includes.length) details.append(small(data.explanations.roles[code]));
        return details;
    }

    function showInheritance({input, label}, inherited) {
        if (inherited || input.disabled) input.checked = inherited;
        input.disabled = inherited;
        label.classList.toggle("iam-inherited", inherited);
    }

    function draw(result, direct) {
        const {inherited, conditions, directions, effective, pending} = result;
        for (const [code,marker] of markers) {
            const {tag} = marker;
            const sources = inherited[code] || [];
            showInheritance(marker, sources.length > 0 && !direct.includes(code));
            const via = sources.length && (direct.includes(code) ? "Также через " : "Через ") + sources.map(title).join(", ");
            tag.textContent = [via, conditions[code]].filter(Boolean).join(" · ");
            tag.hidden = !tag.textContent;
            tag.classList.toggle("iam-needs", Boolean(conditions[code]));
        }
        roles.refreshCounts();
        const extra = Object.keys(inherited).filter(k => !direct.includes(k));
        const attention = Object.keys(conditions).length;
        status.textContent = ["Выбрано " + direct.length, extra.length && "включено " + extra.length,
            attention && "с условиями " + attention].filter(Boolean).join(" · ");
        const branches = direct.filter(k => !k.startsWith("portal:app:") || k.split(":").length === 3)
            .map(code => {
                const includes = Object.keys(inherited).filter(k => inherited[k].includes(code));
                if (code.startsWith("portal:app:")) includes.push(...direct.filter(k => k.startsWith(code + ":")));
                return branch(code,includes,(data.role_operations[code] || []).filter(k => effective.includes(k)),conditions);
            });
        const personal = data.personal_operations.filter(k => effective.includes(k));
        if (personal.length) branches.push(branch("",[],personal,{}));
        const blocks = [muted("Расчёт для одной группы. Другие группы могут дополнить доступ. Права на запись зависят от её содержимого.")];
        if (directions.length) {
            const columns = {read:"Чтение",reply:"Ответы",decide:"Решения",export:"Экспорт"};
            blocks.push(h("div", {class:"iam-table-wrap"}, h("table", {},
                h("thead", {}, h("tr", {}, h("th", {scope:"col"}, "Направление"),
                    Object.values(columns).map(label => h("th", {scope:"col"}, label)))),
                h("tbody", {}, directions.map(row => h("tr", {}, h("th", {scope:"row"}, row.title),
                    Object.keys(columns).map(k => h("td", {}, row[k] ? "Да" : "—"))))))));
        }
        tree.replaceChildren(...blocks,...branches);
        if (pending.length) tree.append(h("details", {class:"iam-pending"},
            h("summary", {}, "Действия, которым нужны дополнительные условия · " + pending.length),
            h("ul", {}, pending.map(k => h("li", {}, title(k))))));
    }

    let serial = 0, timer;
    function update() {
        const turn = ++serial;
        clearTimeout(timer);
        panel.setAttribute("aria-busy","true");
        timer = setTimeout(async () => {
            if (!panel.isConnected) return;
            const body = {roles:roles.read(), operations:operations.read(), resources:operations.readAreas()};
            try {
                const result = await api(endpoint + "/effective", {method:"POST",body});
                if (turn === serial) draw(result,body.roles);
            } catch (error) {
                if (turn !== serial) return;
                for (const marker of markers.values()) {
                    showInheritance(marker, false);
                    marker.tag.hidden = true;
                }
                roles.refreshCounts();
                status.textContent = "Расчёт недоступен";
                tree.replaceChildren(muted(error.message));
            } finally {
                if (turn === serial) panel.removeAttribute("aria-busy");
            }
        },120);
    }
    roles.control.addEventListener("change",update);
    operations.el.addEventListener("change",update);
    operations.el.addEventListener("click",e => {
        if (e.target.closest("button")) update();
    });
    update();
    return panel;
}

function renameGroup(data, id) {
    const current = data.groups[id].name;
    const title = field("Новое название", "text", current, {required: true});
    title.control.maxLength = 100;
    formDialog("Переименовать группу", [
        h("strong", {}, current), title.el,
        !data.demo && muted("После синхронизации название обновится в Authentik и Vaultwarden.")
    ], key => save(data, "group.rename", {id, name: title.read().trim()}, key),
    "Переименовать", {after: after(data, "groups")});
    title.control.focus();
    title.control.select();
}

function editGroup(data, id = "", focusApp = "") {
    const group = data.groups[id];
    const title = field("Название группы", "text", group?.name, {required: true, placeholder: "Например, Медиагруппа"});
    title.control.maxLength = 100;
    const roles = rolePicker(data, group?.roles || [], focusApp);
    const operations = operationPicker(data, roles, group?.operations, group?.resources);
    const matrix = permissionPicker(data, group?.collections || []);
    const delegation = delegatedInvites(data, group, id);
    const available = sorted(data.people, ([key, person]) => account(data, key).name || person.email);
    const assigned = available.filter(([, p]) => p.groups.includes(id)).map(([key]) => key);
    const members = field("Участники и приглашённые", "many", assigned, {
        choices: Object.fromEntries(available.map(([key, person]) => {
            const user = account(data, key);
            const label = user.name ? user.name + " · " + person.email : person.email;
            const detail = !person.enabled ? " · отозвано" : !user.uuid ? " · приглашение" : "";
            return [key, label + detail];
        }))
    });
    const memberCount = h("span", {class:"iam-badge"}, assigned.length);
    members.control.addEventListener("change", () => { memberCount.textContent = members.read().length; });
    const privileged = h("div", {class: "alert", hidden: true}, "Администратор доступа сможет менять все группы, приглашения и права организации.");
    function showWarning() { privileged.hidden = !roles.read().includes("portal:iam-admin"); }
    roles.control.addEventListener("change", showWarning);
    showWarning();
    formDialog(group ? group.name : "Новая группа", [
        !group && title.el,
        h("details", {class: "iam-roles", open: !group},
            h("summary", {}, "Состав группы ", memberCount), members.el),
        h("details", {class: "iam-roles", open: true},
            h("summary", {}, "Роли и приложения"),
            hierarchy(data, roles, operations), roles.el, privileged, operations.el),
        delegation.el,
        h("details", {class:"iam-roles iam-vault"}, h("summary", {}, "Коллекции Vaultwarden"), matrix.el)
    ], key => save(data, "group", {id, name: title.read(), people: members.read(), roles: roles.read(),
        operations: operations.read(), resources: operations.readAreas(), delegation: delegation.read(), collections: matrix.read()}, key),
    group ? "Сохранить права" : "Создать группу", {wide: true, after: after(data, focusApp ? "applications" : "groups")});
}

function editAlias(data, id) {
    const title = field("Название в портале", "text", data.collections[id], {required: true});
    formDialog("Подписать коллекцию", [muted("Сверьте UUID с адресом открытой коллекции в Vaultwarden."),
        h("code", {class: "iam-id"}, id), title.el], key => save(data, "alias", {id, name: title.read()}, key),
        "Сохранить", {after: after(data, "collections")});
}

function userState(person, user) {
    if (!person.enabled) return badge("Отозвано", "off");
    if (!user.uuid) return badge("Ожидает входа", "wait");
    if (!user.active) return badge("Отключён в Authentik", "off");
    if (user.status === 0) return badge("Приглашён в хранилище", "wait");
    if (user.status === 1) return badge("Подтвердите в Vaultwarden", "wait");
    if (user.status !== 2) return badge("Проверьте Vaultwarden", "off");
    return badge("Активен", "ok");
}

function personRow(data, [id, person], page) {
    const user = account(data, id);
    const labels = person.groups.map(k => data.groups[k].name);
    const rights = directRights(user);
    let assignment = "";
    if (!person.enabled && labels.length) assignment = "Сохранено для восстановления";
    else if (!data.demo && !user.uuid && person.enabled) {
        const verified = !data.failure && data.now - data.checked <= 240 && user.vw_groups?.length === labels.length &&
            person.groups.every(k => user.vw_groups.includes(data.observed.groups[k]?.vw));
        assignment = verified ? "Проверено в Vaultwarden" : "Ожидает сверки с Vaultwarden";
    }
    const job = data.removals?.[id];
    let manage;
    if (job && job.phase !== "blocked") {
        manage = badge("Удаление…");
    } else if (!data.delegation || person.pending_actions.includes("membership")) {
        const label = !user.uuid && !data.delegation ? "Имя и группы" : "Группы";
        manage = act(label, () => editPerson(data, id, page), "small", "edit");
    } else if (person.pending_actions.includes("access")) {
        manage = act("Отозвать", () => confirmAccess(data, id, page), "small iam-text");
    }
    return h("article", {class: "iam-row"},
        h("div", {class: "iam-person"}, h("span", {class: "iam-avatar"}, user.name ? initials(user.name) : icon("user")),
            h("div", {}, h("strong", {}, user.name || person.email),
                small([user.name && person.email, person.source, !user.uuid && "Бессрочно"].filter(Boolean).join(" · ")))),
        h("div", {}, tags(labels), assignment && small(assignment), rights && small(rights),
            job?.error && h("small", {role:"alert"}, job.error)),
        userState(person, user), manage);
}

function groupRow(data, [key, group]) {
    const members = Object.keys(data.people).filter(id => data.people[id].groups.includes(key) && data.people[id].enabled);
    const pending = members.filter(id => !account(data, id).uuid).length;
    return h("article", {class: "iam-row group-row"},
        h("div", {}, h("strong", {}, group.name), small("Участников " + (members.length - pending) + " · приглашено " + pending)),
        h("div", {}, h("strong", {}, "Коллекций " + group.collections.length),
            small(group.roles.map(role => data.roles[role] || role).join(", ") || "Без ролей портала"),
            group.resources && badge("Разделов · " + group.resources.length),
            group.delegation && badge("Координаторы приглашений"),
            group.operations && badge(group.operations.length ? "Выбрано действий · " + group.operations.length : "Чтение")),
        h("div", {class:"actions iam-group-actions"},
            act("Переименовать", () => renameGroup(data, key), "small", "edit"),
            act("Права", () => editGroup(data, key), "small", "key")));
}

function collectionRow(data, [id]) {
    const labels = Object.values(data.groups).filter(g => g.collections.some(c => c.id === id)).map(g => g.name);
    return h("article", {class: "iam-row group-row"},
        h("div", {}, h("strong", {}, collection(data, id)), small(id)),
        tags(labels), act("Подписать", () => editAlias(data, id), "small", "edit"));
}

function editService(data, id = "") {
    const service = data.services[id];
    const title = field("Название сервиса", "text", service?.name, {required:true, placeholder:"Например, импорт закупок"});
    const groups = field("Группы портала", "many", service?.groups || [], {choices:groupChoices(data)});
    const active = field("Разрешить доступ", "check", service?.enabled ?? true, {
        hint:"Разрешает вызовы API от имени программы по ключу. Отключение отзывает все ключи этой учётки."
    });
    formDialog(service?.name || "Новая сервисная учётка", [
        title.el, groups.el, active.el,
        muted("Сервис получает права групп в API. Решения, ответы от техгруппы и вход в другие сервисы доступны только людям.")
    ], key => save(data, "service.save", {
        id, name:title.read(), groups:groups.read(), enabled:active.read(), version:service?.version
    }, key), service ? "Сохранить" : "Создать", {after:refresh});
}

function keyDialog(data, id) {
    const service = data.services[id];
    const title = field("Имя ключа", "text", "", {required:true});
    const kinds = Object.fromEntries(Object.entries(labels.kinds).filter(([k]) => k !== "jobs" && service.resources.includes(k)));
    const entities = field("Доступные разделы", "many", [], {choices:kinds, descriptions:data.explanations.resources, wide:true});
    const names = Object.assign({}, ...Object.values(data.operation_sections), {"request.change":"Изменения и репетиции","request.decide":"Решения по заявкам", "document.save":"Документы и этапы согласования"});
    const operations = field("Действия", "many", [], {
        choices:Object.fromEntries(service.operations.map(op => [op,names[op] || op])),
        descriptions:data.explanations.keys, hint:"Без выбранных действий ключ разрешает только чтение.", wide:true
    });
    const dirs = field("Ограничить направлениями", "many", [], {
        choices:Object.fromEntries(service.directions.map(d => [d, directions()[d]])),
        hint:"Если ничего не выбрано, действуют ограничения групп.", wide:true
    });
    formDialog("Ключ · " + service.name, [title.el, entities.el, operations.el, service.directions.length > 0 && dirs.el],
        key => save(data, "service.key", {id, version:service.version, name:title.read(), entities:entities.read(),
            operations:operations.read(), directions:dirs.read()}, key), "Выпустить ключ", {wide:true, after: result => {
            const value = h("textarea", {class:"standalone", readonly:true, "aria-label":"Новый ключ"});
            value.value = result.token;
            modal("Ключ · " + service.name, h("div", {}, muted("Сохраните ключ сейчас. Он показывается один раз."), value,
                navigator.clipboard && asyncButton("Скопировать", async () => {
                    await navigator.clipboard.writeText(value.value);
                    notice("Ключ скопирован");
                }, "primary")), false, refresh);
        }});
}

function serviceRow(data, [id, service]) {
    const revoke = key => formDialog("Отозвать ключ", muted("Доступ по ключу «" + key.name + "» прекратится сразу."),
        nonce => save(data, "service.revoke", {id, version:service.version, token_id:key.id}, nonce),
        "Отозвать", {danger:true, after:refresh});
    const names = Object.assign({}, ...Object.values(data.operation_sections), {"request.change":"Изменения и репетиции","request.decide":"Решения по заявкам", "document.save":"Документы и этапы согласования"});
    return h("article", {class:"iam-service"},
        h("div", {class:"iam-row group-row"},
            h("div", {}, h("strong", {}, service.name), small(service.enabled ? "Ключей · " + service.keys.length : "Отключена")),
            tags(service.groups.map(g => data.groups[g].name)),
            actions(act("Изменить", () => editService(data, id), "small", "edit"),
                service.enabled && act("Новый ключ", () => keyDialog(data, id), "small", "key"))),
        service.keys.map(k => h("div", {class:"iam-row group-row"},
            h("div", {}, h("strong", {}, k.name), small(when(k.created)),
                small(k.entities.map(e => labels.kinds[e]).join(", "))),
            h("div", {}, small(k.operations.map(op => names[op] || op).join(", ") || "Только чтение"),
                small(k.directions.map(d => directions()[d]).join(", "))),
            act("Отозвать", () => revoke(k), "small iam-text"))));
}

function statusLine(data) {
    const pending = data.revision > data.completed;
    const delayed = data.now - data.checked > 240;
    const status = data.demo ? "Деморежим · локальные данные" : data.failure ? "Ошибка синхронизации" :
        delayed ? "Нет связи с обработчиком" : pending ? "Ожидает синхронизации" : "Синхронизировано";
    const stamp = new Date(data.checked * 1000).toLocaleTimeString("ru-RU", {timeZone: "Europe/Moscow"});
    return h("div", {class: "iam-status" + (data.failure || delayed ? " problem" : pending ? " queued" : "")},
        h("span", {}, h("i"), status), !data.demo && small("Сверка " + stamp + " МСК · версия " + data.completed + " из " + data.revision),
        act("Обновить", refresh, "small", "sync"));
}

export async function iamPage(tab) {
    const data = await api(endpoint);
    const names = Object.assign({}, ...Object.values(data.operation_sections));
    const users = sorted(data.people, ([id, p]) => account(data, id).name || p.email);
    const tabs = {
        people: ["Участники", users.filter(([id]) => account(data, id).uuid), personRow],
        pending: ["Приглашения", users.filter(([id]) => !account(data, id).uuid), personRow],
        groups: ["Группы", sorted(data.groups, ([, g]) => g.name), groupRow],
        collections: ["Коллекции", sorted(data.collections, ([id]) => collection(data, id)), collectionRow],
        applications: ["Приложения", sorted(data.applications || {}, ([, app]) => app.name),
            (data, item) => appRow(data, item, save, editGroup)],
        services: ["Сервисные учётки", sorted(data.services, ([, service]) => service.name), serviceRow],
        audit: ["Журнал", data.events, (_, event) => h("article", {class: "iam-row group-row"},
            h("div", {}, h("strong", {}, event.label), event.address && small(event.address),
                event.groups && small("Группы · " + (event.groups.join(", ") || "нет")),
                event.rights && small("Ролей " + event.rights.roles + " · коллекций " + event.rights.collections),
                event.rights?.resources && small("Разделы · " + (event.rights.resources.map(k => labels.kinds[k]).join(", ") || "нет")),
                event.rights?.operations && small("Действия · " + (event.rights.operations.map(op => names[op] || op).join(", ") || "только чтение")),
                event.rights && Object.entries(event.rights.delegation).map(([action, groups]) =>
                    small(data.pending_actions[action] + " · " + groups.join(", "))),
                small(event.actor || "Система")),
            small(when(event.stamp)), badge("v" + event.revision, event.action === "error" ? "off" : ""))]
    };
    if (data.delegation) {
        for (const key of Object.keys(tabs)) if (key !== "pending") delete tabs[key];
        tab = "pending";
    } else if (!Object.hasOwn(tabs, tab)) tab = "people";
    const [name, items, render] = tabs[tab];
    const sections = Object.entries(tabs);
    const compact = sections.length > 1 && h("select", {
        "aria-label":"Раздел центра доступа",
        onchange:event => { location.hash = url("iam", event.currentTarget.value); }
    }, sections.map(([key,[label,list]]) => h("option", {value:key, selected:key === tab},
        key === "audit" ? label : label + " · " + list.length)));
    const nav = h("nav", {class: "iam-tabs", "aria-label": "Управление доступом"}, compact,
        sections.map(([key, [label, list]]) => h("a", {href: url("iam", key),
            "aria-current": key === tab ? "page" : null}, label, key !== "audit" && h("span", {}, list.length))));
    const apps = tab === "applications";
    const list = h("div", {class:apps ? "iam-app-list" : "iam-list"});
    const search = h("input", {class: "standalone", type: "search", "aria-label": "Поиск",
        placeholder:apps ? "Приложение или группа" : "Поиск по списку"});
    const rows = items.map(item => render(data, item, tab));
    const index = rows.map(row => {
        if (!apps) return row.textContent.toLocaleLowerCase();
        return Array.from(row.children).filter(child => child.tagName !== "FOOTER")
            .map(child => child.textContent).join(" ").toLocaleLowerCase();
    });
    function update() {
        const query = search.value.toLocaleLowerCase().trim();
        const matching = rows.filter((row, i) => index[i].includes(query));
        list.replaceChildren(...(matching.length ? matching : [empty(query ? "Нет совпадений" : "Список пуст")]));
    }
    search.addEventListener("input", update);
    update();
    const hint = {
        services: "Для автоматизации создайте учётку, назначьте группы и выпустите отдельный ключ для каждой интеграции.",
        pending: data.delegation
            ? "Показаны приглашения в порученные вам группы. Доступные действия зависят от назначений."
            : "Приглашённых уже можно выбирать для задач, документов и выдачи ключей. До регистрации можно изменить имя, группы или отозвать приглашение.",
        collections: "Названия коллекций зашифрованы. Задайте подписи по UUID, затем настройте доступ в разделе «Группы».",
        groups: "В состав группы можно сразу включить участников и приглашённых. Права на коллекции наследуются от группы."
    }[tab];
    const removals = Object.values(data.removals || {});
    const cleanup = removals.filter(job => job.phase === "files");
    if (!data.demo && !data.failure && (data.revision > data.completed || removals.some(job => job.phase !== "blocked"))) {
        const poll = () => {
            if (!list.isConnected) return;
            if (document.querySelector(".dialog") || search.value || document.hidden) setTimeout(poll, 5000);
            else refresh();
        };
        setTimeout(poll, 9000);
    }
    return [sectionHead("Центр доступа", null, actions(
        h("a", {href:url("guide","access"), class:"btn small"}, "Сравнить права"),
        !data.delegation && act("Направления задач", directionManager, "small"),
        tab === "applications" ? act("Подключить приложение", () => appDialog(data, save), "primary", "plus") :
        tab === "services" ? act("Создать учётку", () => editService(data), "primary", "plus") :
            [!data.delegation && act("Новая группа", () => editGroup(data), "", "plus"),
             (!data.delegation || data.delegation.invite) && act("Пригласить", () => invite(data), "primary", "user") ])),
        statusLine(data), data.failure && h("p", {class: "alert"}, data.failure),
        cleanup.length > 0 && muted(cleanup.find(job => job.error)?.error || "Очищаю личные файлы на Диске…"),
        nav, apps ? h("section", {class:"iam-catalog", "aria-label":name},
            h("div", {class:"iam-app-toolbar"}, search,
                h("a", {href:url("guide","access-apps")}, icon("help"), "Как настроить доступ")), list)
            : h("section", {class: "panel iam-panel"},
                h("div", {class: "panel-head"}, h("h2", {}, name),
                    (tab === "people" || tab === "pending") && session.me.registries?.roster &&
                        h("a", {href:url("roster"), class:"btn small"}, "Состав"), search), hint && muted(hint), list)];
}
