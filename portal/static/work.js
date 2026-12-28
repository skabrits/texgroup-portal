import {drivePicker} from "./drive.js";
import { taskDirections, visibilityFields, taskAudience, directionManager } from "./task-access.js";
import { taskStatus, normalizeStatus, overdue, taskBoard } from "./board.js";
import { annualControl } from "./annual.js";
import { collectButton } from "./checkout.js";
import { richText } from "./markdown.js";
import {
    session, labels, h, act, actions, asyncButton, url, link, nav, icon, firstName, getName, opts, mapped, directions,
    ds, can, canAction, creationHint, status, isExternal, exBadge, sectionHead, panel, empty, dl, table, itemRow, back, when, dayKey,
    interval, localToISO, notice, api, records, record, command, modal, formDialog, field, grid, readFields, repeater, confirmAction, refresh, filters, segment, upload, associatedFiles, attachmentLinks, invalidate
} from "./ui.js";
const isoShift = (day, n)=>{
    const t = new Date(day + "T12:00:00Z");
    t.setUTCDate(t.getUTCDate() + n);
    return t.toISOString().slice(0, 10);
};
const bounds = (day, n = 1)=>({
        start: localToISO(day + "T00:00"),
        end: localToISO(isoShift(day, n) + "T00:00")
    });
const same = (a, b)=>String(a || "") === String(b || "");
const activeReq = (r)=>![
        "archived",
        "deleted"
    ].includes(r.status);
const related = (r, k, id)=>[
        r[k],
        r.project,
        r.request,
        r.request_id,
        r.event
    ].some((v)=>v && same(v, id));
const permittedDirection = (r)=>{
    const d = r.current_directions || r.directions || [];
    return [
        ...new Set([
            ...d,
            "general"
        ])
    ];
};
function drawFilters(options, onChange) {
    const f = filters(options, onChange);
    onChange(f.values);
    return f.el;
}
function reqData(row) {
    return row.proposal || row.data || row;
}
function resultId(v) {
    return v?.id || v?.record?.id || v?.request?.id;
}
const returnTo = (page)=>(result)=>{
        const id = resultId(result);
        notice("Изменения сохранены");
        if (id) nav(page, id);
        refresh();
    };
export async function requestEditor(row = null, mode = "create", prefill = {}) {
    const [rawRooms, rawItems, people] = await Promise.all([
        records("rooms", true),
        records("equipment", true),
        mode === "create" ? api("/api/v1/people/readers") : []
    ]);
    const rooms = rawRooms.filter((x)=>!isExternal(x) && !x.passage), items = rawItems.filter((x)=>!isExternal(x));
    const r = {
        ...row ? reqData(row) : {},
        ...prefill
    };
    if (mode === "rehearsal") {
        r.title = "Репетиция · " + (r.title || "");
        r.start = prefill.slot?.start || null;
        r.end = prefill.slot?.end || null;
        r.setup_start = r.teardown_end = null;
        r.equipment = [];
    }
    const draft = mode === "create" || (mode === "edit" && row?.status === "draft");
    const f = {
        title: field("Название", "text", r.title, {
            required: true,
            wide: true
        }),
        description: field("Описание и техническое задание", "textlong", r.description, {
            wide: true
        }),
        contacts: field("Контакты организатора", "text", r.contacts, {
            wide: true
        }),
        room: field("Помещение", "select", r.room || "", {
            choices: {
                "": "Выберите помещение",
                ...opts(rooms)
            },
            required: !draft
        }),
        directions: field("Направления", "many", r.directions || [], {
            choices: directions()
        }),
        start: field("Начало · " + session.zone, "dt", r.start, {
            required: !draft
        }),
        end: field("Окончание", "dt", r.end, {
            required: !draft
        }),
        setup_start: field("Начало монтажа", "dt", r.setup_start),
        teardown_end: field("Окончание демонтажа", "dt", r.teardown_end),
        note: field("Дополнительные пожелания", "textlong", r.note, {
            wide: true
        })
    };
    if (mode === "create") {
        f.readers = field("Ограничить доступ к заявке", "many", [], {
            choices: opts(people), wide: true,
            hint: "По умолчанию заявку видят участники выбранных направлений. Выберите читателей, чтобы ограничить список. Глава сохраняет доступ. Обсуждение пойдёт в личные сообщения."
        });
    }
    const eq = repeater("Запрашиваемое оборудование", "Добавить позицию", r.equipment || [], (v)=>({
            item: field("Оборудование", "select", v.item || "", {
                choices: {
                    "": "Выберите позицию",
                    ...opts(items)
                },
                required: true
            }),
            qty: field("Количество", "number", v.qty ?? 1, {
                required: true,
                min: .001,
                step: "any"
            }),
            note: field("Пояснение", "text", v.note)
        }));
    const attach = h("input", {
        type: "file",
        multiple: true,
        accept: ".pdf,.png,.jpg,.jpeg,.webp,.txt",
        "aria-label": "Приложения"
    });
    const titles = {
        create: "Новая заявка",
        edit: "Изменить заявку",
        change: "Предложить изменение",
        rehearsal: "Запросить репетицию"
    };
    let committed = null;
    let uploaded = 0;
    formDialog(titles[mode], [
        [
            "change",
            "rehearsal"
        ].includes(mode) && h("div", {
            class: "alert info"
        }, "Утверждённое расписание действует до решения по этому запросу."),
        grid(Object.values(f)),
        eq.el,
        can("request.edit") && session.me.resources.includes("files") && h("label", {
            class: "field"
        }, h("span", {}, "Файлы ТЗ"), attach)
    ], async (key)=>{
        const data = readFields(f);
        if (!draft && !data.directions.length) throw Error("Выберите хотя бы одно направление");
        if (data.start && data.end && data.end <= data.start) throw Error("Окончание должно быть позже начала");
        if (data.start && data.setup_start && data.setup_start > data.start) throw Error("Монтаж должен начинаться до мероприятия");
        if (data.end && data.teardown_end && data.teardown_end < data.end) throw Error("Демонтаж должен завершаться после мероприятия");
        if (!committed) {
            const changes = mode === "change" || mode === "rehearsal";
            committed = await command(changes ? "request.change" : "request." + mode, {
                ...row ? {
                    id: row.id,
                    version: row.version
                } : {},
                ...data,
                equipment: eq.read(),
                ...changes ? {
                    event_version: mode === "change" ? prefill.version : undefined,
                    change_type: mode
                } : {}
            }, key);
        }
        while(uploaded < attach.files.length){
            const dataFile = new FormData();
            dataFile.append("file", attach.files[uploaded]);
            const id = resultId(committed) || row?.id;
            if (!id) throw Error("Заявка сохранена. Добавьте вложения из её карточки.");
            await api("/api/v1/files?" + new URLSearchParams({
                kind: "requests",
                id
            }), {
                method: "POST",
                body: dataFile
            });
            uploaded++;
        }
        invalidate();
        return committed;
    }, draft ? "Сохранить черновик" : "Сохранить предложение", {
        wide: true,
        after: returnTo("requests")
    });
}
export async function requestsPage(id) {
    if (id) return requestDetail(id);
    const all = (await records("requests")).filter(activeReq), holder = h("div", {});
    const f = drawFilters({
        q: {
            label: "Поиск по заявкам"
        },
        s: {
            label: "Статус",
            options: {
                "": "Все статусы",
                ...Object.fromEntries([
                    "draft",
                    "submitted",
                    "revision",
                    "approved",
                    "rejected"
                ].map((x)=>[
                        x,
                        labels.statuses[x]
                    ]))
            }
        },
        d: {
            label: "Направление",
            options: {
                "": "Все направления",
                ...directions()
            }
        }
    }, ({ q, s, d })=>{
        const rows = all.filter((r)=>(!s || r.status === s) && (!d || r.directions?.includes(d)) && (!q || (firstName(r) + " " + (r.description || "")).toLowerCase().includes(q.toLowerCase())));
        holder.replaceChildren(table([
            "Название",
            "Статус",
            "Направления",
            "Начало",
            "Версия"
        ], rows.map((r)=>[
                link(firstName(r), "requests", r.id),
                status(r.status),
                ds(r.directions) || "—",
                when(r.start),
                r.version
            ]), all.length ? "Заявок по этому фильтру нет" : "Доступных заявок пока нет"));
    });
    return [
        sectionHead("Заявки", creationHint("request.create", "Создавать черновики", "Организатор") ||
            (can("request.submit") ? "Сохраните черновик и нажмите «Отправить заявку» в его карточке." : "Вы можете создавать черновики. Для отправки нужно право «Подавать заявки»."),
            can("request.create") && asyncButton("Новая заявка", ()=>requestEditor(), "primary", "plus")),
        f,
        h("div", {
            class: "panel"
        }, holder)
    ];
}
function decision(r, key, label, variant) {
    if (session.me.decisions && !r.directions.every(d => session.me.decisions[key]?.includes(d))) return null;
    return act(label, ()=>{
        const reason = field(key === "approve" ? "Комментарий к решению" : "Причина или вопрос", "textlong", "", {
            required: key !== "approve"
        });
        formDialog(label, [
            h("p", {}, "Заявка «" + firstName(r) + "», версия " + r.version + "."),
            reason.el
        ], (nonce)=>command("request.decide", {
                id: r.id,
                version: r.version,
                decision: key,
                reason: reason.read()
            }, nonce), label, {
            danger: variant === "danger"
        });
    }, variant);
}
const versionNames = {
    title: "Название",
    description: "Описание и ТЗ",
    contacts: "Контакты",
    room: "Помещение",
    start: "Начало",
    end: "Окончание",
    setup_start: "Монтаж",
    teardown_end: "Демонтаж",
    directions: "Направления",
    equipment: "Оборудование",
    note: "Дополнительные пожелания"
};
function showValue(k, v, rooms = [], items = []) {
    if (v === undefined || v === null || v === "") return "—";
    if ([
        "start",
        "end",
        "setup_start",
        "teardown_end"
    ].includes(k)) return when(v);
    if (k === "directions") return ds(v) || "—";
    if (k === "room") return getName(rooms, v);
    if (k === "equipment") return v.map((i)=>getName(items, i.item) + " × " + i.qty + (i.note ? " · " + i.note : "")).join("\n") || "—";
    return typeof v === "object" ? JSON.stringify(v) : String(v);
}
function diff(current, prior, rooms, items) {
    const changes = Object.keys(versionNames).filter((k)=>JSON.stringify(current?.[k] ?? null) !== JSON.stringify(prior?.[k] ?? null));
    return changes.length ? table([
        "Поле",
        "Было",
        "Предложено"
    ], changes.map((k)=>[
            versionNames[k],
            showValue(k, prior?.[k], rooms, items),
            showValue(k, current?.[k], rooms, items)
        ])) : h("p", {
        class: "muted"
    }, "Данные предложения совпадают.");
}
async function requestDetail(id) {
    const [r, rooms, items, files, events, allReq, people] = await Promise.all([
        record("requests", id),
        records("rooms", true),
        records("equipment", true),
        associatedFiles("requests", id),
        records("events", true),
        records("requests", true),
        session.me.registries.team ? records("people", true) : []
    ]);
    const data = reqData(r);
    const currentEvent = events.find((e)=>same(e.id, r.event) && e.status === "confirmed");
    const own = same(session.me.id, r.owner), submitted = r.status === "submitted", editable = [
        "draft",
        "submitted",
        "revision"
    ].includes(r.status);
    const decides = can("request.decide", r) && (!session.me.decision_directions || (r.directions || []).every((d)=>session.me.decision_directions.includes(d)));
    const buttons = actions(editable && can("request.edit", r) && own && asyncButton("Изменить", ()=>requestEditor(r, "edit"), "", "edit"), [
        "draft",
        "revision"
    ].includes(r.status) && can("request.submit", r) && own && confirmAction("Отправить заявку", "Версия " + r.version + " поступит в очередь на согласование.", "request.submit", {
        id: r.id,
        version: r.version
    }), submitted && decides && decision(r, "approve", "Одобрить", "accent"), submitted && decides && decision(r, "revise", "На доработку", ""), submitted && decides && decision(r, "clarify", "Запросить уточнение", ""), submitted && decides && decision(r, "reject", "Отклонить", "danger"), r.status === "approved" && currentEvent && canAction("request.change") && own && asyncButton("Предложить изменение", ()=>requestEditor(r, "change", currentEvent ? reqData(currentEvent) : {}), "primary", "edit"), r.status === "approved" && currentEvent && canAction("request.rehearsal") && own && asyncButton("Запросить репетицию", ()=>requestEditor(r, "rehearsal", currentEvent ? reqData(currentEvent) : {})));
    const hist = await api("/api/v1/requests/" + encodeURIComponent(id) + "/history").catch((e)=>{
        if (e.status === 403) return [];
        throw e;
    });
    const hv = Array.isArray(hist) ? hist : hist.versions || [];
    const history = [
        ...hv
    ].sort((a, b)=>b.version - a.version).map((v, i, arr)=>{
        const prev = arr[i + 1], vd = v.data || v;
        return h("article", {}, h("strong", {}, "Версия " + v.version), h("div", {
            class: "row-meta"
        }, [
            v.at && when(v.at),
            v.actor_name || (v.actor === session.me.id ? session.me.name : getName(people, v.actor)),
            (vd.decision || v.decision) && mapped(labels.decisions, vd.decision || v.decision),
            vd.reason || v.reason
        ].filter(Boolean).join(" · ")), h("details", {}, h("summary", {}, prev ? "Изменённые поля" : "Исходные данные"), prev ? diff(vd, prev.data || prev, rooms, items) : dl(Object.fromEntries(Object.entries(versionNames).filter(([k])=>vd[k]).map(([k, t])=>[
                t,
                showValue(k, vd[k], rooms, items)
            ])))));
    });
    const originalId = r.base_request || r.parent_request || r.original_request || (r.project !== r.id ? r.project : null);
    const base = allReq.find((x)=>same(x.id, originalId));
    const compare = [
        "change",
        "rehearsal"
    ].includes(r.change_type) && base ? panel("Предложенные изменения", diff(data, r.status === "submitted" && currentEvent ? reqData(currentEvent) : reqData(base), rooms, items)) : null;
    const details = panel("Параметры заявки", dl({
        "Статус": status(r.status),
        "Версия": r.version,
        "Ежегодная серия": r.series_id && link("Выпуск "+r.edition_year,"series",r.series_id),
        "Вид": r.change_type === "rehearsal" ? "Репетиция" : r.change_type === "change" ? "Изменение мероприятия" : null,
        "Время": interval(data),
        "Монтаж с": data.setup_start && when(data.setup_start),
        "Демонтаж до": data.teardown_end && when(data.teardown_end),
        "Площадка": getName(rooms, data.room),
        "Направления": ds(data.directions),
        "Организатор": r.owner_name || r.organizer || null,
        "Контакты": data.contacts,
        "Описание и ТЗ": data.description,
        "Пожелания": data.note,
        "Утверждённое событие": currentEvent && link(firstName(currentEvent), "events", currentEvent.id)
    }));
    const eq = panel("Оборудование", table([
        "Позиция",
        "Количество",
        "Пояснение"
    ], (data.equipment || []).map((x)=>[
            link(getName(items, x.item), "equipment", x.item),
            x.qty,
            x.note || "—"
        ]), "Оборудование не запрашивалось"));
    const discussions = await chatFor(r);
    return [
        back("Все заявки", "requests"),
        sectionHead(firstName(r), "Заявка · версия " + r.version, buttons),
        compare,
        h("div", {
            class: "detail-grid" + (compare ? " sectiongap" : "")
        }, h("div", {}, details, eq, panel("Вложения", files.length ? attachmentLinks(files) : empty("Нет вложений"), editable && own && can("request.edit", r) && upload("requests", id))), h("div", {}, panel("История версий", h("div", {
            class: "history"
        }, history.length ? history : empty("История появится после сохранения"))))),
        h("div", {
            class: "sectiongap"
        }, discussions)
    ];
}
async function chatFor(r) {
    const root = r.base_request || r.parent_request || r.original_request || r.project || r.id;
    const [messages, files, eventRows, rootRequest] = await Promise.all([
        records("messages", true),
        records("files", true),
        records("events", true),
        root !== r.id ? record("requests",root).catch(error => {
            if (error.status === 404 || error.status === 403) return r;
            throw error;
        }) : r
    ]);
    const closed = ["skipped","rejected"].includes(rootRequest.status) || eventRows.some(event => event.project === root && event.event_type === "event" && event.status === "archived");
    r = rootRequest;
    const permitted = permittedDirection(r).filter((d)=>same(session.me.id, r.owner) || (session.me.directions || []).includes(d) || (session.me.directions || []).includes("*") || messages.some((m)=>related(m, "parent", root) && m.direction === d));
    const dirs = permitted.length ? permitted : permittedDirection(r).filter((d)=>messages.some((m)=>related(m, "parent", root) && (m.direction === d || m.directions?.includes(d))));
    if (!dirs.length) return panel("Переписка", empty("Нет доступных переписок", "История доступна участникам соответствующего направления.", "chat"));
    let selected = dirs[0];
    const comments = h("div", {
        class: "messages"
    }), controls = h("div", {
        class: "actions"
    });
    const select = h("select", {
        class: "standalone",
        "aria-label": "Направление переписки"
    }, dirs.map((d)=>h("option", {
            value: d
        }, mapped(directions(), d))));
    function draw() {
        const vals = messages.filter((m)=>related(m, "parent", root) && (m.direction === selected || m.directions?.includes(selected))).sort((a, b)=>String(a.at || a.created_at || a.created || a.updated || "").localeCompare(String(b.at || b.created_at || b.created || b.updated || "")));
        comments.replaceChildren(...vals.length ? vals.map((m)=>{
            const af = files.filter((f)=>[
                    f.parent,
                    f.parent_id,
                    f.object_id,
                    f.entity_id
                ].some((p)=>same(p, m.id)));
            return h("article", {
                class: "bubble"
            }, h("div", {
                class: "bubble-head"
            }, h("strong", {}, m.author_name || m.author || m.actor || m.owner_name || m.owner || "Участник"), when(m.at || m.created_at || m.created || m.updated)), h("p", {
                class: "multiline"
            }, m.text || m.body || m.title), attachmentLinks(af.length ? af : m.files || []));
        }) : [
            empty("Сообщений пока нет", "", "chat")
        ]);
        controls.replaceChildren();
        const owner = same(r.owner, session.me.id);
        const permittedReply = can("message.reply", r) && (!session.me.reply_directions || session.me.reply_directions.includes(selected));
        if (!closed && (owner ? can("message.send", r) : permittedReply) && r.status !== "archived") {
            controls.append(act(owner ? "Написать техгруппе" : "Ответить организатору", ()=>{
                const text = field("Сообщение", "textlong", "", {
                    required: true
                });
                const file = h("input", {
                    type: "file",
                    multiple: true,
                    accept: ".png,.jpg,.jpeg,.webp,.pdf,.txt"
                });
                let sent = null, attached = 0;
                formDialog("Сообщение · " + mapped(directions(), selected), [
                    text.el,
                    session.me.resources.includes("files") && h("label", {
                        class: "field"
                    }, h("span", {}, "Файлы"), file)
                ], async (key)=>{
                    if (!sent) sent = await command(owner ? "message.send" : "message.reply", {
                        id: r.id,
                        direction: selected,
                        text: text.read(),
                        files: []
                    }, key);
                    while(attached < file.files.length){
                        const fd = new FormData();
                        fd.append("file", file.files[attached]);
                        const mid = resultId(sent);
                        if (!mid) throw Error("Сообщение сохранено. Идентификатор для вложения отсутствует.");
                        await api("/api/v1/files?" + new URLSearchParams({
                            kind: "messages",
                            id: mid
                        }), {
                            method: "POST",
                            body: fd
                        });
                        attached++;
                    }
                    invalidate();
                }, "Отправить");
            }, "primary", "chat"));
        }
    }
    select.addEventListener("change", ()=>{
        selected = select.value;
        draw();
    });
    draw();
    return panel("Переписка по направлениям", h("div", {}, h("div", {
        class: "filters"
    }, select, controls), comments));
}
export async function messagesPage(id) {
    if (id) {
        const r = await record("requests", id);
        return [
            back("Все переписки", "messages"),
            sectionHead(firstName(r), "Переписка по заявке"),
            await chatFor(r)
        ];
    }
    const rows = (await records("requests")).filter(activeReq), box = h("div", {});
    const f = drawFilters({
        q: {
            label: "Найти заявку или мероприятие"
        },
        d: {
            label: "Направление",
            options: {
                "": "Все направления",
                ...directions()
            }
        }
    }, ({ q, d })=>{
        const matches = rows.filter((x)=>(!d || x.directions?.includes(d)) && firstName(x).toLowerCase().includes(q.toLowerCase()));
        box.replaceChildren(matches.length ? h("div", {
            class: "rows"
        }, matches.map((r)=>itemRow(r, "messages", ds(r.directions) || "Общие вопросы"))) : empty("Нет доступных диалогов"));
    });
    return [
        sectionHead("Переписка", "Обсуждение заявок и мероприятий по направлениям."),
        f,
        h("div", {
            class: "panel"
        }, box)
    ];
}
export async function eventsPage(id, archive = false) {
    const events = await records("events");
    if (id) {
        const r = await record("events", id), [rooms, bk, tasks, docs, sources] = await Promise.all([
            records("rooms", true),
            records("bookings", true),
            records("tasks", true),
            records("documents", true),
            records("sources", true)
        ]);
        const state = r.project && r.status!=="deleted" ? await api("/api/v1/events/"+encodeURIComponent(id)+"/state") : {};
        const purchases = state.project_purchases?.length ? await records("purchases",true) : [];
        const concerns = [
            state.equipment?.some(e=>e.state==="shortage") && "Не хватает оборудования. Проверьте отменённые брони.",
            state.equipment?.some(e=>e.state==="awaiting") && "Часть оборудования ожидает согласования.",
            state.pending_requests?.length && "Ожидают решения заявки на изменения.",
            state.external_origin?.status==="removed" && "Запись во внешнем календаре удалена. Проверьте расписание.",
            state.external_origin?.status==="changed" && "Название или время отличается от внешнего календаря."
        ].filter(Boolean);
        const project = r.project || r.request || r.id;
        const archived = r.status === "archived";
        const exportSources = sources.filter(source => source.can_export && source.adapter === "caldav");
        const exportButton = r.project && r.status==="confirmed" && !isExternal(r) && can("calendar.export", r) && exportSources.length > 0 &&
          act("Экспорт в CalDAV", () => {
            const dest = field("Календарь назначения", "select", exportSources[0].id, {choices:opts(exportSources),required:true});
            formDialog("Экспорт мероприятия в CalDAV", dest.el,
              key => command("calendar.export", {id:r.id, source_id:dest.read()}, key), "Подтвердить экспорт");
          }, "", "calendar");
        const createTask = can("task.save") && r.project && r.event_type === "event" &&
            r.status === "confirmed" && !isExternal(r) &&
            asyncButton("Новая задача", () => taskEditor({project:r.project,
                directions:(r.directions || []).filter(d => session.me.directions.includes(d))}), "", "plus");
        const inEvent = x => related(x,"event",project) && (!(x.event_id || x.anchor_event) || (x.event_id || x.anchor_event)===id);
        const relatedRows = [
            ...events.filter(e=>e.project && e.project===project && e.id!==id && !["cancelled","deleted"].includes(e.status)).map(e=>itemRow(e,"events",interval(e))),
            ...bk.filter(inEvent).map(x => itemRow(x, "bookings", interval(x))),
            ...tasks.filter(inEvent).map(x => itemRow(x,"tasks")),
            ...docs.filter(inEvent).map(x => itemRow(x,"documents")),
            ...purchases.filter(x=>x.project===project).map(x=>itemRow(x,"purchases"))
        ];
        const buttons = actions(annualControl(r),exportButton, r.event_type==="unavailable" && r.status==="confirmed" && (r.owner===session.me.id || can("event.archive")) && can("calendar.unblock") && confirmAction("Снять недоступность","Интервал снова станет доступным для согласования.","calendar.unblock",{id:r.id}), r.event_type === "event" && r.status==="confirmed" && can("event.archive", r) && confirmAction("В архив", "Неиспользованные резервы освободятся. Выданное останется на учёте до возврата. Открытые задачи будут приостановлены, предложения изменений закроются.", "event.archive", {
            id: r.id
        }), archived && r.event_type === "event" && can("event.restore", r) && confirmAction("Восстановить", "Мероприятие будет возвращено в работу.", "event.restore", {
            id: r.id
        }), archived && r.event_type === "event" && can("event.delete", r) && confirmAction("Удалить", "Будет запущена очистка переписки и вложений. Операция необратима.", "event.delete", {
            id: r.id
        }, "danger"));
        return [
            back(archived ? "Архив" : "Мероприятия", archived ? "archive" : "events"),
            sectionHead(firstName(r), interval(r), actions(createTask, buttons)),
            !archived && concerns.length>0 && h("div",{class:"alert info"},concerns.join(" ")),
            state.delivered?.length > 0 && panel("Доставлено на мероприятие", state.delivered.map(entry =>
                h("div", {class:"loan-row"}, h("div", {}, link(entry.title, "equipment", entry.item),
                    h("div", {class:"muted"}, getName(rooms,entry.room) + " · " + entry.qty + " " + entry.unit),
                    entry.responsible && h("div", {class:"gear-place"}, "Ответственный · " + entry.responsible)),
                    collectButton(entry)))),
            h("div", {
                class: "detail-grid"
            }, panel("Мероприятие", dl({
                "Статус": status(r.status),
                "Площадка": getName(rooms, r.room),
                "Время": interval(r),
                "Монтаж": r.setup_start && when(r.setup_start),
                "Демонтаж": r.teardown_end && when(r.teardown_end),
                "Направления": ds(r.directions),
                "Описание": r.description,
                "Предупреждения": r.warnings?.join("\n"),
                "Заявка и изменения": r.project && link("Открыть заявку", "requests", project),
                "Переписка": r.project && link("Открыть по направлениям", "messages", project)
            })), panel("Связанные записи", h("div", {
                class: "rows"
            }, relatedRows.length ? relatedRows : empty("Связанных записей пока нет"))))
        ];
    }
    const vals = events.filter((x)=>archive ? x.status === "archived" : ![
            "archived",
            "deleted",
            "cancelled"
        ].includes(x.status));
    return [
        sectionHead(archive ? "Архив мероприятий" : "Мероприятия",
            archive ? "Закрытые мероприятия и восстановление." : [
                "Мероприятие появится в календаре после одобрения заявки. ",
                creationHint("request.create", "Создавать черновики", "Организатор")
            ],
            !archive && can("request.create") && asyncButton("Заявка на мероприятие", () => requestEditor(), "primary", "plus")),
        h("div", {
            class: "panel"
        }, vals.length ? h("div", {
            class: "rows"
        }, vals.map((x)=>itemRow(x, "events", interval(x)))) : empty(archive ? "Архив пуст" : "Подтверждённых мероприятий пока нет"))
    ];
}
const calState = {
    day: null,
    mode: "month",
    layer: null
};
async function timeTools() {
    // Load the local D3 distribution only when a time-based view is opened.
    await import("./vendor/d3.v7.min.js");
    return globalThis.d3;
}

function calRange(d3) {
    const key = calState.day || dayKey();
    const day = new Date(key + "T00:00:00Z");
    const keyOf = date => date.toISOString().slice(0, 10);
    if (calState.mode === "day") return {start: key, n: 1};
    if (calState.mode === "week") return {start: keyOf(d3.utcMonday.floor(day)), n: 7};
    // The grid operates on civil date labels. Query bounds are converted into
    // instants in the user's timezone by bounds(), including DST transitions.
    const month = d3.utcMonth.floor(day);
    const first = d3.utcMonday.floor(month);
    const last = d3.utcMonday.ceil(d3.utcMonth.offset(month, 1));
    return {start: keyOf(first), n: d3.utcDay.count(first, last)};
}
function changeCal(shift) {
    let day = calState.day || dayKey();
    if (calState.mode === "month") {
        const d = new Date(day.slice(0, 7) + "-01T12:00:00Z");
        d.setUTCMonth(d.getUTCMonth() + shift);
        day = d.toISOString().slice(0, 10);
    } else day = isoShift(day, shift * (calState.mode === "week" ? 7 : 1));
    calState.day = day;
    refresh();
}
function intervalIntersect(r, range) {
    return new Date(r.start) < new Date(range.end) && new Date(r.end || r.start) > new Date(range.start);
}
function calendarItem(r, rooms, sources, events) {
    const known = events.find((x)=>same(x.id, r.id) || same(x.id, r.event) || same(x.id, r.event_id));
    const details = dl({
        "Время": interval(r),
        "Площадка": r.room && getName(rooms, r.room),
        "Слой": r.source && getName(sources, r.source),
        "Тип": mapped(labels.events, r.kind),
        "Мероприятие": known && link(firstName(known), "events", known.id)
    });
    modal(r.title || "Занято", details);
}
export async function calendarPage() {
    const { start, n } = calRange(await timeTools()), range = bounds(start, n), [res, rooms, sources, events] = await Promise.all([
        api("/api/v1/calendar?" + new URLSearchParams(range)),
        records("rooms", true),
        records("sources", true),
        records("events", true)
    ]);
    const rows = Array.isArray(res) ? res : res.items || [];
    const layerNames = new Map([
        [
            "local",
            "Мероприятия и занятость"
        ]
    ]);
    for (const s of sources.filter((s)=>[
            "ics",
            "caldav"
        ].includes(s.adapter)))layerNames.set(String(s.id), firstName(s));
    for (const r of rows)if (r.source) layerNames.set(String(r.source), r.source_name || getName(sources, r.source));
    const disabled = calState.layer ?? new Set();
    calState.layer = disabled;
    const date = calState.day || dayKey(), tb = h("div", {
        class: "calendar-bar"
    }, h("div", {
        class: "date-switch"
    }, act("Назад", ()=>changeCal(-1), "small", "left"), h("strong", {}, calState.mode === "month" ? new Intl.DateTimeFormat("ru-RU", {
        month: "long",
        year: "numeric",
        timeZone: "UTC"
    }).format(new Date(date + "T12:00:00Z")) : calState.mode === "week" ? when(range.start, "day") + " – " + when(localToISO(isoShift(start, 6) + "T12:00"), "day") : when(range.start, "day")), act("Далее", ()=>changeCal(1), "small", "right"), act("Сегодня", ()=>{
        calState.day = dayKey();
        refresh();
    }, "small")), segment({
        month: "Месяц",
        week: "Неделя",
        day: "День"
    }, calState.mode, (v)=>{
        calState.mode = v;
        refresh();
    }));
    const layers = h("div", {
        class: "cal-scope"
    }, h("strong", {
        class: "tiny"
    }, "Слои"), [
        ...layerNames
    ].map(([id, name])=>{
        const inp = h("input", {
            type: "checkbox",
            checked: !disabled.has(id)
        });
        inp.addEventListener("change", ()=>{
            if (inp.checked) disabled.delete(id);
            else disabled.add(id);
            draw();
        });
        return h("label", {
            class: "check"
        }, inp, name);
    }));
    const selectedPanel = h("div", {}), weekLabels = [
        "Пн",
        "Вт",
        "Ср",
        "Чт",
        "Пт",
        "Сб",
        "Вс"
    ];
    function slot(day, rows) {
        const start = localToISO(day + "T10:00"), end = localToISO(day + "T11:00");
        const active = rows.sort((a, b)=>new Date(a.start) - new Date(b.start));
        const owned = events.filter(e => e.owner === session.me.id && e.event_type === "event" && e.status === "confirmed");
        const chooseEvent = () => {
            const target = field("Мероприятие", "select", owned[0].id, {
                choices: Object.fromEntries(owned.map(e => [e.id, firstName(e) + " · " + when(e.start, "day")]))
            });
            modal("Репетиция", h("div", {class:"form"}, target.el,
                asyncButton("Выбрать время и зал", async () => {
                    const event = owned.find(e => e.id === target.read());
                    const root = await record("requests", event.project);
                    return requestEditor(root, "rehearsal", {...event, slot:{start,end}});
                }, "primary")));
        };
        modal(when(start, "long"), h("div", {}, active.length ? h("div", {
            class: "rows"
        }, active.map((r)=>h("div", {
                class: "row"
            }, h("div", {
                class: "grow"
            }, h("strong", {}, r.title || "Занято"), h("div", {
                class: "row-meta"
            }, interval(r) + " · " + getName(rooms, r.room)))))) : empty("На этот день записей нет"), can("request.create") && asyncButton("Подать заявку на этот день", ()=>requestEditor(null, "create", {
                start,
                end
            }), "primary", "plus"), owned.length > 0 && canAction("request.rehearsal") &&
                act("Запросить репетицию", chooseEvent, "", "calendar")));
    }
    function draw() {
        const visible = rows.filter((r)=>!disabled.has(String(r.source || "local")));
        if (calState.mode === "day") {
            const list = visible.filter((r)=>intervalIntersect(r, range));
            selectedPanel.replaceChildren(panel("Расписание дня", list.length ? h("div", {
                class: "rows"
            }, list.map((r)=>h("div", {
                    class: "row"
                }, h("div", {
                    class: "grow"
                }, h("strong", {}, r.title || "Занято"), h("div", {
                    class: "row-meta"
                }, interval(r))), act("Подробнее", ()=>calendarItem(r, rooms, sources, events), "small")))) : empty("В календаре нет записей"), (can("request.create") || canAction("request.rehearsal")) && act("Выбрать слот", ()=>slot(start, list), "small", "plus")));
            return;
        }
        const days = Array.from({
            length: n
        }, (_, i)=>{
            const day = isoShift(start, i), dr = bounds(day), ev = visible.filter((r)=>intervalIntersect(r, dr)).sort((a, b)=>new Date(a.start) - new Date(b.start));
            return h("div", {
                class: "cal-day" + (calState.mode === "month" && date.slice(0, 7) !== day.slice(0, 7) ? " other" : "")
            }, h("button", {
                class: "day-number" + (day === dayKey() ? " today" : ""),
                type: "button",
                "aria-label": "Выбрать " + day,
                onclick: ()=>slot(day, ev)
            }, String(+day.slice(-2))), ev.map((r)=>h("button", {
                    type: "button",
                    class: "cal-chip" + (r.source ? " external" : ""),
                    title: interval(r) + " " + (r.title || "Занято"),
                    onclick: ()=>calendarItem(r, rooms, sources, events)
                }, !r.all_day && h("time", {}, when(r.start, "time") + " "), r.title || "Занято")));
        });
        selectedPanel.replaceChildren(h("div", {
            class: "panel calendar"
        }, weekLabels.map((x)=>h("div", {
                class: "weekday"
            }, x)), days));
    }
    draw();
    return [
        sectionHead("Календарь", "Мероприятия, репетиции и занятость помещений · " + session.zone, actions(can("calendar.block") && act("Недоступность", ()=>blockCalendar(rooms), "", "clock"), can("request.create") && asyncButton("Новая заявка", ()=>requestEditor(), "primary", "plus"))),
        tb,
        layers,
        selectedPanel
    ];
}
function blockCalendar(rooms) {
    const f = {
        title: field("Причина", "text", "Команда занята", {
            required: true,
            wide: true
        }),
        room: field("Помещение", "select", "", {
            choices: {
                "": "Только загруженность команды",
                ...opts(rooms)
            }
        }),
        directions: field("Направления", "many", session.me.directions || [], {
            choices: directions()
        }),
        start: field("Начало · " + session.zone, "dt", "", {
            required: true
        }),
        end: field("Окончание", "dt", "", {
            required: true
        })
    };
    formDialog("Добавить недоступность", grid(Object.values(f)), (key)=>command("calendar.block", readFields(f), key), "Добавить");
}
const taskState = {
    view: "board",
    filters: {},
    zoom: 14,
    day: null
};
function checklistText(x) {
    return typeof x === "string" ? x : x.text || x.title || x.id || "";
}
export async function taskEditor(r = {}) {
    const [events, equipment, people] = await Promise.all([
        records("events", true),
        records("equipment", true),
        records("people", true)
    ]);
    const access = visibilityFields(r);
    const projectOptions = Object.fromEntries(events.filter((x)=>x.event_type==="event" && x.status==="confirmed").map((x)=>[
            x.project || x.id,
            firstName(x)
        ]));
    const f = {
        title: field("Название", "text", r.title, {
            required: true,
            wide: true
        }),
        description: field("Описание", "textlong", r.description, {
            wide: true,
            hint: "Поддерживается Markdown: **выделение**, списки, ссылки и таблицы."
        }),
        project: field("Мероприятие", "select", r.project || "", {
            choices: {
                "": "Без мероприятия",
                ...projectOptions
            }
        }),
        priority: field("Приоритет", "select", r.priority || "normal", {
            choices: labels.priority
        }),
        status: field("Статус", "select", normalizeStatus(r.status), {
            choices: taskStatus
        }),
        directions: field("Направления", "many", r.directions, {
            choices: {...session.me.task_directions, ...r.direction_names,
                ...Object.fromEntries((r.directions || []).filter(id => directions()[id]).map(id => [id, directions()[id]]))},
            wide: true
        }),
        visibility: access.visibility,
        visibility_groups: access.visibility_groups,
        assignees: field("Исполнители", "many", r.assignees || [], {
            choices: opts(people),
            wide: true
        }),
        links: field("Ссылки на материалы", "lines", r.links || [], {
            hint: "По одной ссылке http(s) в строке.",
            wide: true
        }),
        equipment: field("Оборудование", "many", (r.equipment || []).map((x)=>typeof x === "object" ? x.item : x), {
            choices: opts(equipment),
            wide: true
        }),
        start: field("Начало · " + session.zone, "dt", r.start),
        end: field("Дедлайн", "dt", r.end || r.deadline)
    };
    access.bind(f);
    const picker = drivePicker(route => {
        const value = location.origin + "/" + route;
        f.links.control.value = [...new Set([...f.links.read(), value])].join("\n");
    });
    if (picker) f.links.el = h("div", {class:"wide"}, f.links.el, picker);
    const checklist = repeater("Чек-лист", "Добавить пункт", r.checklist || [], (v)=>({
            text: field("Пункт", "text", checklistText(v), {
                required: true
            }),
            done: field("Выполнено", "check", v.done)
        }));
    const subs = repeater("Подзадачи", "Добавить подзадачу", r.subtasks || [], (v)=>({
            title: field("Подзадача", "text", checklistText(v), {
                required: true
            }),
            done: field("Закрыта", "check", v.done)
        }));
    formDialog(r.id ? "Изменить задачу" : "Новая задача", [
        grid(Object.values(f).flatMap(v => v === f.visibility_groups ? [v, access.help] : [v])),
        checklist.el,
        subs.el
    ], (key)=>{
        const data = readFields(f);
        if (data.visibility === "directions") data.visibility_groups = [];
        if (data.visibility === "groups" && !data.visibility_groups.length) throw Error("Выберите группу IAM");
        if (data.start && data.end && data.end < data.start) throw Error("Дедлайн раньше начала задачи");
        return command("task.save", {
            ...data,
            ...r.id ? {
                id: r.id,
                version: r.version
            } : {},
            checklist: checklist.read(),
            subtasks: subs.read()
        }, key);
    }, "Сохранить", {
        wide: true,
        after: returnTo("tasks")
    });
}
function paragraphText(txt) {
    return richText(txt);
}
function checklistView(arr) {
    return arr?.length ? h("ul", {
        class: "compact-list"
    }, arr.map((v)=>h("li", {}, v.done ? "✓ " : "", checklistText(v)))) : empty("Пунктов пока нет");
}
async function taskDetail(id) {
    const [r, events, equipment, files, people, audit] = await Promise.all([
        record("tasks", id),
        records("events", true),
        records("equipment", true),
        associatedFiles("tasks", id),
        records("people", true),
        api("/api/v1/records/" + encodeURIComponent(id) + "/audit")
    ]);
    const event = events.find((x)=>r.event_id ? same(x.id,r.event_id) : (same(x.project, r.project) && x.event_type==="event") || same(x.id, r.project));
    const comments = r.comments || [];
    const addComment = ()=>{
        const txt = field("Комментарий", "textlong", "", {
            required: true
        });
        formDialog("Комментарий к задаче", txt.el, (key)=>command("task.comment", {
                id,
                text: txt.read()
            }, key), "Добавить");
    };
    return [
        back("К задачам", taskState.view === "board" ? "board" : "tasks"),
        sectionHead(firstName(r), taskDirections(r), r.can_move && can("task.save", r) && asyncButton("Изменить задачу", ()=>taskEditor(r), "primary", "edit")),
        h("div", {
            class: "detail-grid"
        }, h("div", {}, panel("Содержание", dl({
            "Статус": status(r.status),
            "Видимость": taskAudience(r),
            "Приоритет": mapped(labels.priority, r.priority),
            "Описание": r.description && paragraphText(r.description),
            "Начало": r.start && when(r.start),
            "Дедлайн": (r.end || r.deadline) && when(r.end || r.deadline),
            "Исполнители": r.assignees?.map((a)=>getName(people, a)).join(", "),
            "Мероприятие": event && link(firstName(event), "events", event.id),
            "Оборудование": r.equipment?.map((i)=>getName(equipment, typeof i === "object" ? i.item : i)).join(", "),
            "Материалы": r.links?.length ? h("div", {
                class: "attachment-list"
            }, r.links.filter((v)=>/^https?:\/\//i.test(v)).map((v)=>h("a", {
                    href: v,
                    rel: "noopener noreferrer",
                    target: "_blank"
                }, v))) : null
        })), panel("Комментарии", comments.length ? h("div", {
            class: "messages"
        }, comments.map((c)=>h("article", {
                class: "bubble"
            }, h("div", {
                class: "bubble-head"
            }, c.author_name || c.author || c.actor, c.at && when(c.at)), paragraphText(c.text || c)))) : empty("Комментариев пока нет"), can("task.comment", r) && act("Добавить", addComment, "small", "plus"))), h("div", {}, panel("Чек-лист", checklistView(r.checklist)), panel("Подзадачи", checklistView(r.subtasks)), panel("Вложения", files.length ? attachmentLinks(files) : empty("Вложений пока нет"), r.can_move && can("task.save", r) && upload("tasks", id)), panel("Журнал изменений", audit.length ? table([
            "Время",
            "Операция",
            "Участник"
        ], audit.map((a)=>[
                when(a.at),
                mapped({
                    "task.save": "Сохранение задачи",
                    "task.comment": "Комментарий",
                    "file.upload": "Приложен файл"
                }, a.action),
                getName(people, a.actor)
            ])) : empty("Изменений пока нет"))))
    ];
}
function syncTaskUser() {
    if (taskState.user !== session.me.id) {
        taskState.user = session.me.id;
        taskState.filters = {};
        taskState.view = "board";
    }
}

export async function tasksPage(id, view = "list", direction = "") {
    syncTaskUser();
    if (id) return taskDetail(id);
    if (direction) taskState.filters = {d:direction};
    taskState.view = view;
    const [tasks, events, people] = await Promise.all([
        records("tasks"), records("events", true), records("people", true)
    ]);
    const output = h("div", {});
    const mayCreate = can("task.save");
    const pending = new Set();
    const message = h("div", {role:"alert", class:"task-error"});
    const assignees = [...new Set(tasks.flatMap(task => task.assignees || []))];
    const definitions = {
        q: {label:"Поиск по названию и описанию"},
        s: {label:"Статус", options:{"":"Все статусы", ...taskStatus,
            ...Object.fromEntries(tasks.filter(t => t.status && !taskStatus[t.status])
                .map(t => [t.status, mapped(labels.statuses, t.status)]))}},
        d: {label:"Направление", options:{"":"Все направления", ...directions(),
            ...session.me.task_directions, ...Object.assign({}, ...tasks.map(t => t.direction_names))}},
        a: {label:"Исполнитель", options:{"":"Все исполнители",
            ...Object.fromEntries(assignees.map(person => [person, getName(people, person)]))}},
        event: {label:"Мероприятие", options:{"":"Все мероприятия",
            ...Object.fromEntries(events.filter(e => e.event_type === "event")
                .map(e => [e.project || e.id, firstName(e)]))}}
    };
    const mine = field("Мои задачи", "check", taskState.filters.mine);
    const late = field("Просрочены", "check", taskState.filters.late);
    for (const [key, def] of Object.entries(definitions)) def.value = taskState.filters[key];
    const controls = filters(definitions, draw);
    controls.el.className += " task-filters";
    const reset = act("Сбросить фильтры", () => {
        taskState.filters = {};
        refresh();
    }, "small subtle");
    mine.control.addEventListener("change", draw);
    late.control.addEventListener("change", draw);
    function draw() {
        const {q, s, d, a, event} = controls.values;
        taskState.filters = {...controls.values, mine:mine.read(), late:late.read()};
        const term = q.toLowerCase().trim();
        const rows = tasks.filter(t => (s ? t.status === s : t.status !== "archived")
            && (!d || t.directions?.includes(d)) && (!a || t.assignees?.includes(a))
            && (!event || same(t.project,event))
            && (!mine.read() || t.assignees?.includes(session.me.id)) && (!late.read() || overdue(t))
            && (firstName(t) + " " + (t.description || "")).toLowerCase().includes(term));
        const scroll = output.querySelector(".board")?.scrollLeft || 0;
        const filtered = Object.values(taskState.filters).some(Boolean);
        reset.hidden = !filtered;
        const note = rows.length ? null : h("div", {class:"task-empty"},
            filtered ? "По выбранным условиям задач нет." : "Задач пока нет.",
            !filtered && mayCreate && " Начните с кнопки «Новая задача».");
        output.replaceChildren();
        if (note) output.append(note);
        if (view === "board" && s !== "archived") {
            const board = taskBoard(rows, people, events, move, pending);
            output.append(board);
            board.scrollLeft = scroll;
        } else if (rows.length) {
            output.append(h("div", {class:"panel"}, table(
                ["Задача", "Статус", "Направления", "Исполнители", "Приоритет", "Дедлайн"],
                rows.map(t => [
                    link(firstName(t), "tasks", t.id), status(t.status), taskDirections(t) || "—",
                    (t.assignees || []).map(id => getName(people,id)).join(", ") || "—",
                    mapped(labels.priority,t.priority),
                    t.end || t.deadline ? h("span", {class:overdue(t) ? "overdue" : ""}, when(t.end || t.deadline)) : "—"
                ]))));
        }
    }
    async function move(task, status) {
        if (pending.has(task.id) || status === normalizeStatus(task.status)) return;
        pending.add(task.id);
        message.replaceChildren();
        draw();
        try {
            const updated = await command("task.save", {id:task.id, version:task.version, status});
            Object.assign(task, updated);
            notice(firstName(task) + " · " + taskStatus[status], "task");
        } catch (err) {
            message.replaceChildren(h("span", {}, err.message), act("Обновить доску", refresh, "small", "refresh"));
        } finally {
            pending.delete(task.id);
            if (output.isConnected) draw();
        }
    }
    draw();
    return [
        sectionHead("Задачи", mayCreate ? null : "Для изменения задач нужно право «Вести задачи» и доступ к направлению.",
            actions(session.me.iam_admin && act("Направления", directionManager),
                mayCreate && asyncButton("Новая задача", () => {
                    const direction = controls.values.d;
                    return taskEditor({directions:session.me.task_directions?.[direction] ? [direction] : []});
                }, "primary", "plus"))),
        h("div", {class:"task-tabs"},
            h("nav", {class:"view-switch", "aria-label":"Представление задач"},
                link("Канбан", "board", "", view === "board" ? "here" : ""),
                link("Список", "tasks", "", view === "list" ? "here" : ""),
                link("Таймлайн", "timeline")),
            actions(mine.el, late.el, reset)),
        controls.el, message, output
    ];
}
export async function timelinePage() {
    syncTaskUser();
    const [ts, ev, people, d3] = await Promise.all([
        records("tasks", true),
        records("events", true),
        records("people", true),
        timeTools()
    ]);
    const day = taskState.day || dayKey(), range = bounds(day, taskState.zoom), start = +new Date(range.start), end = +new Date(range.end);
    const scale = d3.scaleUtc().domain([new Date(start), new Date(end)]).range([0, 100]).clamp(true);
    const area = h("div", {});
    const recordsAll = [
        ...ts.map((v)=>({
                ...v,
                _kind: "tasks"
            })),
        ...ev.filter((v)=>![
                "archived",
                "deleted"
            ].includes(v.status)).map((v)=>({
                ...v,
                _kind: "events"
            }))
    ];
    const f = drawFilters({
        q: {
            label: "Поиск на таймлайне"
        },
        k: {
            label: "Показать",
            options: {
                "": "Мероприятия и задачи",
                events: "Мероприятия",
                tasks: "Задачи"
            }
        },
        d: {
            label: "Направление",
            options: {
                "": "Все направления",
                ...directions(), ...session.me.task_directions, ...Object.assign({}, ...ts.map(t => t.direction_names))
            },
            value: taskState.filters.d
        },
        s: {
            label: "Статус",
            options: {
                "": "Все статусы",
                ...Object.fromEntries([
                    ...new Set(recordsAll.map((x)=>x.status).filter(Boolean))
                ].map((s)=>[
                        s,
                        mapped(labels.statuses, s)
                    ]))
            }
        },
        a: {
            label: "Исполнитель",
            options: {
                "": "Все исполнители",
                ...Object.fromEntries([
                    ...new Set(ts.flatMap((t)=>t.assignees || []))
                ].map((i)=>[
                        i,
                        getName(people, i)
                    ]))
            }
        },
        p: {
            label: "Мероприятие",
            options: {
                "": "Все мероприятия",
                ...Object.fromEntries(ev.map((e)=>[
                        e.project || e.id,
                        firstName(e)
                    ]))
            }
        }
    }, ({ q, k, d, s, a, p })=>{
        taskState.filters.d = d;
        const rows = recordsAll.filter((e)=>(!k || e._kind === k) && (!d || e.directions?.includes(d)) && (!s || e.status === s) && (!a || e.assignees?.includes(a)) && (!p || same(e.project || e.id, p)) && (firstName(e) + " " + (e.description || "")).toLowerCase().includes(q.toLowerCase()));
        const undated = rows.filter((x)=>x._kind === "tasks" && !x.end && !x.deadline);
        const ranged = rows.filter((r)=>{
            const a = r.start || r.end || r.deadline, b = r.end || r.deadline || r.start;
            return (r._kind !== "tasks" || r.end || r.deadline) && a && new Date(a) < end && new Date(b) >= start;
        }).sort((a, b)=>new Date(a.start || a.end || a.deadline) - new Date(b.start || b.end || b.deadline));
        const ticks = scale.ticks(5).filter(date => scale(date) < 98);
        area.replaceChildren(h("section", {
            class: "panel timeline"
        }, h("div", {
            class: "axis"
        }, h("div", {
            class: "time-label"
        }, "Запись"), h("div", {
            class: "axis-marks"
        }, ticks.map(date=>h("span",{style:{left:scale(date)+"%"}},when(date,"day").split(" ").slice(0,2).join(" "))))), ranged.length ? ranged.map((r)=>{
            const a = new Date(r.start || r.end || r.deadline), b = new Date(r.end || r.deadline || r.start), left = Math.min(99, scale(a)), right = Math.max(left, scale(b));
            return h("div", {
                class: "time-row"
            }, h("div", {
                class: "time-label"
            }, link(firstName(r), r._kind, r.id), h("div", {
                class: "tiny"
            }, r.start && r.end ? interval(r) : when(r.end || r.deadline || r.start))), h("div", {
                class: "track"
            }, h("a", {
                class: "bar " + (r._kind === "tasks" ? "task " : "") + (!r.start || +a === +b ? "point" : ""),
                style: {
                    left: left + "%",
                    width: Math.max(.7, right - left) + "%"
                },
                href: url(r._kind, r.id),
                title: firstName(r) + " · " + interval(r),
                "aria-label": firstName(r)
            })));
        }) : empty("В выбранном интервале записей нет")), h("div", {
            class: "sectiongap"
        }, panel("Задачи без дедлайна", undated.length ? h("div", {
            class: "rows"
        }, undated.map((t)=>itemRow(t, "tasks", ds(t.directions)))) : empty("Все выбранные задачи имеют срок"))));
    });
    return [
        sectionHead("Таймлайн", "Мероприятия, репетиции и сроки задач.", link("Открыть канбан","board","","btn")),
        h("div", {
            class: "calendar-bar"
        }, h("div", {
            class: "date-switch"
        }, act("Назад", ()=>{
            taskState.day = isoShift(day, -taskState.zoom);
            refresh();
        }, "small", "left"), act("Сегодня", ()=>{
            taskState.day = dayKey();
            refresh();
        }, "small"), act("Далее", ()=>{
            taskState.day = isoShift(day, taskState.zoom);
            refresh();
        }, "small", "right")), segment({
            7: "Неделя",
            14: "2 недели",
            30: "Месяц"
        }, String(taskState.zoom), (v)=>{
            taskState.zoom = +v;
            refresh();
        })),
        f,
        area
    ];
}
