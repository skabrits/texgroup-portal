import {act, api, h} from "./ui.js";

const tools = {
    create:"Создание задач", status:"Статусы задач", comment:"Комментарии", invite:"Приглашения IAM",
    "task.save:edit":"Правки задач", "stock.reserve":"Бронирование оборудования",
    "request.create":"Новые черновики заявок", "request.edit:draft":"Правки черновиков заявок",
    "document.save:draft":"Правки черновиков документов",
    "forms.drafts:new":"Создание черновиков Word", "forms.drafts:edit":"Правки черновиков Word",
    "equipment.save:new":"Добавление оборудования", "equipment.save:edit":"Правки карточек оборудования",
    "room.save:new":"Создание помещений", "room.save:edit":"Правки помещений", "buildings:new":"Добавление зданий",
    "drive.folder:new":"Создание папок", "drive.folder:rename":"Переименование папок", "drive.folder:move":"Перенос папок",
    "/wiki/guide:new":"Создание инструкций", "/wiki/guide:edit":"Правки инструкций",
    "/wiki/dev:new":"Новые статьи для разработчиков", "/wiki/dev:edit":"Правки статей для разработчиков"
};

function revoke(permit) {
    if (permit) api("/api/v1/agent/stop", {method:"POST", keepalive:true, body:{permit}}).catch(() => {});
}

// Each drawer holds one opaque grant. Keep it out of storage, URLs, prompts and chat history.
export function dialogApproval() {
    let grant;
    let generation = 0;
    const bar = h("div", {class:"agent-allowance", role:"status", hidden:true});
    function clear() {
        generation++;
        const old = grant;
        grant = undefined;
        bar.replaceChildren();
        bar.hidden = true;
        revoke(old?.permit);
    }
    function render() {
        const label = grant.tool === "all" ? "Обычные действия до конца диалога" :
            (tools[grant.tool] || grant.label || grant.tool) + " · осталось " + grant.remaining;
        const status = grant.invitations ? "Включая приглашения IAM" : "Критические действия подтверждаются отдельно";
        bar.hidden = false;
        bar.replaceChildren(h("div", {}, h("strong", {}, label), h("small", {}, status)),
            act("Выключить", clear, "small"));
    }
    function match(tool, units) {
        if (grant && Date.now() >= grant.expires * 1000) clear();
        if (!tool || !grant || (tool !== grant.tool && grant.tool !== "all")) return;
        if (tool === "invite" && !grant.invitations) return;
        if (grant.remaining !== null && units > grant.remaining) return;
        return grant.permit;
    }
    function accepted(result, permit, start) {
        if (start !== generation) {
            revoke(result.allowance?.permit);
            return;
        }
        if (result.allowance) {
            clear();
            grant = result.allowance;
            render();
        } else if (permit && permit === grant?.permit && grant.remaining !== null) {
            grant.remaining = Math.min(grant.remaining, result.remaining);
            if (grant.remaining === 0) clear();
            else render();
        }
    }
    return {bar, clear, match, accepted, version:() => generation};
}

export function approvalChoice(tool, caps) {
    if (!caps.auto) return {el:h("div", {hidden:true}), read:() => undefined};
    const scope = h("select", {"aria-label":"Автоподтверждение"},
        h("option", {value:"once"}, "Только это действие"),
        (tool !== "invite" || caps.auto_invite) && h("option", {value:"repeat"}, "Ещё несколько таких действий"),
        h("option", {value:"dialog"}, "Все обычные действия в этом диалоге"));
    const count = h("input", {type:"number", min:1, max:2147483647, step:1, value:3, "aria-label":"Число повторов"});
    const repeats = h("label", {class:"agent-field"}, tools[tool] || "Повторы", " · сколько ещё", count,
        tool === "create" && h("small", {}, "Каждая новая задача расходует один повтор."));
    const optIn = h("input", {type:"checkbox"});
    const invites = h("label", {class:"agent-check"}, optIn, "Включить приглашения IAM с правами выбранных групп и коллекций");
    const note = h("small", {class:"agent-note"}, "Критические действия требуют личного подтверждения. Разрешение действует до отключения, нового диалога или окончания сессии.");
    function update() {
        repeats.hidden = scope.value !== "repeat";
        note.hidden = scope.value === "once";
        invites.hidden = !caps.auto_invite || !(scope.value === "dialog" || (scope.value === "repeat" && tool === "invite"));
        optIn.checked = false;
    }
    scope.addEventListener("change", update);
    update();
    function read() {
        if (scope.value === "once") return;
        const allow = {scope:scope.value, invitations:!invites.hidden && !!optIn.checked};
        if (allow.scope === "repeat") {
            allow.count = Number(count.value);
            if (!Number.isInteger(allow.count) || allow.count < 1 || allow.count > 2147483647)
                throw Error("Укажите целое число повторов от 1 до 2147483647.");
            if (tool === "invite" && !allow.invitations) throw Error("Для повторов отдельно разрешите приглашения IAM.");
        }
        return allow;
    }
    return {el:h("div", {class:"agent-policy"}, h("label", {class:"agent-field"}, "Автоподтверждение", scope), repeats, invites, note), read};
}
