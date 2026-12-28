import {
    session, labels, h, act, actions, asyncButton, switchAccount, url, link, nav, icon, firstName, getName, opts, mapped,
    directions, ds, can, canAction, status, isExternal, exBadge, sectionHead, panel, empty, dl, table, itemRow, back, when,
    interval, notice, api, records, record, command, modal, formDialog, field, grid, readFields, confirmAction, refresh, filters, upload, associatedFiles, attachmentLinks, invalidate, safeLink, lineList
} from "./ui.js";
import {formTabs, formsPage, adminFields, personalPanel, openBioEditor} from "./forms.js";
const vis = {
    team: "Техгруппа",
    public: "Все допущенные пользователи",
    private: "Частный источник"
}, impacts = {
    info: "Информация",
    warn: "Предупреждает",
    block: "Блокирует бронь помещения"
};
const localLabels = Object.fromEntries(Object.entries(labels.kinds).filter(([key])=>![
        "tokens",
        "jobs"
    ].includes(key)));
const actionNames = {
    "series.create":"Создать ежегодную серию",
    "series.update":"Изменить ежегодную серию",
    "series.generate":"Подготовить год",
    "series.skip":"Пропустить год",
    "read": "Чтение",
    "request.create": "Создание заявки",
    "request.edit": "Редактирование заявки",
    "request.submit": "Подача заявки",
    "request.change": "Изменение и репетиция",
    "request.decide": "Согласование заявки",
    "message.send": "Сообщение организатора",
    "message.reply": "Ответ от имени техгруппы",
    "room.save": "Помещения",
    "calendar.block": "Недоступность",
    "calendar.unblock": "Снять недоступность",
    "equipment.save": "Карточки оборудования",
    "stock.reserve": "Резерв",
    "stock.cancel": "Отмена брони",
    "stock.issue": "Выдача",
    "stock.take": "Взять на себя",
    "stock.deliver": "Перенести всё своё в помещение",
    "stock.collect": "Забрать оборудование из помещения",
    "stock.give_back": "Вернуть взятое",
    "stock.ask": "Запросить личную вещь",
    "stock.withdraw": "Отменить свой запрос",
    "stock.return": "Возврат",
    "stock.consume": "Списание",
    "stock.move": "Перемещение",
    "stock.approval": "Внешнее согласование",
    "stock.consent": "Согласие на выдачу своих вещей",
    "equipment.autoapprove": "Автосогласование своих вещей",
    "calendar.export": "Публикация в CalDAV",
    "task.save": "Задачи",
    "task.comment": "Комментарии к задачам",
    "document.save": "Документы",
    "purchase.save": "Закупки",
    "purchase.receive": "Приёмка",
    "purchase.correct": "Корректировка прихода",
    "compensation.create": "Пакет компенсации",
    "compensation.send": "Отправка компенсации",
    "event.archive": "Архивация",
    "event.restore": "Восстановление",
    "event.delete": "Удаление",
    "source.save": "Настройки источника",
    "source.preview": "Пробный импорт",
    "source.test": "Проверка источника",
    "source.sync": "Обновление источника",
    "source.code": "Загрузка адаптера",
    "source.activate": "Активация адаптера",
    "external.convert": "Создать заявку по событию",
    "external.note": "Локальные примечания",
    "job.retry": "Повтор доставки",
    "webhook.save": "Исходящие вебхуки"
};
const countLabels = {
    created: "Будут созданы",
    changed: "Будут обновлены",
    deleted: "Отменены или удалены",
    unchanged: "Без изменений"
};
export function formErrorView(error) {
    return panel("Экран недоступен", h("div", {}, h("p", {
        class: "alert"
    }, error.message || String(error)), h("div", {
        class: "sectiongap"
    }, act("Обновить", ()=>{
        invalidate();
        refresh();
    }, "", "refresh"))));
}
async function copyText(v) {
    if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(v);
        notice("Текст скопирован");
    } else {
        const txt = h("textarea", {
            class: "standalone",
            readonly: true,
            "aria-label": "Текст для копирования"
        });
        txt.value = v;
        modal("Копирование", txt);
        txt.focus();
        txt.select();
    }
}
export async function docsPage(id) {
    const team=session.me.registries?.team && !session.miniSession;
    if (team && id?.startsWith("wf-")) return formsPage(id);
    const docs = await records("documents");
    if (id) {
        const [r, files] = await Promise.all([
            record("documents", id),
            associatedFiles("documents", id)
        ]);
        const edit = ()=>{
            const choices = {draft:"Черновик", sent:"Отправлен", confirmed:"Подтверждён", declined:"Отклонён"};
            const allowed = Object.fromEntries(Object.entries(choices).filter(([k]) =>
                canAction(k === "draft" ? "document.save" : "document." + k)));
            const f = {
                text: field("Текст документа", "textlong", r.text, {
                    required: true,
                    wide: true
                }),
                status: field("Состояние", "select", allowed[r.status] ? r.status : "", {
                    choices: {"":"Выберите состояние", ...allowed}, required:true
                })
            };
            f.text.control.readOnly = !canAction("document.save");
            formDialog("Редактировать документ", grid(Object.values(f)), (key)=>command("document.save", {
                    id: r.id, version: r.version,
                    status:f.status.read(),
                    ...(canAction("document.save") ? {text:f.text.read()} : {})
                }, key), "Сохранить", {
                wide: true
            });
        };
        return [
            back("Документы", "documents"),
            sectionHead(firstName(r), r.template ? "Шаблон · " + r.template + " · версия " + (r.template_version || 1) : null, actions(h("a", {
                class: "btn",
                href: "/api/v1/documents/" + encodeURIComponent(r.id) + "/export"
            }, icon("download"), "Скачать DOCX"), asyncButton("Копировать текст", ()=>copyText(r.text || "")), !isExternal(r) && r.current !== false && !r.archived && can("document.save", r) && act("Редактировать", edit, "primary", "edit"))),
            h("div", {
                class: "detail-grid"
            }, h("div", {}, panel("Текст документа", h("p", {
                class: "multiline"
            }, r.text || "Текст отсутствует")), panel("Приложения", files.length ? attachmentLinks(files) : empty("Приложений пока нет"), r.current !== false && !r.archived && canAction("document.save") && upload("documents", id))), h("div", {}, panel("Данные документа", dl({
                "Статус": status(r.status),
                "Версия данных": r.data_version,
                "Прежний статус": r.prior_status && status(r.prior_status),
                "Новая заявка": r.superseded_by_request && link("Открыть","requests",r.superseded_by_request),
                "Совет по заполнению": r.hint,
                "Связанная заявка": (r.request_id || r.project) && link("Открыть заявку", "requests", r.request_id || r.project),
                "Направления": ds(r.directions)
            }))))
        ];
    }
    const box = h("div", {});
    const draw = ({ q, s })=>{
        const rows = docs.filter((d)=>(!s || s === d.status) && (firstName(d) + " " + (d.text || "")).toLowerCase().includes(q.toLowerCase()));
        box.replaceChildren(table([
            "Документ",
            "Статус",
            "Направления",
            "Версия данных"
        ], rows.map((r)=>[
                link(firstName(r), isExternal(r) ? "external" : "documents", r.id),
                status(r.status),
                ds(r.directions) || "—",
                r.data_version ?? "—"
            ]), "Документов по этому фильтру нет"));
    };
    const f = filters({
        q: {
            label: "Поиск по названию и тексту"
        },
        s: {
            label: "Статус",
            options: {
                "": "Все статусы",
                draft: "Черновик",
                sent: "Отправлен",
                confirmed: "Подтверждён",
                declined: "Отклонён"
            }
        }
    }, draw);
    draw(f.values);
    return [
        sectionHead("Документы", "", team && canAction("document.save") && link("Создать по шаблону","documents","wf-templates","btn primary")),
        ...(team ? [formTabs("registry",canAction("document.save"))] : []),
        f.el,
        h("div", {
            class: "panel"
        }, box)
    ];
}
async function sourceEditor(r = {}) {
    const rooms = await records("rooms", true);
    const f = {
        title: field("Название", "text", r.title, {
            required: true,
            wide: true
        }),
        adapter: field("Тип источника", "select", r.adapter || "demo", {
            choices: labels.origins
        }),
        visibility: field("Видимость", "select", r.visibility || "team", {
            choices: vis
        }),
        url: field("Адрес ICS или коллекции CalDAV", "url", r.url, {
            hint: "Для сети укажите разрешённый в YAML HTTPS-адрес.",
            wide: true
        }),
        slot: field("Выделенный слот Python", "text", r.slot, {
            hint: "Слот должен быть закреплён за этим источником в YAML.",
            wide: true
        }),
        entities: field("Сущности", "many", r.entities || [
            "calendar",
            "equipment"
        ], {
            choices: labels.entities, descriptions:session.me.access_help?.resources,
            wide: true
        }),
        directions: field("Направления", "many", r.directions || [], {
            choices: directions(),
            wide: true
        }),
        room: field("Помещение", "select", r.room || "", {
            choices: {
                "": "Без привязки",
                ...opts(rooms)
            }
        }),
        impact: field("Влияние на бронь", "select", r.impact || "info", {
            choices: impacts
        }),
        interval_minutes: field("Обновление каждые N минут", "number", r.interval_minutes || 0, {
            required: true,
            min: 0,
            max: 525600,
            step: 1,
            hint: "0 — только вручную."
        })
    };
    const limits = r.operation_limits || session.me.config.new_source_operations;
    const capabilities = Object.fromEntries(limits.map(op => [op, session.me.config.source_operations[op]]));
    f.operations = field("Разрешённые операции", "many", r.operations || limits, {
        choices: capabilities, descriptions:session.me.access_help?.keys, wide: true, hint: "Доступ ограничивают также настройки сервера и права группы."
    });
    const content = field("Данные iCalendar для автономного импорта", "textlong", "", {
        hint: "Можно вставить содержимое .ics вместо сетевой подписки.",
        wide: true
    });
    formDialog(r.id ? "Настройки источника" : "Новый источник", [
        grid(Object.values(f)),
        h("details", {}, h("summary", {}, "Локальный календарь"), content.el)
    ], (key)=>{
        const d = readFields(f);
        if (!d.entities.length) throw Error("Выберите хотя бы один тип сущности");
        if (d.impact === "block" && !d.room) throw Error("Для блокировки укажите помещение");
        if (content.read()) d.config = {
            content: content.read(),
            timezone: session.zone
        };
        return command("source.save", {
            ...d,
            ...r.id ? {
                id: r.id
            } : {}
        }, key);
    }, "Сохранить", {
        wide: true,
        after: (result)=>{
            notice("Источник сохранён");
            if (result.id) nav("sources", result.id);
            refresh();
        }
    });
}
function sourceAction(r, action, title) {
    return asyncButton(title, async ()=>{
        if (action === "sync") {
            formDialog(title, h("p", {}, "Источник «" + firstName(r) + "» будет поставлен в очередь обновления."), (key)=>command("source.sync", {
                    id: r.id
                }, key), "Обновить");
            return;
        }
        const result = await command("source." + action, {
            id: r.id
        });
        modal(title, h("div", {}, h("p", {
            class: "alert info"
        }, "Источник доступен. Полученные данные прошли проверку."), result.counts && h("div", {
            class: "sectiongap"
        }, dl(Object.fromEntries(Object.entries(result.counts).map(([key, val])=>[
                mapped(countLabels, key),
                val
            ]))))));
    }, action === "sync" ? "primary" : "", "refresh");
}
function uploadCode(r) {
    return act("Загрузить Python-файл", ()=>{
        const input = h("input", {
            type: "file",
            accept: ".py",
            "aria-label": "Python-адаптер",
            required: true
        });
        formDialog("Версия Python-адаптера", h("label", {
            class: "field"
        }, h("span", {}, "Файл .py"), input), async ()=>{
            const f = input.files[0];
            if (!f) throw Error("Выберите файл .py");
            const data = new FormData();
            data.append("file", f);
            await api("/api/v1/sources/" + encodeURIComponent(r.id) + "/code", {
                method: "POST",
                body: data
            });
            invalidate();
        }, "Загрузить");
    }, "", "file");
}
export async function sourcesPage(id) {
    const sources = await records("sources");
    if (id) {
        const [r, rooms, ex] = await Promise.all([
            record("sources", id),
            records("rooms", true),
            records("external", true)
        ]);
        const allowed = op => can(op, r) && r.operations?.includes(op);
        const buttons = actions(can("source.save", r) && asyncButton("Настройки", ()=>sourceEditor(r), "", "settings"), allowed("source.test") && sourceAction(r, "test", "Проверить подключение"), allowed("source.preview") && sourceAction(r, "preview", "Пробный импорт"), allowed("source.sync") && sourceAction(r, "sync", "Обновить сейчас"));
        const rv = ex.filter((x)=>String(x.source) === String(r.id));
        return [
            back("Источники данных", "sources"),
            sectionHead(firstName(r), mapped(labels.origins, r.adapter), buttons),
            h("div", {
                class: "detail-grid"
            }, h("div", {}, panel("Источник", dl({
                "Видимость": mapped(vis, r.visibility),
                "Помещение": r.room && getName(rooms, r.room),
                "Влияние на бронь": mapped(impacts, r.impact),
                "Направления": ds(r.directions),
                "Сущности": (r.entities || []).map((e)=>mapped(labels.entities, e)).join(", "),
                "Адрес": r.url,
                "Слот": r.slot,
                "Операции": r.operations && (r.operations.map(op => session.me.config.source_operations[op]).join(", ") || "Отключены"),
                "Период обновления": r.interval_minutes ? r.interval_minutes + " мин" : "Вручную"
            })), r.adapter === "python" && (allowed("source.code") || allowed("source.activate")) && panel("Python-адаптер", h("div", {}, dl({
                "Активная версия": r.active_code || "Не выбрана",
                "Загруженная версия": r.pending_code || "Нет"
            }), h("div", {
                class: "sectiongap"
            }, actions(allowed("source.code") && uploadCode(r), r.pending_code && allowed("source.activate") && confirmAction("Активировать версию", "Следующее обновление выполнится с загруженным файлом.", "source.activate", {
                id: r.id
            }))))), panel("Доступные внешние записи", rv.length ? h("div", {
                class: "rows"
            }, rv.map((x)=>itemRow(x, "external", mapped(labels.entities, x.entity)))) : empty("Импортированных записей пока нет"))), h("div", {}, panel("Синхронизация", dl({
                "Последнее успешное обновление": r.last_success ? when(r.last_success) : "Ещё не выполнялось",
                "Последняя ошибка": r.last_error || "—",
                "Последний запуск": r.last_attempt ? when(typeof r.last_attempt === "number" ? r.last_attempt * 1000 : r.last_attempt) : null,
                "Результат": r.last_counts && Object.entries(r.last_counts).map(([k, v])=>mapped({
                        created: "Создано",
                        changed: "Обновлено",
                        deleted: "Удалено",
                        unchanged: "Без изменений"
                    }, k) + " " + v).join(", ")
            }))))
        ];
    }
    return [
        sectionHead("Источники данных", "Подписки календарей, Python-адаптеры и журнал синхронизации.", actions(link("Внешние записи", "external", "", "btn"), can("source.save") && asyncButton("Добавить источник", ()=>sourceEditor(), "primary", "plus"))),
        h("div", {
            class: "panel"
        }, table([
            "Источник",
            "Адаптер",
            "Видимость",
            "Обновление",
            "Последний успех"
        ], sources.map((s)=>[
                link(firstName(s), "sources", s.id),
                mapped(labels.origins, s.adapter),
                mapped(vis, s.visibility),
                s.interval_minutes ? s.interval_minutes + " мин" : "Вручную",
                s.last_success ? when(s.last_success) : "—"
            ]), "Источников пока нет"))
    ];
}
export async function externalPage(id) {
    const [ex, sources] = await Promise.all([
        records("external"),
        records("sources", true)
    ]);
    if (id) {
        const r = await record("external", id), note = ()=>{
            const n = field("Локальный комментарий", "textlong", r.local_note), links = field("ID связанных записей", "lines", r.local_links || [], {
                hint: "По одному идентификатору доступной записи на строку."
            });
            formDialog("Примечания к внешней записи", [
                n.el,
                links.el
            ], (key)=>command("external.note", {
                    id: r.id,
                    note: n.read(),
                    local_links: links.read()
                }, key));
        };
        const convert = async ()=>{
            const rooms = await records("rooms", true);
            const src = sources.find((x)=>x.id === r.source);
            const room = field("Помещение", "select", src?.room || "", {
                choices: {
                    "": "Выберите помещение",
                    ...opts(rooms)
                },
                required: true
            }), dirs = field("Направления", "many", r.directions || [], {
                choices: directions()
            });
            formDialog("Создать черновик заявки", [
                room.el,
                dirs.el
            ], (key)=>command("external.convert", {
                    id: r.id,
                    room: room.read(),
                    directions: dirs.read()
                }, key), "Создать черновик", {
                after: (result)=>{
                    if (result.id) nav("requests", result.id);
                    notice("Черновик создан");
                    refresh();
                }
            });
        };
        return [
            back("Внешние записи", "external"),
            sectionHead(firstName(r), mapped(labels.entities, r.entity), actions(can("external.note", r) && act("Примечание", note, "", "edit"), r.status === "active" && r.entity === "calendar" && can("external.convert", r) && asyncButton("Создать заявку", convert, "primary", "plus"))),
            panel("Данные источника", dl({
                "Происхождение": exBadge(),
                "Источник": link(getName(sources, r.source), "sources", r.source),
                "Внешний ID": r.external_id,
                "Версия источника": r.source_version,
                "Синхронизация": r.last_sync && when(r.last_sync),
                "Статус": status(r.status),
                "Направления": ds(r.directions),
                "Описание": r.description,
                "Текст": r.text,
                "Интервал": r.start && interval(r),
                "Место": r.location,
                "Оригинал": r.original_url && safeLink(r.original_url) && h("a", {
                    href: safeLink(r.original_url),
                    target: "_blank",
                    rel: "noopener noreferrer"
                }, "Открыть источник"),
                "Локальный комментарий": r.local_note,
                "Локальные связи": r.local_links?.length ? lineList(r.local_links) : null
            }))
        ];
    }
    const out = h("div", {});
    const draw = ({ q, entity, src })=>{
        const rows = ex.filter((r)=>(!src || r.source === src) && (!entity || r.entity === entity) && firstName(r).toLowerCase().includes(q.toLowerCase()));
        out.replaceChildren(table([
            "Запись",
            "Сущность",
            "Источник",
            "Версия",
            "Статус"
        ], rows.map((r)=>[
                link(firstName(r), "external", r.id),
                mapped(labels.entities, r.entity),
                getName(sources, r.source),
                r.source_version,
                status(r.status)
            ]), "Доступных внешних записей нет"));
    };
    const f = filters({
        q: {
            label: "Поиск внешних записей"
        },
        entity: {
            label: "Тип",
            options: {
                "": "Все сущности",
                ...labels.entities
            }
        },
        src: {
            label: "Источник",
            options: {
                "": "Все источники",
                ...opts(sources)
            }
        }
    }, draw);
    draw(f.values);
    return [
        sectionHead("Внешние записи", "Данные с меткой источника и локальные примечания."),
        f.el,
        h("div", {
            class: "panel"
        }, out)
    ];
}
function tokenDialog() {
    const available = (session.me.permissions || []).filter((p)=>![
            "telegram.link",
            "telegram.unlink",
            "token.create",
            "token.revoke",
            "source.code",
            "webhook.save",
            "job.resolve",
            "job.retry"
        ].includes(p));
    const f = {
        name: field("Имя ключа", "text", "", {
            required: true,
            wide: true
        }),
        operations: field("Разрешённые операции", "many", [], {
            descriptions:session.me.access_help?.keys,
            choices: Object.fromEntries(available.map((p)=>[
                    p,
                    mapped(actionNames, p)
                ])),
            wide: true
        }),
        entities: field("Доступные сущности", "many", [], {
            descriptions:session.me.access_help?.resources,
            choices: Object.fromEntries(Object.entries(localLabels).filter(([kind]) => session.me.resources.includes(kind))),
            wide: true
        }),
        directions: field("Ограничить направлениями", "many", [], {
            choices: {...Object.fromEntries((session.me.directions || []).map(v => [v, mapped(directions(), v)])),
                ...session.me.task_directions},
            wide: true,
            hint: "Пустое поле оставляет область направлений владельца ключа."
        })
    };
    formDialog("Выпустить API-ключ", grid(Object.values(f)), (key)=>{
        const data = readFields(f);
        if (!data.entities.length) throw Error("Выберите сущности");
        return command("token.create", data, key);
    }, "Выпустить", {
        wide: true,
        after: (result)=>{
            const token = result.token || result.key || result.secret;
            if (!token) {
                notice("Ключ создан");
                refresh();
                return;
            }
            const value = h("textarea", {
                class: "standalone",
                readonly: true,
                "aria-label": "Новый ключ"
            });
            value.value = token;
            modal("Новый API-ключ", h("div", {}, h("p", {}, "Сохраните значение сейчас. После закрытия оно скроется."), value, navigator.clipboard && window.isSecureContext && asyncButton("Скопировать", ()=>copyText(token), "primary", "key")), false, refresh);
        }
    });
}
function canConnectTelegram(me) {
    return me.telegram_enabled && (me.demo || !!session.public.bot_name?.trim()) && can("telegram.link");
}

async function connectTelegram(button) {
    const owner = session.me.id;
    const result = await command("telegram.link", {});
    if (!button.isConnected || session.me?.id !== owner) return;
    const target = safeLink(result.url);
    if (!target) throw Error("Проверьте настройки Telegram.");
    const status = h("p", {class:"sub", role:"status"});
    const open = h("a", {class:"btn primary", href:target, target:"_blank", rel:"noopener noreferrer"}, "Открыть бота");
    const check = act("Проверить привязку", verify);
    const content = h("div", {class:"wf-stack"},
        h("p", {}, "Нажмите «Запустить» в Telegram и подтвердите привязку в личном чате. Затем вернитесь в портал."),
        actions(open, check), status);
    const close = modal("Привязка Telegram", content, false, ()=>{
        window.removeEventListener("focus", verify);
        document.removeEventListener("visibilitychange", verify);
        clearTimeout(expiry);
    });
    const expiry = setTimeout(()=>{
        open.replaceWith(asyncButton("Получить новую ссылку", ()=>connectTelegram(button), "primary"));
        status.textContent = "Срок действия ссылки истёк.";
    }, result.expires_in * 1000);
    status.textContent = "Ссылка действует пять минут.";
    async function verify() {
        if (document.hidden || check.disabled || !content.isConnected) return;
        check.disabled = true;
        try {
            const me = await api("/api/v1/me");
            if (!content.isConnected || owner !== me.id) return;
            if (me.telegram_id) {
                close();
                notice("Telegram подключён");
                refresh();
            } else {
                status.textContent = "Ждём подтверждения в чате с ботом.";
            }
        } catch (error) {
            status.textContent = error.message;
        } finally {
            check.disabled = false;
        }
    }
    window.addEventListener("focus", verify);
    document.addEventListener("visibilitychange", verify);
}

function telegramChats(chats) {
    return actions(...chats.map(chat=>asyncButton("Вступить · " + chat.title, async ()=>{
        const invite = await api("/api/v1/telegram/chats/" + encodeURIComponent(chat.id) + "/invite", {method: "POST"});
        const url = safeLink(invite.url);
        if (!url) throw Error("Telegram вернул некорректную ссылку.");
        modal(chat.title, h("div", {},
            h("p", {}, "Откройте ссылку с привязанного аккаунта и отправьте запрос на вступление. Бот проверит права. Ссылка действует час."),
            actions(h("a", {class:"btn primary", href:url, target:"_blank", rel:"noopener noreferrer"}, "Открыть в Telegram"),
                navigator.clipboard && window.isSecureContext && asyncButton("Скопировать ссылку", ()=>copyText(url), "", "link"))));
    }, "", "link")));
}

function telegramPanel(me) {
    if (!me.telegram_enabled && !me.telegram_id) return null;
    if (me.telegram_id) {
        const chats = me.telegram_chats || [];
        return panel("Telegram", h("div", {},
            h("p", {}, "Привязан аккаунт " + me.telegram_id + "."),
            chats.length ? telegramChats(chats) : h("p", {}, "Уведомления и переписка приходят в личный чат с ботом."),
            h("div", {class:"sectiongap"},
                confirmAction("Отвязать Telegram", "Связанный аккаунт потеряет доступ к операциям портала.", "telegram.unlink", {}, "danger"))));
    }
    if (!canConnectTelegram(me)) return null;
    const connect = asyncButton("Привязать Telegram", ()=>connectTelegram(connect), "primary", "link");
    return panel("Telegram", h("div", {}, h("p", {}, "Получайте уведомления и отвечайте на сообщения в Telegram."), connect));
}

function firstSteps(me, onDesk) {
    const bio = me.onboarding.bio;
    const telegram = me.telegram_id ? me.telegram_enabled : canConnectTelegram(me);
    const chats = me.telegram_chats || [];
    const ready = bio && (!telegram || me.telegram_id);
    function step(symbol, title, description, action, done=false) {
        const content = [
            h("span", {class:"start-icon"}, icon(done ? "check" : symbol)),
            h("span", {}, h("strong", {}, title), h("small", {}, description)),
            action && icon("right")
        ];
        const cls = "start-step" + (done ? " complete" : "");
        if (!action) return h("div", {class:cls}, content);
        if (typeof action === "string") return h("a", {class:cls, href:action}, content);
        const button = asyncButton(content, ()=>action(button), cls);
        return button;
    }
    const finish = onDesk && asyncButton(ready ? "Готово" : "Пропустить", async ()=>{
        me.onboarding = await api("/api/v1/onboarding/dismiss", {method:"POST"});
        if (finish.isConnected) {
            welcome.remove();
            document.querySelector("#content")?.focus({preventScroll:true});
        }
    }, "subtle small");
    const welcome = h("section", {class:"first-steps", "aria-label":"Первые шаги"},
        onDesk && h("div", {class:"start-heading"},
            h("div", {}, h("h2", {}, "Добро пожаловать в TeXgroup"),
                h("p", {class:"sub"}, "К настройке можно вернуться в разделе «Профиль → Первые шаги».")), finish),
        h("div", {class:"start-options"},
            step("user", bio ? "Анкета сохранена" : "Заполнить Bio",
                bio ? "Посмотреть или изменить Bio" : "ФИО и контакты для документов", openBioEditor, bio),
            telegram && (me.telegram_id
                ? step("chat", "Telegram подключён", chats.length ? "Вступить в рабочие чаты" : "Уведомления в личном чате",
                    chats.length ? ()=>modal("Рабочие чаты", telegramChats(chats)) : null, true)
                : step("chat", "Подключить Telegram", "Уведомления и переписка", connectTelegram)),
            me.wiki?.guide && step("book", "Освоиться в портале", "Учебные примеры для вашей роли", url("tour"))));
    return welcome;
}

export async function dashboardWelcome() {
    const me = session.me;
    if (!me?.onboarding || me.onboarding.state === "closed") return null;
    if (me.onboarding.state === "new") {
        try {
            me.onboarding = await api("/api/v1/onboarding/start", {method:"POST"});
        } catch (error) {
            notice(error.message, "onboarding");
            return null;
        }
    }
    return me.onboarding.state === "open" ? firstSteps(me, true) : null;
}

export async function profilePage(id) {
    if (id === "start" && session.me.onboarding) {
        return [back("Профиль","profile"), sectionHead("Первые шаги"), firstSteps(session.me, false)];
    }
    if (id==="bio" || id==="team") {
        return [back("Профиль","profile"),id==="bio" && sectionHead("Мои данные"),
            h("div",{class:"wf-root"},await personalPanel(id))];
    }
    const tokens = await records("tokens", true), me = session.me;
    const logOut = asyncButton("Выйти", async ()=>{
        await api("/auth/logout", {
            method: "POST"
        });
        location.assign("/");
    });
    return [
        sectionHead("Профиль", "Личные привязки и доступ к API.", actions(
            me.registries?.bio && link("Мои данные","profile","bio","btn"),
            me.registries?.team_bios && link("Анкеты команды","profile","team","btn"),switchAccount(),logOut)),
        ...(session.me.iam_admin && !session.miniSession ? [await adminFields()] : []),
        h("div", {
            class: "detail-grid"
        }, panel("Учётная запись", h("div", {}, dl({
            "Имя": me.name,
            "ID": me.id,
            "Направления": ds(me.directions) || "—",
            [me.portal_roles ? "Роли портала" : "Группы Authentik"]: (me.portal_roles || me.groups || []).join(", ") || "—",
            "Часовой пояс": session.zone
        }), me.access_help?.roles?.length > 0 && h("details", {class:"iam-help"}, h("summary", {}, "Что дают мои роли"),
            h("dl", {}, me.access_help.roles.map(r => [h("dt", {}, r.name), h("dd", {}, r.help)])),
            h("a", {href:"#/guide/access"}, "Условия и сочетания ролей")),
            me.access_help?.actions?.length > 0 && h("details", {class:"iam-help"}, h("summary", {}, "Мои рабочие действия"),
                h("dl", {}, me.access_help.actions.map(a => [h("dt", {}, a.name), h("dd", {}, a.help)])))),
            me.onboarding && link("Первые шаги","profile","start","btn small")), telegramPanel(me)),
        h("div", {
            class: "sectiongap"
        }, panel("Именованные API-ключи", table([
            "Имя",
            "Операции",
            "Область",
            ""
        ], tokens.map((t)=>[
                t.name || t.title,
                (t.operations || t.scope?.operations || []).map((x)=>mapped(actionNames, x)).join(", ") || "Только чтение",
                (t.entities || t.scope?.entities || []).map((x)=>mapped(localLabels, x)).join(", "),
                t.revoked || t.status === "revoked" ? "Отозван" : confirmAction("Отозвать", "Запросы с этим ключом будут отклонены.", "token.revoke", {
                    id: t.id
                }, "danger")
            ]), "У вас нет API-ключей"), can("token.create") && act("Выпустить ключ", tokenDialog, "small", "plus")))
    ];
}
export async function jobsPage() {
    const jobs = await records("jobs");
    return [
        sectionHead("Очередь доставки", "Фоновые операции, отказы и повторная обработка.", act("Обновить", ()=>{
            invalidate();
            refresh();
        }, "", "refresh")),
        h("div", {
            class: "panel"
        }, table([
            "Действие",
            "Статус",
            "Попытки",
            "Последняя ошибка",
            "Повтор"
        ], jobs.map((j)=>{
            const allowed = j.kind !== "compensation" || can("compensation.send");
            const s = j.state || j.status, amb = [
                "uncertain",
                "ambiguous",
                "unknown"
            ].includes(s);
            return [
                j.kind || j.type || j.title,
                status(s),
                j.attempts ?? 0,
                j.error || j.last_error || "—",
                actions(allowed && amb && can("job.resolve") && act("Доставка подтверждена", ()=>{
                    const external = field("ID созданной темы или сообщения", "text", "", {
                        hint: "Укажите идентификатор, если операция создала удалённый объект."
                    });
                    formDialog("Зафиксировать доставку", [
                        h("p", {}, "Подтвердите, что результат уже виден в целевом сервисе."),
                        external.el
                    ], (key)=>command("job.resolve", {
                            id: j.id,
                            ...external.read() ? {
                                external_id: external.read()
                            } : {}
                        }, key), "Зафиксировать");
                }, "small"), allowed && can("job.retry") && (amb || [
                    "failed",
                    "error",
                    "dead",
                    "disabled"
                ].includes(s)) ? confirmAction("Повторить", amb ? "У поставщика исход операции неизвестен. Сверьте фактический результат в целевом чате или сервисе перед подтверждением повтора." : "Операция вернётся в очередь фонового исполнителя.", "job.retry", {
                    id: j.id,
                    confirm: amb
                }, amb ? "danger" : "primary") : null)
            ];
        }), "В очереди нет записей"))
    ];
}
