import {
    session, labels, h, act, actions, asyncButton, url, link, nav, firstName, getName, opts, mapped, categories,
    can, status, isExternal, exBadge, sectionHead, panel, empty, dl, table, itemRow, back, when, dayKey, interval,
    notice, records, record, command, formDialog, field, grid, readFields, repeater, confirmAction, refresh, filters, upload, associatedFiles, attachmentLinks, nonce, safeLink
} from "./ui.js";
const ops = {
    opening: "Начальный остаток",
    reserve: "Резерв",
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
    dean: "Заявка в деканат и приказ",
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
    const rooms = await records("rooms", true);
    const f = {
        title: field("Название", "text", r.title, {
            required: true,
            wide: true
        }),
        category: field("Правила выдачи", "select", r.category || "free", {
            choices: categories()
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
        room: field("Основное помещение", "select", r.room || "", {
            required: true,
            choices: choose(rooms, "Выберите помещение")
        }),
        shelf: field("Полка или зона", "text", r.shelf),
        inventory: field("Инвентарный номер", "text", r.inventory),
        owner_name: field("Владелец", "text", r.owner_name),
        condition: field("Состояние", "text", r.condition || "Исправно"),
        responsible: field("Ответственный", "text", r.responsible),
        links: field("Инструкции и материалы", "lines", r.links || [], {
            hint: "По одной ссылке http(s) в строке.",
            wide: true
        }),
        private_note: field("Служебный комментарий", "textlong", r.private_note, {
            wide: true
        }),
        visible: field("Показывать организаторам", "check", r.visible ?? true)
    };
    if (r.id) {
        f.qty.control.disabled = true;
        f.tracking.control.disabled = true;
    }
    formDialog(r.id ? "Изменить оборудование" : "Добавить оборудование", grid(Object.values(f)), (key)=>command("equipment.save", {
            ...readFields(f),
            ...r.id ? {
                id: r.id
            } : {}
        }, key), "Сохранить", {
        wide: true,
        after: after("equipment")
    });
}
function roomEditor(r = {}) {
    const title = field("Название", "text", r.title, {
        required: true
    }), visible = field("Доступно организаторам", "check", r.visible ?? true);
    formDialog(r.id ? "Изменить помещение" : "Новое помещение", [
        title.el,
        visible.el
    ], (key)=>command("room.save", {
            ...r.id ? {
                id: r.id
            } : {},
            title: title.read(),
            visible: visible.read()
        }, key));
}
export async function roomsPage(id) {
    const all = await records("rooms");
    if (id) {
        const r = await record("rooms", id);
        return [
            back("Все помещения", "rooms"),
            sectionHead(firstName(r), null, can("room.save", r) && act("Изменить", ()=>roomEditor(r), "primary", "edit")),
            panel("Помещение", dl({
                "Название": r.title,
                "Видно организаторам": r.visible ? "Да" : "Нет"
            }))
        ];
    }
    return [
        sectionHead("Помещения", "Площадки мероприятий, рабочие и складские помещения.", can("room.save") && act("Добавить помещение", ()=>roomEditor(), "primary", "plus")),
        h("div", {
            class: "panel"
        }, table([
            "Помещение",
            "Видимость"
        ], all.map((r)=>[
                link(firstName(r), "rooms", r.id),
                r.visible ? "Доступно организаторам" : "Внутреннее"
            ]), "Помещений пока нет"))
    ];
}
export async function equipmentPage(id) {
    const [all, rooms] = await Promise.all([
        records("equipment"),
        records("rooms", true)
    ]);
    if (id) {
        const r = await record("equipment", id), [bk, moves] = await Promise.all([
            records("bookings", true),
            records("movements", true)
        ]);
        const b = bk.filter((x)=>x.item === id), m = moves.filter((x)=>x.item === id);
        const notes = (r.links || []).map((x)=>typeof x === "string" ? {
                url: x,
                title: x
            } : x).filter((x)=>safeLink(x.url));
        return [
            back("Каталог", "equipment"),
            sectionHead(firstName(r), [
                mapped(categories(), r.category),
                mapped(labels.tracking, r.tracking)
            ].join(" · "), actions(!isExternal(r) && can("stock.reserve", r) && asyncButton("Забронировать", ()=>reserveEditor(r), "primary", "calendar"), !isExternal(r) && can("equipment.save", r) && asyncButton("Изменить", ()=>equipmentEditor(r), "", "edit"))),
            h("div", {
                class: "detail-grid"
            }, h("div", {}, panel("Карточка", dl({
                "Происхождение": isExternal(r) && exBadge(),
                "Учётное количество": numeric(r.qty, r.unit),
                "На складе": numeric(r.on_hand ?? r.qty, r.unit),
                "Доступно сейчас": numeric(r.available, r.unit),
                "Выдача": mapped(policies, r.issue_policy || "none"),
                "Владелец": r.owner_name,
                "Ответственный": r.responsible,
                "Состояние": r.condition,
                "Инвентарный номер": r.inventory,
                "Место по умолчанию": r.room && getName(rooms, r.room),
                "Текущее помещение": r.current_room && getName(rooms, r.current_room),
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
                }, x.title || x.url))) : empty("Ссылок пока нет")), r.locations && panel("Остатки по местам", table([
                "Место",
                "Количество"
            ], Object.entries(r.locations).map(([place, qty])=>{
                const [room, shelf] = place.split("|");
                return [
                    [
                        getName(rooms, room),
                        shelf
                    ].filter(Boolean).join(" · "),
                    numeric(qty, r.unit)
                ];
            }), "Остатки отсутствуют")))),
            m.length && h("div", {
                class: "sectiongap"
            }, panel("Последние операции", movementTable(m.slice(0, 15), all)))
        ];
    }
    const p = filtered(all, {
        q: {
            label: "Поиск по каталогу"
        },
        cat: {
            label: "Правила выдачи",
            options: {
                "": "Все категории",
                ...categories()
            }
        },
        t: {
            label: "Вид учёта",
            options: {
                "": "Все виды учёта",
                ...labels.tracking
            }
        },
        r: {
            label: "Помещение",
            options: {
                "": "Все помещения",
                ...opts(rooms)
            }
        }
    }, (x, v)=>match(x, v.q) && (!v.cat || x.category === v.cat) && (!v.t || x.tracking === v.t) && (!v.r || x.room === v.r), (rows)=>table([
            "Оборудование",
            "Правила выдачи",
            "Вид учёта",
            "Физический остаток",
            "Доступно сейчас"
        ], rows.map((x)=>[
                h("div", {}, link(firstName(x), "equipment", x.id), " ", isExternal(x) && exBadge()),
                mapped(categories(), x.category),
                mapped(labels.tracking, x.tracking),
                numeric(x.on_hand ?? x.qty, x.unit),
                numeric(x.available, x.unit)
            ]), "Оборудование по этому фильтру не найдено"));
    return [
        sectionHead("Каталог оборудования", "Экземпляры, количественный учёт и расходные материалы.", can("equipment.save") && asyncButton("Добавить оборудование", ()=>equipmentEditor(), "primary", "plus")),
        ...p
    ];
}
async function reserveEditor(initial = null) {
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
        end: field("Возврат", "dt", "", {
            required: true
        }),
        note: field("Пояснение", "textlong", "", {
            wide: true
        })
    };
    formDialog("Новая бронь", grid(Object.values(f)), (key)=>command("stock.reserve", readFields(f), key), "Забронировать", {
        after: after("bookings")
    });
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
            if (op === "issue") f.holder = field("Получатель", "text", r.holder || session.me.name, {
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
        const btns = actions(active && Number(r.issued || 0) < Number(r.qty) && r.approval === "confirmed" && can("stock.issue", r) && stockAction(r, "issue", rooms, item), active && out > 0 && can("stock.return", r) && stockAction(r, "return", rooms, item), active && out > 0 && can("stock.move", r) && stockAction(r, "move", rooms, item), active && out > 0 && item.tracking === "consumable" && can("stock.consume", r) && stockAction(r, "consume", rooms, item), active && !r.issued && can("stock.approval", r) && stockAction(r, "approval", rooms, item), active && !out && can("stock.cancel", r) && confirmAction("Отменить бронь", "Зарезервированное количество станет доступно для других заявок.", "stock.cancel", {
            id: r.id
        }, "danger"));
        return [
            back("Брони и выдача", "bookings"),
            sectionHead(firstName(r), interval(r), btns),
            panel("Бронь", dl({
                "Оборудование": link(getName(items, r.item), "equipment", r.item),
                "Статус": status(r.status),
                "Согласование": mapped(labels.approvals, r.approval),
                "Документы": r.document_state && r.document_state !== "none" ? status(r.document_state) : null,
                "При переносе события": r.anchor_event ? (r.follow_event ? "Сдвинуть бронь" : "Сохранить даты") : null,
                "Оценка выдачи": r.assessment,
                "Комментарий ответственного": r.private_note,
                "Время": interval(r),
                "Запрошено": numeric(r.qty, r.unit),
                "Выдано": numeric(r.issued, r.unit),
                "Возвращено": numeric(r.returned, r.unit),
                "Израсходовано": numeric(r.consumed, r.unit),
                "На руках": numeric(out, r.unit),
                "Получатель": r.holder,
                "Место": r.room && getName(rooms, r.room),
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
                mapped(labels.approvals, r.approval)
            ]), "По этому фильтру броней нет"));
    return [
        sectionHead("Брони и выдача", "Резервирование, согласования и движение оборудования.", can("stock.reserve") && asyncButton("Новая бронь", ()=>reserveEditor(), "primary", "plus")),
        ...vals
    ];
}
function stateString(s) {
    return s === null || s === undefined ? "—" : typeof s === "object" ? [
        mapped(labels.statuses, s.status),
        s.room,
        s.out != null ? "на руках " + s.out : null
    ].filter(Boolean).join(", ") : mapped(labels.statuses, s);
}
function movementTable(rows, items) {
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
            link(getName(items, m.item), "equipment", m.item),
            mapped(ops, m.action || m.status),
            numeric(m.qty),
            stateString(m.before),
            stateString(m.after),
            m.actor_name || m.actor
        ]), "Складских операций пока нет");
}
export async function movementsPage() {
    const [all, items] = await Promise.all([
        records("movements"),
        records("equipment", true)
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
    }, (r, v)=>match(r, v.q) && (!v.op || v.op === r.action), (rows)=>movementTable(rows, items));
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
            })), panel("Чеки", files.length ? attachmentLinks(files) : empty("Чеки ещё не приложены"), !r.compensation && can("purchase.save", r) && upload("purchases", r.id, "Загрузить чек"))),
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
        }, "В пакет войдут чеки, уже приложенные к выбранным закупкам.")
    ], (key)=>{
        const chosen = ids.read();
        if (!chosen.length) throw Error("Выберите хотя бы одну закупку");
        if (!files.some(f => chosen.includes(f.parent))) throw Error("Сначала приложите чек к выбранной закупке");
        return command("compensation.create", {
            title: title.read(),
            purchases: chosen
        }, key);
    }, "Сформировать", {
        after: after("compensations")
    });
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
            sectionHead(firstName(r), null, r.status === "draft" && can("compensation.send", r) && confirmAction("Подтвердить отправку", "Пакет поступит в очередь доставки адресату " + r.recipient + ".", "compensation.send", {
                id: r.id
            })),
            panel("Предварительный просмотр", dl({
                "Адресат Telegram": r.recipient || "Из настроек",
                "Статус отправки": status(r.status),
                "Текст": r.text,
                "Закупки": h("div", {
                    class: "attachment-list"
                }, (r.purchases || []).map((i)=>link(getName(ps, i), "purchases", i))),
                "Чеки": files.length ? attachmentLinks(files) : "Чеков в пакете нет"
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
