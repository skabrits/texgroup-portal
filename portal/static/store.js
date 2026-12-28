import {
    session, labels, h, act, actions, asyncButton, url, link, nav, firstName, getName, opts, mapped, categories, icon,
    can, creationHint, status, isExternal, exBadge, sectionHead, panel, empty, dl, table, itemRow, back, when, dayKey, interval,
    notice, api, records, record, command, orderButton, invalidate, formDialog, field, grid, readFields, repeater, confirmAction, refresh, filters, upload, associatedFiles, attachmentLinks, nonce, safeLink
} from "./ui.js";
import { checkout, collectButton, deliverButton, loanActions, myLoans, takeScanner } from "./checkout.js";
import { equipmentRoute, labelButton, scannerButton, tagNumber } from "./equipment-qr.js";
const ops = {
    opening: "Начальный остаток",
    reserve: "Резерв",
    consent: "Решение владельца",
    issue: "Выдача",
    move: "Перемещение",
    return: "Возврат",
    consume: "Списание",
    correction: "Корректировка",
    receive: "Приход",
    cancel: "Отмена брони",
    approval: "Согласование"
};
const policies = {
    none: "Можно запросить",
    owner: "Согласие владельца",
    dean: "Приказ при переносе между зданиями",
    urm: "Бронь и получение в УРМ",
    venue: "Согласование с площадкой"
};
const numeric = (n, unit = "")=>(n === undefined || n === null ? "—" : new Intl.NumberFormat("ru-RU", {
        maximumFractionDigits: 3
    }).format(n)) + (unit ? " " + unit : "");
const money = (r)=>{
    try {
        return new Intl.NumberFormat("ru-RU", {
            style: "currency",
            currency: r.currency || "RUB"
        }).format(r.amount);
    } catch  {
        return String(r.amount) + " " + (r.currency || "");
    }
};
const choose = (list, name)=>({
        "": [
            name
        ],
        ...opts(list)
    });
const after = (page)=>(r)=>{
        notice("Изменения сохранены");
        if (r?.id) nav(page, r.id);
        refresh();
    };
function filtered(all, defs, predicate, render) {
    const box = h("div", {}), update = (values)=>box.replaceChildren(render(all.filter((x)=>predicate(x, values))));
    const f = filters(defs, update);
    update(f.values);
    return [
        f.el,
        h("div", {
            class: "panel"
        }, box)
    ];
}
const match = (r, q)=>!q || [
        firstName(r),
        r.description,
        r.inventory,
        r.owner_name,
        r.note
    ].filter(Boolean).join(" ").toLowerCase().includes(q.toLowerCase());
export async function equipmentEditor(r = {}) {
    const [rooms, people] = await Promise.all([records("rooms", true), api("/api/v1/people/owners")]);
    const defaultOwner = category => ["free", "dean"].includes(category) ? "texgroup" : "other";
    const hasOwnerType = r.owner_type === "texgroup" || r.owner_type === "other";
    let ownerSelected = hasOwnerType;
    const f = {
        title: field("Название", "text", r.title, {
            required: true,
            wide: true
        }),
        category: field("Правила выдачи", "select", r.category || "free", {
            choices: categories()
        }),
        owner_type: field("Владелец", "select", hasOwnerType ? r.owner_type : defaultOwner(r.category || "free"), {
            choices: {texgroup: "TeXgroup (организация)", other: "Другой или не указан"}
        }),
        owner_name: field("Имя или название владельца", "text", r.owner_type === "other" ? r.owner_name : ""),
        owner_id: field("Кто согласует выдачу", "select", r.owner_id || "", {
            choices: {"": "Выберите владельца", ...opts(people)},
            hint: r.owner_type === "person" && !r.owner_id && r.owner_name
                ? "Прежняя запись владельца · " + r.owner_name
                : "Автосогласование включено по умолчанию. Владелец может выключить его в карточке."
        }),
        tracking: field("Вид учёта", "select", r.tracking || "serial", {
            choices: labels.tracking
        }),
        qty: field(r.id ? "Общее учётное количество" : "Начальный остаток", "number", r.qty ?? 1, {
            required: true,
            min: 0,
            step: "any"
        }),
        unit: field("Единица измерения", "text", r.unit || "шт.", {
            required: true
        }),
        room: field("Постоянное место хранения", "select", r.room || "", {
            required: true,
            choices: choose(rooms, "Выберите помещение")
        }),
        shelf: field("Полка или зона", "text", r.shelf),
        inventory: field("Инвентарный номер", "text", r.inventory),
        condition: field("Состояние", "text", r.condition || "Исправно"),
        ...(!r.responsible_id && {responsible: field("Ответственный до первой выдачи", "text", r.responsible)}),
        links: field("Инструкции и материалы", "lines", r.links || [], {
            hint: "По одной ссылке http(s) в строке.",
            wide: true
        }),
        private_note: field("Служебный комментарий", "textlong", r.private_note, {
            wide: true
        }),
        visible: field("Показывать организаторам", "check", r.visible ?? true)
    };
    function showOwner() {
        const needsOwner = (session.me.config.owner_categories || ["personal"]).includes(f.category.read());
        if (!ownerSelected) f.owner_type.control.value = defaultOwner(f.category.read());
        f.owner_id.el.hidden = !needsOwner;
        f.owner_id.control.required = needsOwner;
        f.owner_type.el.hidden = needsOwner;
        f.owner_name.el.hidden = needsOwner || f.owner_type.read() !== "other";
    }
    f.owner_type.control.addEventListener("change", () => {
        ownerSelected = true;
        showOwner();
    });
    f.category.control.addEventListener("change", showOwner);
    showOwner();
    if (r.id) {
        f.qty.control.disabled = true;
        f.tracking.control.disabled = true;
    }
    formDialog(r.id ? "Изменить оборудование" : "Добавить оборудование", grid(Object.values(f)), key => {
        const values = readFields(f);
        if (f.owner_id.control.required) values.owner_type = "person";
        else delete values.owner_id;
        if (values.owner_type !== "other") delete values.owner_name;
        if (r.id) Object.assign(values, {id: r.id, version: r.version});
        return command("equipment.save", values, key);
    }, "Сохранить", {
        wide: true,
        after: after("equipment")
    });
}
function buildingsButton() {
    return asyncButton("Здания", async () => {
        const list = await records("buildings");
        const title = field("Новое здание", "text", "", {required:true, placeholder:"Название или сокращение"});
        title.control.maxLength = 100;
        formDialog("Здания", [
            list.length ? h("ul", {class:"building-list"}, list.map(value => h("li", {}, value))) :
                h("p", {class:"muted"}, "Добавьте здание, затем выберите его в карточках помещений."),
            title.el
        ], async () => {
            await api("/api/v1/buildings", {method:"POST", body:{title:title.read()}});
            invalidate();
        }, "Добавить");
    });
}
async function roomEditor(r = {}) {
    const [buildings, rooms] = await Promise.all([records("buildings"), records("rooms")]);
    const building = field("Здание", "text", r.building || "", {placeholder:"Выберите или впишите новое"});
    building.control.maxLength = 100;
    building.control.setAttribute("list", "room-buildings");
    const choices = h("datalist", {id:"room-buildings"}, buildings.map(value => h("option", {value})));
    const title = field("Название", "text", r.title, {
        required: true
    }), visible = field("Доступно организаторам", "check", r.visible ?? true);
    const type = field("Тип помещения", "select", r.passage ? "passage" : r.warehouse ? "warehouse" : "room",
        {choices:{room:"Обычное помещение", warehouse:"Склад", passage:"Проходное помещение"}});
    const entrances = rooms.filter(candidate => candidate.passage && candidate.id !== r.id && !isExternal(candidate));
    const via = field("Вход через", "select", r.via || "", {choices:{"":"Прямой вход", ...opts(entrances)}});
    const hint = h("small", {class:"muted"});
    function showType() {
        const passage = type.read() === "passage";
        visible.el.hidden = passage;
        via.el.hidden = passage || !entrances.length;
        hint.textContent = passage ? "Коридор или тамбур с отдельным ключом. Видно только внутри команды." :
            type.read() === "warehouse" ? "В режиме «Взять по QR» код склада возвращает вещи на хранение." :
            "Помещение можно сохранить пустым. Для коридора с ключом выберите «Проходное помещение».";
    }
    type.control.addEventListener("change", showType);
    showType();
    formDialog(r.id ? "Изменить помещение" : "Новое помещение", [
        title.el, building.el, choices, type.el, hint, via.el, visible.el
    ], (key)=>command("room.save", {
            ...r.id ? {
                id: r.id, version:r.version
            } : {},
            title: title.read(), building:building.read(),
            visible: type.read() !== "passage" && visible.read(), warehouse:type.read() === "warehouse",
            passage: type.read() === "passage", via:type.read() === "passage" ? "" : via.read()
        }, key));
}
export async function roomsPage(id) {
    const all = await records("rooms");
    const keys = session.me.registries.room_keys && link([icon("key"),
        session.me.registries.key_manager ? "Ключи" : "Мои ключи"], "room-keys", id, "btn");
    if (id) {
        const r = await record("rooms", id);
        const [bookings, items] = await Promise.all([records("bookings", true), records("equipment", true)]);
        const here = items.flatMap(item => (item.positions || []).filter(p => p.room === id).map(p =>
            positionRow(item, p, link(firstName(item), "equipment", item.id),
                [p.status === "stored" ? "На хранении" : "В работе", p.shelf].filter(Boolean).join(" · "))));
        return [
            back("Все помещения", "rooms"),
            sectionHead(firstName(r), r.passage ? "Проходное помещение" : r.warehouse ? "Склад" : r.visible ? "Доступно организаторам" : "Внутреннее помещение",
                actions(!isExternal(r) && keys, !isExternal(r) && !r.passage && deliverButton(bookings, all, r),
                    !isExternal(r) && can("room.save", r) && labelButton(() => [r], true),
                    can("room.save", r) && asyncButton("Изменить", ()=>roomEditor(r), "", "edit"))),
            r.via && actions("Вход через", link(getName(all, r.via), "rooms", r.via)),
            (!r.passage || here.length > 0) && (session.me.registries.team || session.me.registries.warehouse) && session.me.resources.includes("equipment")
                && panel("Оборудование в помещении", here.length ? here : empty("Здесь пока нет оборудования"))
        ];
    }
    return [
        sectionHead("Помещения", creationHint("room.save", "Редактировать помещения", "Склад"),
            actions(keys, scannerButton(), can("room.save") && labelButton(() => all, true),
            can("room.save") && buildingsButton(),
            can("room.save") && asyncButton("Добавить помещение", ()=>roomEditor(), "primary", "plus"))),
        h("div", {
            class: "panel"
        }, table([
            "Помещение",
            "Видимость"
        ], all.map((r)=>[
                link(firstName(r) + (r.passage ? " · проходное" : r.warehouse ? " · склад" : ""), "rooms", r.id),
                r.visible ? "Доступно организаторам" : "Внутреннее"
            ]), "Помещений пока нет"))
    ];
}
function autoApprovalButton(item) {
    if (!item.my_equipment || !can("equipment.autoapprove", item)) return null;
    if (!item.auto_approve && !can("stock.consent")) return null;
    const title = item.auto_approve ? "Выключить автосогласование" : "Включить автосогласование";
    const message = item.auto_approve
        ? "Новые брони потребуют вашего согласия. Уже согласованные автоматически брони снова будут ждать вашего решения, если выдача ещё не началась. Ручные решения сохранятся."
        : "Все новые брони этой вещи получат ваше согласие автоматически. Ожидающие брони нужно подтвердить отдельно. Согласие на конкретную бронь можно отозвать до выдачи.";
    return confirmAction(title, firstName(item) + ". " + message, "equipment.autoapprove",
        {id:item.id, version:item.version, enabled:!item.auto_approve});
}

async function related(kind, id) {
    if (!session.me.resources.includes(kind)) return [];
    return api("/api/v1/" + kind + "?item=" + encodeURIComponent(id));
}

export async function equipmentPage(id, item) {
    if (id) {
        const r = item || await record("equipment", id);
        const route = equipmentRoute(location.hash);
        const instance = route?.instance || "";
        if ((!route && location.hash.split("/").length > 3) || (instance && r.instances && !r.instances.includes(instance))) {
            throw Error("Эта этикетка больше не соответствует экземпляру. Проверьте оборудование в каталоге.");
        }
        const [rooms, b, m] = await Promise.all([
            records("rooms", true), related("bookings", id),
            session.me.registries.warehouse ? related("movements", id) : []
        ]);
        const positions = (r.positions || []).filter(p => !instance || p.instances?.includes(instance));
        const single = instance || r.instances?.length === 1;
        const loan = myLoans(b, rooms, instance, false);
        const take = checkout(r, rooms, instance);
        const collecting = positions.length === 1 && positions[0].pickup;
        const notes = (r.links || []).map((x)=>typeof x === "string" ? {
                url: x,
                title: x
            } : x).filter((x)=>safeLink(x.url));
        return [
            h("div", {class:"gear-navigation"}, back("Каталог", "equipment"), scannerButton()),
            sectionHead(firstName(r), [
                instance && !take && "Экземпляр " + tagNumber(instance),
                mapped(categories(), r.category),
                mapped(labels.tracking, r.tracking)
            ].filter(Boolean).join(" · ")),
            loan,
            take && !(instance && loan && r.busy_instances.includes(instance) && !collecting) && h("div", {class:"gear-pickup panel"},
                h("div", {}, h("strong", {}, collecting ? positionName(positions[0], rooms)
                    : instance ? "Экземпляр " + tagNumber(instance) : "Доступно · " + numeric(r.available, r.unit)),
                    h("div", {class:"muted"}, collecting ? responsibleName(positions[0]) : pickupRule(r))), take),
            h("div", {class:"gear-tools"}, actions(autoApprovalButton(r),
                !isExternal(r) && can("stock.reserve", r) && asyncButton("Забронировать", ()=>reserveEditor(r, instance), "", "calendar"),
                !isExternal(r) && (can("equipment.save", r) || session.me.qr_print) && labelButton(() => [r], false, instance),
                !isExternal(r) && can("equipment.save", r) && asyncButton("Изменить", ()=>equipmentEditor(r), "", "edit"))),
            h("div", {
                class: "detail-grid"
            }, h("div", {}, panel("Карточка", dl({
                "Происхождение": isExternal(r) ? exBadge() : null,
                "Учётное количество": numeric(r.qty, r.unit),
                "На складе": numeric(r.on_hand ?? r.qty, r.unit),
                "Доступно сейчас": numeric(r.available, r.unit),
                "Выдача": pickupRule(r),
                "Владелец": r.my_equipment ? "Вы" : r.owner_type === "texgroup" ? "TeXgroup (организация)" : r.owner_name,
                "Согласование новых броней": r.issue_policy === "owner" && r.auto_approve !== undefined
                    ? (r.auto_approve ? "Автоматически" : "Вручную") : null,
                "Ответственный": single ? positions[0]?.responsible : positions.length <= 1 ? r.responsible : null,
                "Состояние": r.condition,
                "Инвентарный номер": r.inventory,
                "Постоянное место хранения": r.room && getName(rooms, r.room),
                "Следующая бронь": r.next_booking && when(r.next_booking),
                "Полка или зона": r.shelf,
                "Служебный комментарий": r.private_note
            })), panel("Брони", b.length ? h("div", {
                class: "rows"
            }, b.map((x)=>itemRow(x, "bookings", interval(x)))) : empty("Броней пока нет"))), h("div", {}, panel("Инструкции и материалы", notes.length ? h("div", {
                class: "attachment-list"
            }, notes.map((x)=>h("a", {
                    href: safeLink(x.url),
                    target: "_blank",
                    rel: "noopener noreferrer"
                }, x.title || x.url))) : empty("Ссылок пока нет")), r.positions && panel("Где сейчас", positions.length
                    ? positions.map(p => positionRow(r, p, positionName(p, rooms), "", instance, !collecting))
                    : empty("Остатки отсутствуют")))),
            m.length > 0 && h("div", {
                class: "sectiongap"
            }, panel("Последние операции", movementTable(m.slice(0, 15), [r], rooms)))
        ];
    }
    return catalog();
}

function responsibleName(position) {
    return position.responsible ? "Ответственный · " + position.responsible : "";
}

function positionRow(item, position, title, detail, instance = "", allowPickup = true) {
    const codes = instance ? [instance] : position.instances || [];
    return h("div", {class:"loan-row"},
        h("div", {}, h("strong", {}, title),
            h("div", {class:"muted"}, [detail, numeric(instance ? 1 : position.qty, item.unit),
                codes.map(tagNumber).join(", ")].filter(Boolean).join(" · ")),
            position.responsible && h("div", {class:"gear-place"}, responsibleName(position))),
        allowPickup && collectButton(item, position, instance));
}

function positionName(p, rooms) {
    if (p.status === "carried") return p.holder === session.me.id ? "У меня" : "На руках · " + (p.holder_name || "Участник");
    return [getName(rooms,p.room), p.shelf, p.status === "issued" && "В работе"].filter(Boolean).join(" · ");
}

function pickupRule(item) {
    if (item.category === "dean") return "Свободно внутри здания";
    if (item.issue_policy === "owner" && item.auto_approve) return "Автосогласование";
    if (item.issue_policy === "none" && can("stock.take")) return "Свободная выдача";
    return mapped(policies, item.issue_policy || "none");
}

function catalogRow(item, rooms, query) {
    const external = isExternal(item);
    const codes = item.instances || [];
    const exact = codes.filter(id => id === query || tagNumber(id) === query.toUpperCase());
    const instance = exact.length === 1 ? exact[0] : "";
    const positions = (item.positions || []).filter(p => !instance || p.instances?.includes(instance));
    const location = [...new Set(positions.map(p => positionName(p, rooms)))].join(", ");
    const identity = [item.inventory, instance && "Экз. " + tagNumber(instance), location].filter(Boolean).join(" · ");
    const rule = [item.my_equipment && "Моя вещь", mapped(categories(), item.category), pickupRule(item)].filter(Boolean).join(" · ");
    const path = url("equipment", item.id) + (instance ? "/" + instance : "");
    return h("article", {class:"gear-row"},
        h("div", {class:"gear-name"},
            h("a", {href:path}, firstName(item)), external && exBadge(),
            identity && h("div", {class:"gear-place"}, identity),
            positions.length === 1 && positions[0].responsible && h("div", {class:"muted"}, responsibleName(positions[0])),
            !external && h("div", {class:"muted"}, rule)),
        !external && h("div", {class:"gear-count"},
            h("strong", {class:item.available ? "free" : "busy"},
                item.available ? "Доступно " + numeric(item.available, item.unit) : "Занято"),
            h("span", {class:"muted"}, "На складе " + numeric(item.on_hand, item.unit))),
        checkout(item, rooms, instance));
}

let catalogState = {};
async function catalog() {
    if (catalogState.user !== session.me.id) catalogState = {user:session.me.id};
    const current = catalogState;
    const [rooms, bookings, initial] = await Promise.all([
        records("rooms", true), records("bookings", true), searchEquipment(current.q)
    ]);
    let results = initial;
    let visible = [];
    const list = h("div", {class:"panel gear-list"});
    const count = h("span", {class:"muted", role:"status"});
    const search = h("input", {type:"search", class:"standalone", value:current.q || "", maxlength:500,
        placeholder:"Название, номер, полка или код", "aria-label":"Поиск оборудования", enterkeyhint:"search"});
    const available = field("Только доступное", "check", current.available || false);
    const select = filters({
        category:{label:"Правила выдачи", value:current.category, options:{"":"Все категории", ...categories()}},
        tracking:{label:"Вид учёта", value:current.tracking, options:{"":"Все виды учёта", ...labels.tracking}},
        room:{label:"Помещение", value:current.room, options:{"":"Все помещения", ...opts(rooms)}}
    }, draw);
    const filtersBox = h("details", {class:"gear-filters", open:!!(current.category || current.tracking || current.room)},
        h("summary", {}, "Фильтры"), select.el);
    const print = (can("equipment.save") || session.me.qr_print) && labelButton(() => visible);
    function draw() {
        Object.assign(current, select.values, {available:available.read()});
        visible = results.filter(x =>
            (!current.category || x.category === current.category) &&
            (!current.tracking || x.tracking === current.tracking) &&
            (!current.room || (x.positions ? x.positions.some(p => p.room === current.room) : x.room === current.room)) &&
            (!current.available || x.available > 0));
        count.textContent = "Найдено " + visible.length;
        if (print) print.disabled = !visible.length;
        list.replaceChildren();
        if (!visible.length) {
            const filtering = current.q || current.category || current.tracking || current.room || current.available;
            list.append(filtering ? empty("Ничего не найдено", "Измените запрос или фильтры.")
                : empty("Доступного оборудования пока нет", can("equipment.save") ? "В карточке укажите основное помещение и начальный остаток." : ""));
            return;
        }
        let offset = 0;
        function showNext() {
            list.append(...visible.slice(offset, offset + 50).map(item => catalogRow(item, rooms, current.q || "")));
            offset += 50;
            if (offset < visible.length) list.append(act("Показать ещё", event => {
                event.currentTarget.remove();
                showNext();
            }, "subtle"));
        }
        showNext();
    }
    let timer;
    let revision = 0;
    search.addEventListener("input", () => {
        current.q = search.value.trim();
        const version = ++revision;
        clearTimeout(timer);
        results = [];
        visible = [];
        count.textContent = "Ищем…";
        list.replaceChildren();
        if (print) print.disabled = true;
        timer = setTimeout(async () => {
            if (!search.isConnected) return;
            try {
                const data = await searchEquipment(current.q);
                if (version !== revision) return;
                results = data;
                draw();
            } catch (error) {
                if (version === revision) count.textContent = error.message;
            }
        }, 160);
    });
    available.control.addEventListener("change", draw);
    draw();
    return [
        sectionHead("Оборудование", creationHint("equipment.save", "Вести каталог", "Склад"),
            actions(print, can("equipment.save") && asyncButton("Добавить оборудование", () => equipmentEditor(), "primary", "plus"))),
        h("div", {class:"gear-find"}, search, actions(takeScanner(), scannerButton())),
        h("div", {class:"gear-tools"}, filtersBox, available.el, count),
        myLoans(bookings, rooms), list
    ];
}

function searchEquipment(query) {
    return query ? api("/api/v1/equipment?q=" + encodeURIComponent(query)) : records("equipment");
}

async function reserveEditor(initial = null, instance = "") {
    const [items, tasks, events] = await Promise.all([
        records("equipment", true),
        records("tasks", true),
        records("events", true)
    ]);
    const f = {
        item: field("Позиция", "select", initial?.id || "", {
            choices: choose(items.filter((x)=>!isExternal(x)), "Выберите оборудование"),
            required: true,
            wide: true
        }),
        qty: field("Количество", "number", 1, {
            min: .001,
            step: "any",
            required: true
        }),
        project: field("Мероприятие", "select", "", {
            choices: {
                "": "Без мероприятия",
                ...Object.fromEntries(events.filter(x=>x.event_type==="event" && x.status==="confirmed").map((x)=>[
                        x.project || x.id,
                        firstName(x)
                    ]))
            }
        }),
        follow_event: field("Переносить бронь вместе с мероприятием", "check", false),
        task: field("Задача", "select", "", {
            choices: choose(tasks.filter(t=>!["archived","done"].includes(t.status)), "Без задачи")
        }),
        start: field("Получение · " + session.zone, "dt", "", {
            required: true
        }),
        end: field("Конец брони", "dt", "", {
            required: true
        }),
        note: field("Пояснение", "textlong", "", {
            wide: true
        })
    };
    if (instance) {
        f.item.control.disabled = true;
        f.qty.control.disabled = true;
    }
    const title = instance ? "Бронь экземпляра " + tagNumber(instance) : "Новая бронь";
    formDialog(title, grid(Object.values(f)), (key)=>command("stock.reserve",
        {...readFields(f), instance:instance || undefined}, key), "Забронировать", {
        after: after("bookings")
    });
}
function consentAction(r, decision, title) {
    const decline = decision === "unavailable";
    return act(title, () => {
        const note = field("Комментарий", "text", "");
        note.control.maxLength = 500;
        formDialog(title, [h("strong", {}, firstName(r) + " · " + numeric(r.qty, r.unit)),
            h("p", {}, interval(r)), decline && h("p", {}, "Отказ отменит бронь."), note.el],
            key => command("stock.consent", {id:r.id, version:r.version, status:decision, note:note.read()}, key),
            title, {danger:decline, after:after("bookings")});
    }, decline ? "danger" : "primary");
}

function stockAction(r, op, rooms, item) {
    const names = {
        issue: "Выдать",
        return: "Вернуть",
        move: "Переместить",
        consume: "Списать расход",
        approval: "Внешнее согласование"
    };
    const label = names[op], out = Number(r.issued || 0) - Number(r.returned || 0) - Number(r.consumed || 0);
    return act(label, ()=>{
        let f;
        if (op === "approval") f = {
            status: field("Результат согласования", "select", r.approval, {
                choices: {
                    pending: "Ожидаем ответа",
                    confirmed: "Подтверждено",
                    unavailable: "Недоступно"
                }
            }),
            assessment: field("Качественная оценка", "text", r.assessment, {
                hint: "Например, «высокая»."
            }),
            note: field("Комментарий ответственного", "textlong", r.private_note, {
                wide: true
            })
        };
        else {
            f = {
                qty: field("Количество · " + (r.unit || item.unit), "number", op === "issue" ? Number(r.qty) - Number(r.issued || 0) : out, {
                    required: true,
                    min: .001,
                    step: item.tracking === "serial" ? 1 : .001
                })
            };
            if (op !== "consume") Object.assign(f, {
                room: field(op === "issue" ? "Помещение выдачи" : "Помещение назначения", "select", op === "move" ? r.room || item.room : item.room, {
                    choices: choose(rooms, "Выберите помещение"),
                    required: true
                }),
                shelf: field("Полка или зона", "text", op === "move" ? r.shelf : item.shelf)
            });
            if (op === "issue" && !r.self_service) f.holder = field("Получатель", "text", r.holder || session.me.name, {
                required: true
            });
            if (op === "move") f.qty.control.disabled = true;
        }
        formDialog(label, grid(Object.values(f)), (key)=>command("stock." + op, {
                id: r.id,
                ...readFields(f)
            }, key), label);
    }, op === "issue" ? "primary" : "");
}
export async function bookingsPage(id) {
    const [all, items, rooms] = await Promise.all([
        records("bookings"),
        records("equipment", true),
        records("rooms", true)
    ]);
    if (id) {
        const r = await record("bookings", id), item = items.find((x)=>x.id === r.item) || {}, active = [
            "reserved",
            "issued",
            "awaiting"
        ].includes(r.status), out = Number(r.issued || 0) - Number(r.returned || 0) - Number(r.consumed || 0);
        const decide = active && !Number(r.issued) && r.my_equipment && can("stock.consent", r);
        const btns = actions(
            loanActions(r),
            decide && (r.needs_consent ? consentAction(r, "confirmed", "Разрешить выдачу") :
                consentAction(r, "pending", "Отозвать согласие")),
            decide && consentAction(r, "unavailable", "Отказать"),
            active && !r.needs_consent && Number(r.issued || 0) < Number(r.qty) && r.approval === "confirmed" && can("stock.issue", r) && stockAction(r, "issue", rooms, item), active && out > 0 && can("stock.return", r) && stockAction(r, "return", rooms, item), active && out > 0 && can("stock.move", r) && stockAction(r, "move", rooms, item), active && out > 0 && item.tracking === "consumable" && can("stock.consume", r) && stockAction(r, "consume", rooms, item), active && item.category !== "dean" && r.policy !== "owner" && !r.issued && can("stock.approval", r) && stockAction(r, "approval", rooms, item), active && !out && can("stock.cancel", r) && confirmAction("Отменить бронь", "Зарезервированное количество станет доступно для других заявок.", "stock.cancel", {
            id: r.id
        }, "danger"));
        return [
            back("Брони и выдача", "bookings"),
            sectionHead(firstName(r), interval(r), btns),
            panel("Бронь", dl({
                "Оборудование": link(getName(items, r.item), "equipment", r.item),
                "Статус": status(r.status),
                "Согласование": r.needs_consent ? "Нужно согласие владельца" : mapped(labels.approvals, r.approval),
                "Решение владельца": r.consent && [r.consent.automatic && "Автосогласование", when(r.consent.at), r.consent.note].filter(Boolean).join(" · "),
                "Документы": r.document_state && r.document_state !== "none" ? status(r.document_state) : null,
                "При переносе события": r.anchor_event ? (r.follow_event ? "Сдвинуть бронь" : "Сохранить даты") : null,
                "Оценка выдачи": r.assessment,
                "Комментарий ответственного": r.private_note,
                "Время": interval(r),
                "Запрошено": numeric(r.qty, r.unit),
                "Выдано": numeric(r.issued, r.unit),
                "Возвращено": numeric(r.returned, r.unit),
                "Израсходовано": numeric(r.consumed, r.unit),
                "К возврату": numeric(out, r.unit),
                "С собой": r.carried > 0 && numeric(r.carried, r.unit),
                "Получатель": r.self_service && r.issued && r.owner === session.me.id ? "Вы" : r.holder_name || r.holder,
                "Экземпляры": r.self_service && r.instances?.length ? r.instances.map(tagNumber).join(", ") : null,
                "Место": r.room ? getName(rooms, r.room) : r.carried ? "У получателя" : null,
                "На мероприятии": r.placed_events?.length ? r.placed_events.map(id => link("Открыть", "events", id)) : null,
                "Полка": r.shelf,
                "Пояснение": r.note,
                "Заявка": r.project && link("Открыть заявку", "requests", r.project),
                "Задача": r.task && link("Открыть задачу", "tasks", r.task)
            }))
        ];
    }
    const vals = filtered(all, {
        q: {
            label: "Оборудование или пояснение"
        },
        s: {
            label: "Статус брони",
            options: {
                "": "Все статусы",
                ...Object.fromEntries([
                    ...new Set(all.map((r)=>r.status))
                ].map((s)=>[
                        s,
                        mapped(labels.statuses, s)
                    ]))
            }
        }
    }, (r, v)=>match(r, v.q) && (!v.s || r.status === v.s), (rows)=>table([
            "Позиция",
            "Интервал",
            "Количество",
            "Статус",
            "Согласование"
        ], rows.map((r)=>[
                link(firstName(r), "bookings", r.id),
                interval(r),
                numeric(r.qty, r.unit),
                status(r.status),
                r.my_equipment && r.needs_consent && r.status === "awaiting" ? link("Ждёт вашего решения", "bookings", r.id) :
                    r.consent?.automatic ? "Согласовано автоматически" : mapped(labels.approvals, r.approval)
            ]), "По этому фильтру броней нет"));
    return [
        sectionHead("Брони и выдача", "Резервирование, согласования и движение оборудования.", can("stock.reserve") && asyncButton("Новая бронь", ()=>reserveEditor(), "primary", "plus")),
        ...vals
    ];
}
function stateString(s, rooms) {
    return s === null || s === undefined ? "—" : typeof s === "object" ? [
        mapped(labels.statuses, s.status),
        s.room && getName(rooms, s.room),
        s.carried_by,
        s.out > 0 ? "к возврату " + s.out : null
    ].filter(Boolean).join(", ") : mapped(labels.statuses, s);
}
function movementTable(rows, items, rooms) {
    return table([
        "Дата",
        "Оборудование",
        "Операция",
        "Количество",
        "Было",
        "Стало",
        "Автор"
    ], rows.map((m)=>[
            when(m.at || m.updated),
            h("div", {}, link(getName(items, m.item), "equipment", m.item),
                m.placed_event && h("div", {class:"tiny"}, link("Мероприятие", "events", m.placed_event)),
                m.instances?.length > 0 && h("div", {class:"tiny"}, m.instances.map(tagNumber).join(", "))),
            h("div", {}, mapped(ops, m.action || m.status),
                m.crossings?.length > 0 && h("div", {}, orderButton([m.id]))),
            numeric(m.qty),
            stateString(m.before, rooms),
            stateString(m.after, rooms),
            m.actor_name || m.actor
        ]), "Складских операций пока нет");
}
export async function movementsPage() {
    const [all, items, rooms] = await Promise.all([
        records("movements"),
        records("equipment", true),
        records("rooms", true)
    ]);
    const parts = filtered(all, {
        q: {
            label: "Поиск по оборудованию"
        },
        op: {
            label: "Операция",
            options: {
                "": "Все операции",
                ...ops
            }
        }
    }, (r, v)=>match(r, v.q) && (!v.op || v.op === r.action), (rows)=>movementTable(rows, items, rooms));
    return [
        sectionHead("Складской журнал", "Хронология приёмки, резервов и фактических движений."),
        ...parts
    ];
}
export async function purchaseEditor(r = {}) {
    const [items, rooms, events, tasks] = await Promise.all([
        "equipment",
        "rooms",
        "events",
        "tasks"
    ].map((k)=>records(k, true)));
    const f = {
        title: field("Название закупки", "text", r.title, {
            required: true,
            wide: true
        }),
        date: field("Дата", "date", r.date || dayKey(), {
            required: true
        }),
        buyer: field("Покупатель", "text", r.buyer || session.me.name),
        amount: field("Сумма", "number", r.amount ?? "", {
            min: 0,
            step: .01,
            required: true
        }),
        currency: field("Код валюты", "text", r.currency || "RUB", {
            required: true
        }),
        category: field("Категория расхода", "text", r.category),
        project: field("Мероприятие", "select", r.project || "", {
            choices: {
                "": "Без мероприятия",
                ...Object.fromEntries(events.filter(x=>x.event_type==="event" && x.status==="confirmed").map((x)=>[
                        x.project || x.id,
                        firstName(x)
                    ]))
            }
        }),
        task: field("Задача", "select", r.task || "", {
            choices: choose(tasks, "Без задачи")
        }),
        need_comp: field("Нужна компенсация", "check", r.need_comp ?? true)
    };
    const lines = repeater("Позиции", "Добавить строку", r.lines?.length ? r.lines : [
        {}
    ], (v)=>({
            title: field("Наименование", "text", v.title, {
                required: true
            }),
            qty: field("Количество", "number", v.qty ?? 1, {
                required: true,
                min: .001,
                step: "any"
            }),
            unit: field("Единица", "text", v.unit || "шт.", {
                required: true
            }),
            tracking: field("Вид учёта", "select", v.tracking || "serial", {
                choices: labels.tracking
            }),
            category: field("Правила выдачи", "select", v.category || "free", {
                choices: categories()
            }),
            item: field("Карточка каталога", "select", v.item || "", {
                choices: choose(items.filter((x)=>!isExternal(x)), "Новая или выбрать при приёмке")
            }),
            room: field("Склад", "select", v.room || "", {
                choices: choose(rooms, "При приёмке")
            }),
            shelf: field("Полка", "text", v.shelf),
            service: field("Работа или услуга", "check", v.service)
        }));
    formDialog(r.id ? "Изменить закупку" : "Новая закупка", [
        grid(Object.values(f)),
        lines.el
    ], (key)=>{
        if (!lines.read().length) throw Error("Добавьте позицию");
        return command("purchase.save", {
            ...readFields(f),
            lines: lines.read(),
            ...r.id ? {
                id: r.id
            } : {}
        }, key);
    }, "Сохранить", {
        wide: true,
        after: after("purchases")
    });
}
function receive(r, line, index, items, rooms, correction = false) {
    const label = correction ? "Корректировать приход" : "Принять на склад";
    return act(label, ()=>{
        const reference = nonce();
        const f = {
            qty: field(correction ? "Количество для снятия с прихода" : "Принимаемое количество", "number", correction ? line.received : line.qty - line.received, {
                min: .001,
                max: correction ? line.received : line.qty - line.received,
                step: line.tracking === "serial" ? 1 : .001,
                required: true
            }),
            room: field("Склад", "select", line.room || "", {
                choices: choose(rooms, "Выберите помещение"),
                required: true
            }),
            shelf: field("Полка или зона", "text", line.shelf),
            item: field("Карточка каталога", "select", line.item || "", {
                choices: choose(items.filter((i)=>!isExternal(i)), "Сопоставить по названию"),
                wide: true
            }),
            new: field("Создать отдельную новую карточку", "check", false)
        };
        if (line.item) {
            f.item.control.disabled = true;
            f.new.control.disabled = true;
        }
        formDialog(label, [
            h("p", {}, line.title + " · " + line.unit),
            grid(Object.values(f))
        ], (key)=>{
            const val = readFields(f);
            if (val.new && val.item) throw Error("Снимите выбор карточки для создания новой позиции");
            return command(correction ? "purchase.correct" : "purchase.receive", {
                id: r.id,
                line: index,
                reference,
                ...val,
                qty: correction ? -val.qty : val.qty
            }, key);
        }, label);
    }, "small" + (correction ? "" : " primary"));
}
export async function purchasesPage(id) {
    const [purchases, comps] = await Promise.all([
        records("purchases"),
        records("compensations", true)
    ]);
    if (id) {
        const [r, items, rooms, files] = await Promise.all([
            record("purchases", id),
            records("equipment", true),
            records("rooms", true),
            associatedFiles("purchases", id)
        ]);
        return [
            back("Реестр закупок", "purchases"),
            sectionHead(firstName(r), [
                r.date,
                money(r)
            ].filter(Boolean).join(" · "), !isExternal(r) && can("purchase.save", r) && !r.compensation && !(r.lines || []).some((l)=>l.received) && asyncButton("Изменить", ()=>purchaseEditor(r), "primary", "edit")),
            h("div", {
                class: "detail-grid"
            }, panel("Закупка", dl({
                "Дата": r.date,
                "Сумма": money(r),
                "Покупатель": r.buyer,
                "Категория": r.category,
                "Приёмка": status(r.status),
                "Компенсация": r.need_comp ? r.compensation ? link(mapped(labels.statuses, r.compensation_status), "compensations", r.compensation) : "Требуется" : "Не требуется",
                "Мероприятие": r.project && link("Заявка мероприятия", "requests", r.project),
                "Задача": r.task && link("Открыть задачу", "tasks", r.task)
            })), panel("Чеки", files.length ? attachmentLinks(files) : empty("Чеки ещё не приложены"),
                (!r.compensation || r.compensation_status === "draft") && can("purchase.save", r) && upload("purchases", r.id, "Загрузить чек"))),
            h("div", {
                class: "sectiongap"
            }, panel("Позиции и приёмка", table([
                "Позиция",
                "Тип",
                "Куплено",
                "Принято",
                "Операции"
            ], (r.lines || []).map((l, i)=>[
                    l.item ? link(l.title, "equipment", l.item) : l.title,
                    l.service ? "Работы / услуги" : mapped(labels.tracking, l.tracking),
                    numeric(l.qty, l.unit),
                    l.service ? "—" : numeric(l.received, l.unit),
                    l.service ? "—" : actions(!isExternal(r) && can("purchase.receive", r) && l.received < l.qty && receive(r, l, i, items, rooms), !isExternal(r) && can("purchase.correct", r) && l.received > 0 && receive(r, l, i, items, rooms, true))
                ]), "Нет строк")))
        ];
    }
    const parts = filtered(purchases, {
        q: {
            label: "Поиск по закупкам"
        },
        s: {
            label: "Статус приёмки",
            options: {
                "": "Любая приёмка",
                draft: "Черновик",
                partial: "Частичный приход",
                received: "Принято"
            }
        }
    }, (r, v)=>match(r, v.q) && (!v.s || r.status === v.s), (rows)=>table([
            "Закупка",
            "Дата",
            "Покупатель",
            "Сумма",
            "Приёмка",
            "Компенсация"
        ], rows.map((r)=>[
                link(firstName(r), "purchases", r.id),
                r.date || "—",
                r.buyer || "—",
                money(r),
                status(r.status),
                r.need_comp ? r.compensation ? status(r.compensation_status) : "Требуется" : "Не требуется"
            ]), "Закупок по этому фильтру нет"));
    return [
        sectionHead("Закупки", "Расходы, чеки и складская приёмка.", actions(link("Компенсации", "compensations", "", "btn"), can("purchase.save") && asyncButton("Новая закупка", ()=>purchaseEditor(), "primary", "plus"))),
        ...parts
    ];
}
async function compensationCreate() {
    const [purchases, files] = await Promise.all([records("purchases", true), records("files", true)]);
    const ps = purchases.filter(r => r.need_comp && !r.compensation && !isExternal(r));
    const title = field("Название пакета", "text", "Компенсация расходов"), ids = field("Расходы", "many", [], {
        choices: Object.fromEntries(ps.map((r)=>[
                r.id,
                firstName(r) + " · " + money(r) + " · чеков: " + files.filter(f => f.parent === r.id).length
            ]))
    });
    formDialog("Пакет на компенсацию", [
        title.el,
        ids.el,
        h("p", {
            class: "muted"
        }, "Чеки можно добавить к закупкам до отправки пакета.")
    ], (key)=>{
        const chosen = ids.read();
        if (!chosen.length) throw Error("Выберите хотя бы одну закупку");
        return command("compensation.create", {
            title: title.read(),
            purchases: chosen
        }, key);
    }, "Сформировать", {
        after: after("compensations")
    });
}
function compensationSend(row) {
    if (!row.private_delivery && row.recipient !== "0/0") {
        return confirmAction("Подтвердить отправку", "Пакет поступит в очередь доставки адресату " + row.recipient + ".",
            "compensation.send", {id: row.id, version: row.version});
    }
    return asyncButton("Отправить в Telegram", async ()=>{
        const people = await api("/api/v1/telegram/finance-recipients");
        if (!people.length) throw Error("Сначала привяжите Telegram в профиле получателя с доступом к закупкам и чекам.");
        const choices = Object.fromEntries(people.map(p=>[p.id, p.name + (p.id === session.me.id ? " · вы" : "") +
            (people.some(other=>other.id !== p.id && other.name === p.name) ? " · " + p.id.slice(-6) : "")]));
        const recipient = field("Кому отправить пакет и чеки", "select", "", {
            choices: {"": "Выберите получателя", ...choices}, required: true
        });
        formDialog("Личное сообщение в Telegram", [recipient.el], (key)=>command("compensation.send", {
            id: row.id, version: row.version, recipient_id: recipient.read()
        }, key), "Отправить");
    }, "primary");
}

export async function compensationsPage(id) {
    const all = await records("compensations");
    if (id) {
        const [r, fs, ps] = await Promise.all([
            record("compensations", id),
            records("files", true),
            records("purchases", true)
        ]);
        const files = (r.files || []).map((i)=>fs.find((f)=>f.id === i) || i);
        return [
            back("Компенсации", "compensations"),
            sectionHead(firstName(r), null, r.status === "draft" && files.length > 0 && can("compensation.send", r) && compensationSend(r)),
            panel("Предварительный просмотр", dl({
                "Адресат Telegram": r.recipient || "Из настроек",
                "Статус отправки": status(r.status),
                "Текст": r.text,
                "Закупки": h("div", {
                    class: "attachment-list"
                }, (r.purchases || []).map((i)=>link(getName(ps, i), "purchases", i))),
                "Чеки": files.length ? attachmentLinks(files) : "Откройте закупку и добавьте чек перед отправкой"
            }))
        ];
    }
    return [
        sectionHead("Компенсации", "Пакеты расходов и подтверждение отправки.", can("compensation.create") && asyncButton("Сформировать пакет", ()=>compensationCreate(), "primary", "plus")),
        h("div", {
            class: "panel"
        }, table([
            "Пакет",
            "Расходов",
            "Чеков",
            "Адресат",
            "Статус"
        ], all.map((r)=>[
                link(r.title, "compensations", r.id),
                r.purchases?.length ?? 0,
                r.files?.length ?? 0,
                r.recipient,
                status(r.status)
            ]), "Пакетов на компенсацию пока нет"))
    ];
}
