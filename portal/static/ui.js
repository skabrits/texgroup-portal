export const session = {
    me: null,
    public: {},
    cache: new Map(),
    zone: "Europe/Moscow"
};
export const labels = {
    statuses: {
        draft: "Черновик",
        paused: "На паузе",
        suspended: "Резерв снят",
        superseded: "Заменено",
        skipped: "Пропущено",
        submitted: "На рассмотрении",
        revision: "На доработке",
        approved: "Одобрена",
        rejected: "Отклонена",
        active: "Действует",
        archived: "В архиве",
        deleted: "Удалено",
        scheduled: "Запланировано",
        confirmed: "Подтверждено",
        pending: "Ожидает",
        open: "Открыта",
        todo: "К выполнению",
        blocked: "Заблокирована",
        declined: "Отклонён",
        disabled: "Доставка отключена",
        revoked: "Отозван",
        doing: "В работе",
        in_progress: "В работе",
        done: "Завершено",
        closed: "Закрыта",
        sent: "Отправлено",
        cancelled: "Отменено",
        reserved: "Забронировано",
        awaiting: "На согласовании",
        issued: "Выдано",
        returned: "Возвращено",
        spent: "Списано",
        received: "Принято",
        partial: "Принято частично",
        failed: "Ошибка",
        uncertain: "Требует проверки",
        queued: "В очереди",
        ready: "Готово",
        running: "Выполняется",
        ok: "Успешно",
        unavailable: "Недоступно",
        available: "Доступно",
        requested: "Запрошено",
        paid: "Выплачено",
        new: "Новая"
    },
    categories: {
        personal: "Личное",
        free: "Свободная выдача",
        dean: "ТГ · приказ между зданиями",
        urm: "Оборудование УРМ",
        venue: "Оборудование площадки"
    },
    tracking: {
        serial: "Поштучно",
        bulk: "Количество",
        consumable: "Расходник"
    },
    directions: {
        light: "Свет",
        sound: "Звук",
        camera: "Камеры",
        cameras: "Камеры",
        stream: "Трансляция",
        broadcast: "Трансляция",
        general: "Общие вопросы"
    },
    kinds: {
        series: "Ежегодные мероприятия",
        rooms: "Помещения",
        equipment: "Оборудование",
        requests: "Заявки",
        events: "Мероприятия",
        bookings: "Брони и выдача",
        tasks: "Задачи",
        documents: "Документы",
        purchases: "Закупки",
        compensations: "Компенсации",
        sources: "Источники данных",
        external: "Внешние записи",
        movements: "Складской журнал",
        jobs: "Очередь доставки",
        tokens: "API-ключи",
        files: "Файлы",
        messages: "Переписка"
    },
    origins: {
        demo: "Демонстрационный",
        ics: "iCalendar / ICS",
        caldav: "CalDAV / Nextcloud",
        python: "Python-адаптер"
    },
    entities: {
        equipment: "Оборудование",
        room: "Помещения",
        calendar: "Календарь",
        event: "Мероприятия",
        request: "Заявки",
        task: "Задачи",
        purchase: "Закупки",
        document: "Документы",
        message: "Переписка",
        stock: "Складские записи"
    },
    events: {
        event: "Мероприятие",
        events: "Мероприятие",
        rehearsal: "Репетиция",
        room: "Занятость помещения",
        busy: "Занято",
        unavailable: "Недоступность",
        external: "Внешний календарь",
        task: "Задача"
    },
    priority: {
        low: "Низкий",
        normal: "Обычный",
        high: "Высокий",
        urgent: "Срочный"
    },
    approvals: {
        pending: "Ожидаем ответа",
        requested: "Запрошено",
        confirmed: "Подтверждено",
        approved: "Подтверждено",
        denied: "Отказ",
        unavailable: "Недоступно",
        not_required: "Не требуется",
        needed: "Нужно согласование"
    },
    decisions: {
        approve: "Одобрение",
        reject: "Отклонение",
        revise: "На доработку",
        clarify: "Запрос уточнения"
    }
};
const paths = {
    qr: "M3 8V3h5 M16 3h5v5 M21 16v5h-5 M8 21H3v-5 M7 7h3v3H7z M14 7h3v3h-3z M7 14h3v3H7z M14 14h.2 M17 14v3h-3",
    print: "M6 9V3h12v6 M6 17H3V9h18v8h-3 M6 14h12v7H6z M17 11.5h.2",
    desk: "M3 3h8v8H3z M14 3h7v5h-7z M14 11h7v10h-7z M3 14h8v7H3z",
    requests: "M6 3h9l4 4v14H6z M14 3v5h5 M9 12h7 M9 16h5",
    calendar: "M4 5h16v16H4z M4 10h16 M8 3v4 M16 3v4",
    clock: "M12 2a10 10 0 1 0 0 20 10 10 0 1 0 0-20 M12 6v6l4 2",
    tasks: "M4 5h6v6H4z M4 14h6v6H4z M13 7h7 M13 17h7",
    timeline: "M3 4v16h18 M6 7h7 M10 11h8 M14 15h7",
    equipment: "m12 3 9 5-9 5-9-5z M3 8v9l9 5 9-5V8 M12 13v9",
    bookings: "M4 7h13 M14 4l3 3-3 3 M20 17H7 M10 14l-3 3 3 3",
    rooms: "M4 21h16 M7 20V4l10-1v17 M13.5 11.5h.5",
    purchases: "M3 3h2l2 12h10l3-8H6 M8 20h1 M16 20h1",
    documents: "M5 3h10l4 4v14H5z M14 3v5h5 M8 12h8 M8 16h6",
    sources: "M4 6c0-4 16-4 16 0s-16 4-16 0 M4 6v12c0 4 16 4 16 0V6 M4 12c0 4 16 4 16 0",
    archive: "M3 4h18v5H3z M5 9v11h14V9 M9 13h6",
    settings: "M4 7h5 M13 7h7 M4 17h9 M17 17h3 M9 4v6 M16 14v6",
    chat: "M3 4h18v13H9l-5 4v-4H3z M7 8h10 M7 12h7",
    user: "M8 8a4 4 0 1 0 8 0 4 4 0 1 0-8 0 M4 21v-2c0-6 16-6 16 0v2",
    users: "M5 8a3.5 3.5 0 1 0 7 0 3.5 3.5 0 1 0-7 0 M2 20v-1.5c0-5.5 13-5.5 13 0V20 M16 5a3.5 3.5 0 0 1 0 6.5 M18 15c3 .5 4 2 4 4v1",
    menu: "M3 6h18 M3 12h18 M3 18h18",
    plus: "M12 4v16 M4 12h16",
    x: "m5 5 14 14 M19 5 5 19",
    right: "m9 5 7 7-7 7",
    left: "m15 5-7 7 7 7",
    check: "m3 12 6 6L20 6",
    external: "M13 3h8v8 M21 3l-11 11 M9 5H4v15h15v-5",
    file: "M5 3h10l4 4v14H5z M14 3v5h5",
    folder: "M3 7h7l2 2h9v11H3z M3 7V4h7l2 3h7v2",
    book: "M12 6Q7 3 2 5V19Q7 17 12 20Q17 17 22 19V5Q17 3 12 6V20",
    help: "M22 12a10 10 0 1 1-20 0a10 10 0 1 1 20 0 M9 9a3 3 0 1 1 4.5 2.6Q12 12.4 12 14 M12 17h.01",
    board: "M3 4h18v16H3z M9 4v16 M15 4v16 M5.5 8h1 M11.5 8h1 M17.5 8h1",
    refresh: "M20 8a8 8 0 1 0 0 8 M20 3v5h-5",
    key: "M3 14a5 5 0 1 0 10 0 5 5 0 1 0-10 0 M11 10l8-8 3 3-3 3-2-2",
    edit: "M4 16 16 4l4 4L8 20H4z M13 7l4 4",
    list: "M4 5h2 M9 5h12 M4 12h2 M9 12h12 M4 19h2 M9 19h12",
    grid: "M3 3h8v8H3z M14 3h7v8h-7z M3 14h8v7H3z M14 14h7v7h-7z",
    event: "M3 20V9l9-6 9 6v11z M7 20v-7h10v7",
    sync: "M4 7h15l-4-4 M20 17H5l4 4",
    filter: "M3 5h18l-7 8v6l-4 2v-8z",
    alert: "M12 3 2 21h20z M12 9v5 M12 17v1",
    log: "M5 3h14v18H5z M8 7h8 M8 11h8 M8 15h5",
    download: "M12 3v12 M7 10l5 5 5-5 M4 16v5h16v-5",
    link: "M10 7l2-2a5 5 0 0 1 7 7l-3 3 M14 17l-2 2a5 5 0 0 1-7-7l3-3 M8 16l8-8"
};
export function icon(name = "file") {
    const ns = "http://www.w3.org/2000/svg", s = document.createElementNS(ns, "svg"), p = document.createElementNS(ns, "path");
    for (const [k, v] of Object.entries({
        class: "ico",
        viewBox: "0 0 24 24",
        fill: "none",
        stroke: "currentColor",
        "stroke-width": "1.65",
        "stroke-linecap": "round",
        "stroke-linejoin": "round",
        "aria-hidden": "true",
        focusable: "false"
    }))s.setAttribute(k, v);
    p.setAttribute("d", paths[name] || paths.file);
    s.append(p);
    return s;
}
export function h(tag, attrs = {}, ...children) {
    const n = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})){
        if (v === undefined || v === null || v === false) continue;
        if (k === "class") n.className = v;
        else if (k.startsWith("on") && typeof v === "function") n.addEventListener(k.slice(2), v);
        else if (k === "value" || k === "checked" || k === "disabled" || k === "selected" || k === "open") n[k] = v;
        else if (k === "style" && typeof v === "object") Object.assign(n.style, v);
        else n.setAttribute(k, v === true ? "" : String(v));
    }
    for (const c of children.flat(Infinity)){
        if (c !== undefined && c !== null && c !== false) n.append(c instanceof Node ? c : document.createTextNode(String(c)));
    }
    return n;
}
export const act = (text, fn, variant = "", sym = null)=>h("button", {
        type: "button",
        class: "btn " + variant,
        onclick: fn
    }, sym && icon(sym), text);
export const actions = (...items)=>h("div", {
        class: "actions"
    }, ...items);
export function switchAccount(destination = "", primary = false) {
    if (session.public.demo || session.miniSession) return null;
    const path = "/auth/switch" + destination;
    const cls = primary ? "btn primary" : "btn";
    if (!session.me) {
        return h("a", {href: path, class: cls}, icon("user"), "Сменить аккаунт");
    }
    return h("form", {method: "post", action: path},
        h("button", {type: "submit", class: cls}, icon("user"), "Сменить аккаунт"));
}
export const url = (page, id = "")=>"#/" + encodeURIComponent(page) + (id ? "/" + encodeURIComponent(id) : "");
export function nav(page, id = "") {
    location.hash = url(page, id);
}
export const link = (title, page, id = "", cls = "")=>h("a", {
        href: url(page, id),
        class: cls
    }, title);
export function safeLink(value) {
    try {
        const u = new URL(value, location.origin);
        return [
            "https:",
            "http:"
        ].includes(u.protocol) ? u.href : null;
    } catch  {
        return null;
    }
}
export function firstName(r) {
    if (r?.kind === "rooms" && r.building) return r.title + " · " + r.building;
    return r?.title ?? r?.name ?? r?.filename ?? r?.id ?? "—";
}
export const idOf = (v)=>typeof v === "object" && v !== null ? v.id : v;
export function getName(list, id) {
    return firstName(list.find((x)=>String(x.id) === String(id)) || {
        title: id || "—"
    });
}
export const opts = (list)=>Object.fromEntries(list.map((x)=>[
            x.id,
            firstName(x)
        ]));
export function mapped(map, v) {
    const val = map?.[v];
    return typeof val === "object" && val !== null ? val.name || val.title || v : val ?? v ?? "—";
}
export function directions() {
    return session.me?.config?.directions || labels.directions;
}
export function categories() {
    return session.me?.config?.categories || labels.categories;
}
export const ds = (arr)=>(arr || []).map((d)=>session.me?.task_directions?.[d] || mapped(directions(), d)).join(", ");
export const canAction = action => (session.me.actions || session.me.permissions || []).includes(action);
export function can(action, row) {
    const perms = session.me?.permissions || [];
    const local = row?.allowed;
    if (Array.isArray(local) && !local.includes(action) && !local.includes("*")) return false;
    return perms.includes(action) || perms.includes("*");
}
export function creationHint(action, permission, role) {
    if (can(action)) return null;
    return [
        "Нужно право «" + permission + "». Оно есть, например, у роли «" + role + "». ",
        session.me.iam_admin ? link("Настроить группы", "iam", "groups") : link("Мои роли", "profile")
    ];
}
export function status(v) {
    const good = [
        "approved",
        "confirmed",
        "active",
        "returned",
        "done",
        "closed",
        "received",
        "sent",
        "ok",
        "available",
        "paid"
    ], pending = [
        "submitted",
        "revision",
        "pending",
        "awaiting",
        "partial",
        "uncertain",
        "requested"
    ], bad = [
        "rejected",
        "failed",
        "denied",
        "unavailable",
        "deleted"
    ], blue = [
        "doing",
        "scheduled",
        "reserved",
        "issued",
        "in_progress",
        "running"
    ];
    return h("span", {
        class: "pill " + (good.includes(v) ? "green" : pending.includes(v) ? "amber" : bad.includes(v) ? "red" : blue.includes(v) ? "blue" : "")
    }, mapped(labels.statuses, v));
}
export const pp = (v, map)=>mapped(map, v);
export function isExternal(v) {
    return !!(v.external || v.source_id || v.source || v.origin === "external" || v.kind === "external");
}
export const exBadge = ()=>h("span", {
        class: "pill external"
    }, "Внешнее");
export function rowMeta(v) {
    return [
        v.version ? "Версия " + v.version : "",
        ds(v.directions),
        v.start ? when(v.start) : ""
    ].filter(Boolean).join(" · ");
}
export function sectionHead(title, sub, buttons) {
    return h("div", {
        class: "page-head"
    }, h("div", {}, h("h1", {}, title), sub && h("p", {
        class: "sub"
    }, sub)), buttons);
}
export function panel(title, body, extra = null) {
    return h("section", {
        class: "panel"
    }, title && h("div", {
        class: "panel-head"
    }, h("h2", {}, title), extra), h("div", {
        class: "panel-body"
    }, body));
}
export function empty(text = "Пока нет записей", sub = "", sym = "folder") {
    return h("div", {
        class: "empty"
    }, icon(sym), h("strong", {}, text), sub && h("p", {}, sub));
}
export function dl(entries) {
    return h("dl", {
        class: "detail-list"
    }, Object.entries(entries).filter(([, v])=>v !== null && v !== undefined && v !== "").map(([k, v])=>[
            h("dt", {}, k),
            h("dd", {}, v)
        ]));
}
export const back = (label, page)=>h("a", {
        class: "back",
        href: url(page)
    }, icon("left"), label);
export function table(headers, rows, emptyText) {
    if (!rows.length) return empty(emptyText);
    return h("div", {
        class: "table-scroll"
    }, h("table", {
        class: "data-table"
    }, h("thead", {}, h("tr", {}, headers.map((x)=>h("th", {
            scope: "col"
        }, x)))), h("tbody", {}, rows.map((row)=>h("tr", {}, row.map((cell)=>h("td", {}, cell ?? "—")))))));
}
export function itemRow(r, page, meta = null, after = null) {
    return h("a", {
        class: "row",
        href: url(page, r.id)
    }, h("div", {
        class: "grow"
    }, h("div", {
        class: "row-title"
    }, firstName(r)), h("div", {
        class: "row-meta"
    }, meta ?? rowMeta(r))), isExternal(r) && exBadge(), after || r.status && status(r.status), h("span", {
        class: "chev"
    }, icon("right")));
}
export function dateParts(value = new Date()) {
    const d = new Date(value);
    if (Number.isNaN(+d)) return null;
    const parts = new Intl.DateTimeFormat("sv-SE", {
        timeZone: session.zone,
        year: "numeric",
        month: "2-digit",
        day: "2-digit",
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
        hourCycle: "h23"
    }).formatToParts(d);
    return Object.fromEntries(parts.filter((x)=>x.type !== "literal").map((x)=>[
            x.type,
            x.value
        ]));
}
export function localStamp(value) {
    if (!value) return "";
    const p = dateParts(value);
    return p ? p.year + "-" + p.month + "-" + p.day + "T" + p.hour + ":" + p.minute : "";
}
export function localToISO(value) {
    if (!value) return null;
    const pieces = value.split(/[-T:]/).map(Number), [y, m, d, hh = 0, mm = 0] = pieces;
    const need = Date.UTC(y, m - 1, d, hh, mm);
    let candidate = need;
    for(let i = 0; i < 4; i++){
        const p = dateParts(candidate);
        const curr = Date.UTC(+p.year, +p.month - 1, +p.day, +p.hour, +p.minute);
        if (curr === need) return new Date(candidate).toISOString();
        candidate += need - curr;
    }
    throw Error("Выбранное местное время отсутствует в часовом поясе " + session.zone);
}
export function dayKey(value = new Date()) {
    return localStamp(value).slice(0, 10);
}
export function when(v, style = "short") {
    if (!v) return "—";
    const d = new Date(v);
    if (!Number.isFinite(+d)) return String(v);
    const opt = style === "day" ? {
        day: "numeric",
        month: "short",
        year: "numeric"
    } : style === "time" ? {
        hour: "2-digit",
        minute: "2-digit"
    } : style === "long" ? {
        weekday: "long",
        day: "numeric",
        month: "long",
        year: "numeric"
    } : {
        day: "numeric",
        month: "short",
        hour: "2-digit",
        minute: "2-digit"
    };
    return new Intl.DateTimeFormat("ru-RU", {
        timeZone: session.zone,
        ...opt
    }).format(d);
}
export function interval(r) {
    if (!r.start && !r.end) return "—";
    if (r.self_service && !r.end) {
        return when(r.start) + (["issued","reserved","awaiting"].includes(r.status) ? " · Бессрочно" : "");
    }
    if (!r.start) return "До " + when(r.end);
    if (r.all_day) return when(r.start, "day") + " · весь день";
    return [
        r.start && when(r.start),
        r.end && when(r.end, dayKey(r.start) === dayKey(r.end) ? "time" : "short")
    ].filter(Boolean).join(" – ");
}
export function notice(s, category = "", duration = 5500) {
    const n = h("div", {
        class: "notice"
    }, s);
    const box = document.querySelector("#notices");
    if (category) {
        for (const previous of Array.from(box.children)) {
            if (previous.dataset.category === category) previous.remove();
        }
        n.dataset.category = category;
    }
    box.append(n);
    setTimeout(()=>n.remove(), duration);
}
export class ApiError extends Error {
    constructor(status, message){
        super(message);
        this.status = status;
    }
}
async function readUpdates(response, onUpdate) {
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let pending = "";
    try {
        while (true) {
            const {value, done} = await reader.read();
            pending += decoder.decode(value, {stream: !done});
            const lines = pending.split("\n");
            pending = lines.pop();
            for (const line of lines) if (line.trim()) onUpdate(JSON.parse(line));
            if (done) {
                if (pending.trim()) onUpdate(JSON.parse(pending));
                return;
            }
        }
    } finally {
        reader.releaseLock();
    }
}

export async function api(path, {onUpdate, download, ...options} = {}) {
    const headers = new Headers(options.headers);
    if (onUpdate) headers.set("Accept", "application/x-ndjson");
    if (session.miniSession && path.startsWith("/") && !path.startsWith("//")) headers.set("X-Mini-Session", session.miniSession);
    if (session.me && !session.miniSession && path.startsWith("/api/")) {
        headers.set("X-Portal-Actor", session.me.id);
    }
    if (options.body && !(options.body instanceof FormData) && !(options.body instanceof Blob) && typeof options.body !== "string") {
        headers.set("Content-Type", "application/json");
        options = {
            ...options,
            body: JSON.stringify(options.body)
        };
    }
    let response;
    try {
        response = await fetch(path, {
            credentials: "same-origin",
            cache: "no-store",
            ...options,
            headers
        });
    } catch  {
        throw new ApiError(0, "Не удалось связаться с порталом. Проверьте соединение.");
    }
    const type = response.headers.get("content-type") || "";
    if (onUpdate && response.ok && type.includes("application/x-ndjson")) {
        return readUpdates(response, onUpdate);
    }
    if (download && response.ok) return response.blob();
    const payload = type.includes("json") ? await response.json() : await response.text();
    if (!response.ok) {
        let detail = payload?.detail ?? payload?.error ?? payload;
        if (response.status === 409 && detail === "Аккаунт сменился в другой вкладке") location.reload();
        if (Array.isArray(detail)) detail = detail.map((x)=>[
                x.loc?.slice(1).join("."),
                x.msg
            ].filter(Boolean).join(" — ")).join("\n");
        if (typeof detail !== "string") detail = detail?.message || "Код " + response.status;
        throw new ApiError(response.status, detail || "Код " + response.status);
    }
    return payload;
}
export async function records(kind, optional = false) {
    if (!session.cache.has(kind)) session.cache.set(kind, api("/api/v1/" + encodeURIComponent(kind)).then((x)=>Array.isArray(x) ? x : x.items || []).catch((e)=>{
        session.cache.delete(kind);
        throw e;
    }));
    try {
        return await session.cache.get(kind);
    } catch (e) {
        if (optional && (e.status === 403 || e.status === 404)) return [];
        throw e;
    }
}
export async function record(kind, id) {
    const v = (await records(kind)).find((o)=>String(o.id) === String(id));
    if (!v) throw new ApiError(404, "Запись отсутствует или недоступна.");
    return v;
}
export function invalidate() {
    session.cache.clear();
}
export const nonce = ()=>crypto.randomUUID?.() || Array.from(crypto.getRandomValues(new Uint8Array(16)), (x)=>x.toString(16).padStart(2, "0")).join("");
export async function command(action, data = {}, key = nonce()) {
    const out = await api("/api/v1/commands/" + encodeURIComponent(action), {
        method: "POST",
        headers: {
            "Idempotency-Key": key
        },
        body: data
    });
    invalidate();
    if (out?.order_moves) offerOrder(out.order_moves);
    return out;
}
export function orderButton(refs, target = "") {
    const fileChoice = asyncButton("Черновик приказа · DOCX", async () => {
        const file = await api("/api/v1/stock/order-draft", {
            method:"POST", body:{refs, target}, download:true
        });
        const href = URL.createObjectURL(file);
        const a = h("a", {href, download:"Приказ на перенос.docx"});
        a.click();
        setTimeout(() => URL.revokeObjectURL(href), 60000);
    }, "small", "file");
    if (session.miniSession || !session.me.registries?.team || !canAction("document.save")) return fileChoice;
    const box=actions(fileChoice);
    const choose=asyncButton("По шаблону",async()=>{
        const data=await api("/api/v1/forms/transfer",{method:"POST",body:{refs,target}});
        const {openSuggestion}=await import("./forms.js");
        if (!data.templates.length) {
            box.append(link("Загрузите шаблон с полем {{ row.title }}","documents","wf-templates"));
        } else {
            const select=h("select",{"aria-label":"Шаблон приказа"},data.templates.map(t=>h("option",{value:t.id},t.title)));
            box.append(select,act("Заполнить",()=>{
                closeDialog();
                openSuggestion({template:select.value,rows:data.rows,fields:[]});
            },"small"));
        }
        choose.remove();
    },"small");
    box.append(choose);
    return box;
}
export function offerOrder(refs) {
    notice(h("div", {class:"order-offer"},
        "Перенос между зданиями. Для вахты можно подготовить приказ.",
        orderButton(refs)), "transfer", 25000);
}
export function closeDialog() {
    document.querySelector(".overlay")?.dispatchEvent(new Event("modal:close"));
}
export function modal(title, body, wide = false, onClose = null) {
    closeDialog();
    const prev = document.activeElement;
    const d = h("div", {
        class: "dialog" + (wide ? " wide" : ""),
        role: "dialog",
        "aria-modal": "true",
        "aria-label": title,
        tabindex: "-1"
    });
    const root = h("div", {
        class: "overlay"
    }, d);
    const close = ()=>{
        dismissTip?.();
        root.remove();
        document.removeEventListener("keydown", onKey);
        document.body.style.overflow = "";
        prev?.focus?.();
        onClose?.();
    };
    const onKey = (e)=>{
        if (e.key === "Escape") {
            e.preventDefault();
            close();
        }
        if (e.key === "Tab") {
            const a = [
                ...d.querySelectorAll('a[href],input:not([disabled]),button:not([disabled]),select:not([disabled]),textarea:not([disabled]),summary')
            ].filter((n)=>n.getClientRects().length);
            if (!a.length) {
                e.preventDefault();
                return;
            }
            if (e.shiftKey && document.activeElement === a[0]) {
                e.preventDefault();
                a.at(-1).focus();
            }
            if (!e.shiftKey && document.activeElement === a.at(-1)) {
                e.preventDefault();
                a[0].focus();
            }
        }
    };
    root.addEventListener("modal:close", close, {
        once: true
    });
    d.append(h("div", {
        class: "modal-head"
    }, h("h2", {}, title), h("button", {
        type: "button",
        class: "btn icon",
        "aria-label": "Закрыть",
        onclick: close
    }, icon("x"))), h("div", {
        class: "modal-body"
    }, body));
    root.addEventListener("click", (e)=>{
        if (e.target === root) close();
    });
    document.addEventListener("keydown", onKey);
    document.body.append(root);
    document.body.style.overflow = "hidden";
    d.focus();
    return close;
}
export function refresh() {
    window.dispatchEvent(new Event("portal:refresh"));
}
export function problem(e) {
    modal("Операция не выполнена", h("div", {
        class: "alert"
    }, String(e.message || e)));
}
export function asyncButton(label, fn, variant = "", sym = null) {
    return act(label, async (e)=>{
        const b = e.currentTarget;
        b.disabled = true;
        try {
            await fn();
        } catch (err) {
            problem(err);
        } finally{
            b.disabled = false;
        }
    }, variant, sym);
}
let tipSerial = 0;
let dismissTip;

export function explainPermission(label, name, text, input) {
    if (!text) return label;
    const id = "permission-tip-" + ++tipSerial;
    const tip = h("span", {id, role:"tooltip", class:"permission-tip", hidden:true}, text);
    const help = h("button", {type:"button", class:"permission-info", "aria-describedby":id,
        "aria-label":"Пояснение · " + name, "aria-expanded":"false"}, icon("help"));
    if (input) input.setAttribute("aria-describedby", id);
    const row = h("div", {class:"permission-row"}, label, help, tip);
    let controller, timer, pinned = false;

    function hide() {
        clearTimeout(timer);
        controller?.abort();
        pinned = false;
        tip.hidden = true;
        help.setAttribute("aria-expanded", "false");
        if (dismissTip === hide) dismissTip = null;
    }
    function show() {
        clearTimeout(timer);
        if (!tip.hidden || !row.isConnected) return;
        dismissTip?.();
        dismissTip = hide;
        tip.hidden = false;
        help.setAttribute("aria-expanded", "true");
        const bounds = row.getBoundingClientRect();
        const gap = 6;
        const top = bounds.bottom + gap;
        const width = tip.offsetWidth, height = tip.offsetHeight;
        tip.style.left = Math.max(8, Math.min(bounds.left, innerWidth - width - 8)) + "px";
        tip.style.top = Math.max(8, top + height + 8 <= innerHeight ? top : bounds.top - gap - height) + "px";
        controller = new AbortController();
        const options = {capture:true, signal:controller.signal};
        document.addEventListener("keydown", event => {
            if (event.key === "Escape") {
                event.stopPropagation();
                event.preventDefault();
                hide();
            }
        }, options);
        document.addEventListener("pointerdown", event => {
            if (!help.contains(event.target) && !tip.contains(event.target)) hide();
        }, options);
        document.addEventListener("modal:close", hide, options);
        document.addEventListener("scroll", event => {
            if (event.target !== tip) hide();
        }, options);
        window.addEventListener("resize", hide, options);
    }
    row.addEventListener("pointerenter", event => {
        if (event.pointerType === "mouse") timer = setTimeout(show, 270);
    });
    row.addEventListener("pointerleave", () => {
        clearTimeout(timer);
        if (!pinned) timer = setTimeout(hide, 120);
    });
    row.addEventListener("focusin", event => {
        if (event.target.matches(":focus-visible")) show();
    });
    row.addEventListener("focusout", event => {
        if (!row.contains(event.relatedTarget)) hide();
    });
    help.addEventListener("click", () => {
        if (pinned) return hide();
        show();
        pinned = true;
    });
    return row;
}

export function field(label, type = "text", value = "", options = {}) {
    const { choices = {}, hint, required, wide, min, max, step, placeholder } = options;
    let control, read;
    const attr = {
        required,
        min,
        max,
        step,
        placeholder,
        "aria-label": label
    };
    if (type === "select") {
        control = h("select", attr, ...Object.entries(choices).map(([id, txt])=>h("option", {
                value: id
            }, typeof txt === "object" ? txt.name || txt.title || id : txt)));
        control.value = value ?? "";
        read = ()=>control.value;
    } else if (type === "many") {
        const selected = new Set((Array.isArray(value) ? value : []).map(String));
        control = h("div", {
            class: "checks",
            role: "group",
            "aria-label": label
        });
        for (const [id, txt] of Object.entries(choices)){
            const input = h("input", {
                type: "checkbox",
                value: id,
                checked: selected.has(id)
            });
            const name = typeof txt === "object" ? txt.name || txt.title || id : txt;
            const description = options.descriptions?.[id];
            control.append(explainPermission(h("label", {class:"check"}, input, name), name, description, input));
        }
        if (!Object.keys(choices).length) control.append(h("small", {}, "Нет доступных значений"));
        read = ()=>[
                ...control.querySelectorAll("input:checked")
            ].map((n)=>n.value);
    } else if (type === "check") {
        control = h("input", {
            type: "checkbox",
            checked: !!value,
            "aria-label": label
        });
        read = ()=>control.checked;
        return {
            el: explainPermission(h("label", {class:"check"}, control,
                hint ? h("span", {class:"check-copy"}, label, h("small", {}, hint)) : label),
                label, options.description, control),
            control,
            read
        };
    } else if (type === "textlong" || type === "lines") {
        control = h("textarea", attr);
        control.value = Array.isArray(value) ? value.join("\n") : value || "";
        read = ()=>type === "lines" ? control.value.split("\n").map((s)=>s.trim()).filter(Boolean) : control.value.trim();
    } else {
        control = h("input", {
            ...attr,
            type: type === "dt" ? "datetime-local" : type,
            value: type === "dt" ? localStamp(value) : value ?? ""
        });
        read = ()=>type === "dt" ? localToISO(control.value) : type === "number" ? control.value === "" ? null : Number(control.value) : control.value.trim();
    }
    const caption = h("span", {}, label);
    const heading = type === "many" && options.description
        ? explainPermission(caption, label, options.description, control)
        : caption;
    return {
        el: h(type === "many" ? "div" : "label", {
            class: "field" + (wide ? " wide" : "")
        }, heading, control, hint && h("small", {}, hint)),
        control,
        read
    };
}
export const grid = (...fields)=>h("div", {
        class: "form-grid"
    }, fields.flat(Infinity).filter(Boolean).map((x)=>x.el || x));
export function readFields(fields) {
    return Object.fromEntries(Object.entries(fields).map(([k, x])=>[
            k,
            x.read()
        ]));
}
export function repeater(label, addLabel, values, make) {
    const items = [];
    const wrap = h("div", {
        class: "repeater"
    });
    function add(value) {
        const fields = make(value || {});
        const row = h("div", {
            class: "repeat-row"
        }, Object.values(fields).map((x)=>x.el));
        const entry = {
            row,
            fields
        };
        items.push(entry);
        row.append(act("Убрать", ()=>{
            row.remove();
            items.splice(items.indexOf(entry), 1);
        }, "small subtle"));
        wrap.append(row);
    }
    for (const v of values || [])add(v);
    return {
        el: h("div", {}, h("div", {
            class: "field-title form-section"
        }, label), wrap, act(addLabel, ()=>add({}), "small", "plus")),
        read: ()=>items.map((x)=>readFields(x.fields))
    };
}
export function formDialog(title, children, onSubmit, submit = "Сохранить", { wide = false, danger = false, after = null } = {}) {
    const error = h("div", {
        class: "form-error",
        role: "alert"
    }), save = h("button", {
        type: "submit",
        class: "btn " + (danger ? "danger" : "primary")
    }, submit);
    const form = h("form", {
        class: "form"
    }, children, error, h("div", {
        class: "form-foot"
    }, act("Отмена", closeDialog), save));
    modal(title, form, wide);
    let busy = false;
    const key = nonce();
    form.addEventListener("submit", async (e)=>{
        e.preventDefault();
        if (busy) return;
        busy = true;
        save.disabled = true;
        error.textContent = "";
        try {
            const result = await onSubmit(key);
            closeDialog();
            if (after) await after(result);
            else {
                notice("Изменения сохранены");
                refresh();
            }
        } catch (err) {
            error.textContent = err.message || String(err);
            error.scrollIntoView({
                block: "nearest"
            });
        } finally{
            busy = false;
            save.disabled = false;
        }
    });
}
export function confirmAction(title, text, action, payload, variant = "primary") {
    return act(title, ()=>formDialog(title, h("p", {}, text), (key)=>command(action, payload, key), title, {
            danger: variant === "danger"
        }), variant);
}
export function lineList(items) {
    return items?.length ? h("ul", {
        class: "compact-list"
    }, items.map((x)=>h("li", {}, x))) : null;
}
export function upload(kind, id, label = "Прикрепить файл") {
    if (!session.me.resources.includes("files")) return null;
    return act(label, ()=>{
        const input = h("input", {
            type: "file",
            accept: kind === "purchases" ? ".pdf,.png,.jpg,.jpeg,.webp" : ".pdf,.png,.jpg,.jpeg,.webp,.txt"
        });
        formDialog(label, h("label", {
            class: "field"
        }, h("span", {}, "Файл"), input), async ()=>{
            if (!input.files.length) throw Error("Выберите файл");
            const data = new FormData();
            data.append("file", input.files[0]);
            const query = new URLSearchParams({
                kind,
                id
            });
            await api("/api/v1/files?" + query, {
                method: "POST",
                body: data
            });
            invalidate();
        }, "Загрузить");
    }, "small", "file");
}
export function attachmentLinks(list) {
    return h("div", {
        class: "attachment-list"
    }, (list || []).map((f)=>h("a", {
            href: "/api/v1/files/" + encodeURIComponent(typeof f === "object" ? f.id : f) + "/download"
        }, icon("file"), " ", typeof f === "object" ? f.filename || f.title || f.name || f.id : f)));
}
export async function associatedFiles(kind, id) {
    return (await records("files", true)).filter((f)=>String(f.parent_id ?? f.object_id ?? f.entity_id ?? f.target_id ?? f.parent) === String(id) && (!f.parent_kind || f.parent_kind === kind));
}
export function filters(defs, onChange) {
    const values = {};
    const box = h("div", {
        class: "filters"
    });
    for (const [k, c] of Object.entries(defs)){
        const el = c.options ? h("select", {
            "aria-label": c.label
        }, Object.entries(c.options).map(([v, t])=>h("option", {
                value: v
            }, typeof t === "string" ? t : mapped(c.options, v)))) : h("input", {
            type: "search",
            placeholder: c.label,
            "aria-label": c.label
        });
        if (c.value != null) el.value = c.value;
        values[k] = el.value;
        el.addEventListener(c.options ? "change" : "input", ()=>{
            values[k] = el.value;
            onChange(values);
        });
        box.append(el);
    }
    return {
        el: box,
        values
    };
}
export function segment(entries, selected, update) {
    return h("div", {
        class: "segments"
    }, Object.entries(entries).map(([key, title])=>h("button", {
            type: "button",
            class: selected === key ? "selected" : "",
            "aria-pressed": String(selected === key),
            onclick: ()=>update(key)
        }, title)));
}
