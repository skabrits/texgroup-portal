import {approvalChoice} from "./assistant-approval.js";
import {act, api, asyncButton, h, icon, invalidate, labels, link, nav, nonce, offerOrder, session} from "./ui.js";

const root = "/api/v1/agent/";
const row = (...items) => h("div", {class:"agent-row"}, ...items);
const hint = text => h("small", {class:"agent-note"}, text);
const warning = message => h("p", {class:"agent-warning", role:"alert"}, message);
const field = (title, control) => h("label", {class:"agent-field"}, title, control);
const narrow = () => matchMedia("(max-width: 760px)").matches;

export function recordLink(title, page, id, hide) {
    const a = link(title, page, id);
    a.addEventListener("click", () => { if (narrow()) hide(); });
    return a;
}

function resultCard(result, hide) {
    if (result.state === "rejected") return hint("Предложение отменено.");
    if (result.operation && !result.group_count) return h("div", {class:"agent-success"},
        row(icon("check"), result.state === "queued" ? "Принято в очередь" : "Выполнено"),
        hint(result.operation + (result.row_count ? " · строк " + result.row_count : "") + (result.revision != null ? " · ревизия " + result.revision : "")),
        result.results.map(r => recordLink(r.title, r.kind, r.id, hide)));
    if (result.state === "queued" && result.group_count) return h("div", {class:"agent-success"},
        row(icon("check"), "Передано в IAM · групп " + result.group_count + " · ревизия " + result.revision),
        recordLink("Проверить синхронизацию групп", "iam", "groups", hide));
    if (result.state === "queued") return h("div", {class:"agent-success"},
        icon("check"), recordLink("Приглашений передано в IAM · " + (result.invite_count ?? 1) +
            " · ревизия " + result.revision, "iam", "pending", hide));
    if (result.imported) return h("div", {class:"agent-success"},
        row(icon("check"), "В каталоге добавлено " + result.imported + " шт."),
        result.skipped > 0 && hint("Пропущено совпадений · " + result.skipped + " шт."),
        recordLink("Открыть оборудование", "equipment", "", hide),
        h("details", {}, h("summary", {}, "Новые карточки · " + result.results.length),
            h("div", {class:"agent-results"}, result.results.map(r => recordLink(r.title, r.kind, r.id, hide)))));
    return h("div", {class:"agent-success"}, row(icon("check"), "Готово"),
        result.results.map(r => recordLink(r.title, r.kind, r.id, hide)));
}

function decision(card, plan, hide, auto, permit, edit, verify, refine) {
    if (plan.units === 0) {
        card.replaceChildren(h("strong", {}, plan.label), ...plan.lines.map(hint));
        if (plan.tool !== "links") card.append(recordLink("Открыть группы", "iam", "groups", hide));
        if (refine) card.append(act("Уточнить", refine, "small"));
        return;
    }
    const scope = plan.auto_scope;
    const choice = approvalChoice(scope, scope ? session.me.agent : {});
    const footer = row();
    const approve = act("Подтвердить", () => submit("approve"), "small primary", "check");
    const reject = act("Отменить", () => submit("reject"), "small");
    const revise = plan.tool === "inventory" ? act("Изменить", async () => {
        if (approve.disabled) return;
        approve.disabled = reject.disabled = revise.disabled = true;
        try {
            await api(root + "decision", {method:"POST", body:{token:plan.token, decision:"reject"}});
        } catch (err) {
            if (err.status !== 403) {
                error.replaceChildren(warning(err.message));
                approve.disabled = reject.disabled = revise.disabled = false;
                return;
            }
        }
        edit();
    }, "small") : null;
    const error = h("div");
    const expire = new Date(Date.now() + plan.ttl * 1000);
    async function submit(decision, automatic = false) {
        const start = auto.version();
        const body = {token:plan.token, decision};
        if (auto.thread?.()) {
            body.dialog = auto.thread();
            body.dialog_revision = auto.revision?.();
        }
        if (automatic) body.permit = permit;
        else if (decision === "approve") {
            try { body.allow = choice.read(); }
            catch (err) { error.replaceChildren(warning(err.message)); return; }
        }
        approve.disabled = reject.disabled = true;
        if (revise) revise.disabled = true;
        error.replaceChildren();
        try {
            const result = await api(root + "decision", {method:"POST", body});
            if (body.dialog === auto.thread?.() && result.dialog_revision) auto.record?.(result.dialog_revision);
            auto.accepted(result, body.permit, start);
            card.replaceChildren(resultCard(result, hide));
            if (result.next_step) card.append(hint(result.next_step),
                act("Следующий этап", () => card.dispatchEvent(new Event("agent-next", {bubbles:true})), "small"));
            if (result.order_moves) offerOrder(result.order_moves);
            if (automatic) card.append(hint("Выполнено по вашему автоподтверждению."));
            if (result.state !== "rejected") {
                invalidate();
                window.dispatchEvent(new Event("portal:refresh"));
            }
        } catch (err) {
            if (automatic) {
                if (start === auto.version()) auto.clear();
                choice.el.hidden = footer.hidden = false;
            }
            error.append(warning(err.status ? err.message : "Связь прервалась. Сверьте состояние записи перед повтором."));
            if (automatic || !err.status || err.status >= 500) approve.disabled = reject.disabled = false;
            if (revise) revise.disabled = false;
        }
    }
    footer.append(approve);
    if (revise) footer.append(revise);
    if (refine) footer.append(act("Уточнить", () => { if (!approve.disabled) refine(); }, "small"));
    footer.append(reject);
    card.replaceChildren(row(icon("key"), h("strong", {}, "Подтверждение портала")),
        h("b", {}, plan.label), h("span", {}, "От имени · ", plan.actor),
        h("div", {class:"agent-values" + (["inventory","invite","links","batch"].includes(plan.tool) ? " stock-preview" : "")}, plan.lines.map(text => h("div", {dir:"auto"}, text))),
        hint("Действует до " + expire.toLocaleTimeString("ru-RU", {hour:"2-digit", minute:"2-digit"})));
    if (!scope) card.append(hint("Это действие требует личного подтверждения."));
    card.append(choice.el, footer);
    if (verify) card.append(act("Независимая проверка", verify, "small subtle", "log"));
    card.append(error);
    if (scope && permit && permit === auto.match(scope, plan.units)) {
        choice.el.hidden = footer.hidden = true;
        submit("approve", true);
    }
}

function editor(title, controls, read, hide, auto, direct = false, refine = null, verify = null) {
    const initial = read(true);
    const generation = auto.version();
    const thread = auto.thread?.();
    const units = initial.titles?.length ?? initial.emails?.length ?? 1;
    const permit = ["create","comment","status","invite"].includes(initial.tool)
        ? auto.match(initial.tool, units) : null;
    const card = h("section", {class:"agent-review"});
    const error = h("div");
    async function prepare() {
        preview.disabled = true;
        error.replaceChildren();
        try {
            const data = read();
            const plan = await api(root + "preview", {method:"POST", body:data});
            // Render a frozen server preview. Only the opaque ticket goes back with the decision.
            if (!card.isConnected) return;
            const original = [...card.childNodes];
            const reviseCommand = ["command","links","batch"].includes(data.tool) && refine
                ? () => refine(data.tool === "links" ? {tool:"links", relation:data.relation} :
                    {tool:data.tool, action:data.action, data:data.data}, card)
                : null;
            const unchanged = generation === auto.version() && thread === auto.thread?.();
            const approved = unchanged && plan.auto_scope && plan.units
                ? auto.match(plan.auto_scope, plan.units) : null;
            decision(card, plan, hide, auto, approved, () => {
                preview.disabled = false;
                card.replaceChildren(...original);
            }, JSON.stringify(data) === JSON.stringify(initial) ? verify : null, reviseCommand);
            card.scrollIntoView({block:"nearest"});
        } catch (err) {
            error.append(warning(err.message));
            preview.disabled = false;
        }
    }
    const preview = act(permit ? "Выполнить" : "Проверить", prepare, "small primary", "right");
    if (direct === "review") queueMicrotask(() => {
        if (card.isConnected) prepare();
    });
    // Invitation cards load IAM choices asynchronously, before the caller mounts the card.
    else if (direct && permit) setTimeout(() => {
        if (card.isConnected && !preview.disabled && permit === auto.match(initial.tool, units)) prepare();
    }, 0);
    card.append(h("strong", {}, title), ...controls,
        row(preview, refine && act("Уточнить",()=>refine(read(true),card),"small"),
            act("Закрыть", () => card.remove(), "subtle small")), error);
    return card;
}

export function inventoryDraft(data, hide, auto, refine=null, verify=null) {
    const {spec, rooms, manage_rooms:manage} = data;
    const total = spec.rows.reduce((sum, r) => sum + r.qty, 0);
    const category = h("select", {},
        h("option", {value:"dean"}, "ТГ · приказ между зданиями"),
        h("option", {value:"free"}, "ТГ · свободное использование"));
    category.value = spec.category;
    const list = h("datalist", {id:"buildings-" + nonce()},
        data.buildings.map(value => h("option", {value})));
    const places = spec.places.map((place, index) => {
        const qty = spec.rows.filter(r => r.place === index).reduce((sum, r) => sum + r.qty, 0);
        const room = h("select", {},
            data.ambiguous?.includes(index) && h("option", {value:"?", disabled:true}, "Есть несколько совпадений"),
            h("option", {value:""}, manage ? "Создать «" + place.title + "»" : "Выберите помещение"),
            rooms.map(r => h("option", {value:r.id}, [r.title, r.building].filter(Boolean).join(" · "))));
        room.value = place.room || (data.ambiguous?.includes(index) ? "?" : "");
        const building = h("input", {type:"text", list:list.id, maxlength:100, placeholder:"Выбрать или вписать"});
        const warehouse = h("input", {type:"checkbox"});
        const check = h("label", {class:"agent-check"}, warehouse, "Это склад");
        const label = field("Здание", building);
        function update() {
            const selected = rooms.find(r => r.id === room.value);
            building.value = selected?.building || place.building;
            building.disabled = !!selected?.building || !manage;
            label.hidden = !!selected?.building || (!manage && !building.value);
            check.hidden = !!selected || !manage;
        }
        update();
        room.addEventListener("change", update);
        const el = h("div", {class:"stock-place"},
            field("Помещение " + place.title + " · " + qty + " шт.", room), label, check);
        return {el, read:() => ({...place, room:room.value, building:building.value.trim(),
            warehouse:!check.hidden && warehouse.checked})};
    });
    const items = h("details",{class:"wf-help"},h("summary",{},"Названия и инвентарные номера · "+spec.rows.length));
    const texts=[];
    items.addEventListener("toggle",()=>{
        if (texts.length || !items.open) return;
        for (const [i,item] of spec.rows.entries()) {
            const box=h("input",{type:"text",maxlength:200,value:item.title});
            texts.push(box);
            items.append(field((i+1)+". "+(item.inventory||"Без номера")+" · "+item.qty+" шт.",box));
        }
    });
    function read(editing=false) {
        const mapped=places.map(p=>p.read());
        if (editing) for (const item of mapped) if (item.room==="?") item.room="";
        if (mapped.some(p=>p.room==="?")) throw Error("Выберите помещение из совпадений.");
        return {...spec, places:mapped, category:category.value,
            rows:spec.rows.map((r,i)=>({...r,title:texts[i]?.value.trim()??r.title}))};
    }
    const mapping = data.mapping?.length ? h("details", {class:"agent-usage"},
        h("summary", {}, "Как разобрана таблица"),
        data.mapping.map(label => h("div",{},label))) : null;
    const card = editor("Строк в таблице · " + data.count + "  /  " + total + " шт.", [
        field("Правила использования", category), list,
        ...places.map(p => p.el), items,
        hint("Без номера · "+spec.rows.filter(r=>!r.inventory).length+" поз. Перед добавлением вы увидите весь список.")
    ], read, hide, auto, data.ready ? "review" : false, refine, verify);
    return h("div", {}, mapping, card);
}

export function taskDraft(titles, hide, auto, direct, refine=null) {
    const box = h("textarea", {"aria-label":"Названия задач", rows:Math.min(9, titles.length + 1),
        maxlength:1700, value:titles.join("\n")});
    const controls = [hint("По одной задаче на строку, до восьми. Исполнитель — вы."), box];
    const project = location.hash.match(/^#\/requests\/([a-zA-Z0-9_-]+)$/)?.[1];
    const bind = h("input", {type:"checkbox"});
    let current;
    if (project && session.me.agent.lookup) {
        const info = h("span", {}, "Связать с заявкой");
        bind.disabled = true;
        api("/api/v1/requests/" + encodeURIComponent(project)).then(item => {
            if (item.id === item.project) {
                current = item;
                info.textContent += " «" + item.title + "»";
                bind.disabled = false;
            }
        }).catch(() => info.textContent = "Связь с заявкой недоступна");
        controls.push(h("label", {class:"agent-check"}, bind, info));
    }
    return editor("Черновик задач", controls, () => ({
        tool:"create", titles:box.value.split("\n").map(s => s.trim()).filter(Boolean),
        ...(bind.checked && current ? {project:current.id, project_version:current.version} : {})
    }), hide, auto, direct, refine);
}

function providerPicker() {
    return h("select", {}, h("option", {value:""}, "Выберите способ входа"),
        h("option", {value:"Google"}, "Google"), h("option", {value:"Mail.ru"}, "Mail.ru"));
}

function recipientList(draft, invite, groups, hide, auto) {
    const recipients = draft.emails.map(email => {
        const domain = email.split("@")[1];
        const known = Object.hasOwn(invite.domains, domain) ? invite.domains[domain] : "";
        const pick = h("input", {type:"checkbox", checked:true});
        const provider = known ? null : providerPicker();
        const row = h("div", {}, h("label", {class:"agent-check"}, pick, email, known && hint(known)), provider);
        if (provider) {
            provider.setAttribute("aria-label", "Вход для " + email);
            pick.addEventListener("change", () => { provider.disabled = !pick.checked; });
        }
        return {email, pick, provider, row};
    });
    const unknown = recipients.filter(r => r.provider);
    const summary = h("summary");
    function count() {
        summary.textContent = "Получатели · " + recipients.filter(r => r.pick.checked).length +
            " из " + recipients.length + " · столбец " + draft.column;
    }
    count();
    const list = h("details", {class:"agent-recipients", open:unknown.length > 0 || recipients.length <= 6},
        summary, unknown.length > 0 && hint("Выберите способ входа для адресов с собственным доменом."),
        h("div", {class:"agent-values stock-preview"}, recipients.map(r => r.row)));
    list.addEventListener("change", count);
    function read(initial) {
        const chosen = recipients.filter(r => r.pick.checked);
        const groupIds = [...groups.querySelectorAll("input:checked")].map(el => el.value);
        const custom = chosen.filter(r => r.provider);
        if (!initial) {
            if (!chosen.length) throw Error("Отметьте получателей.");
            const missing = custom.find(r => !r.provider.value);
            if (missing) {
                list.open = true;
                missing.provider.focus();
                throw Error("Выберите способ входа для " + missing.email);
            }
            if (!groupIds.length) throw Error("Выберите хотя бы одну группу.");
        }
        return {tool:"invite", emails:chosen.map(r => r.email), groups:groupIds, revision:draft.revision,
            providers:Object.fromEntries(custom.map(r => [r.email, r.provider.value]))};
    }
    return editor("Приглашения в портал", [list, groups], read, hide, auto, !unknown.length && !!draft.groups.length);
}

export async function inviteCard(draft, hide, auto) {
    const invite = await api(root + "invitation");
    if (draft.emails && invite.revision !== draft.revision) {
        return warning("Список IAM изменился. Повторите сверку с таблицей.");
    }
    const boxes = Object.entries(invite.groups).map(([id, name]) => {
        const checkbox = h("input", {type:"checkbox", value:id, checked:draft.groups?.includes(id)});
        const rights = h("div", {class:"agent-rights", hidden:!checkbox.checked},
            (invite.rights?.[id] || []).map(text => hint(text)));
        checkbox.addEventListener("change", () => { rights.hidden = !checkbox.checked; });
        return h("div", {}, h("label", {class:"agent-check"}, checkbox, name), rights);
    });
    const groups = h("fieldset", {}, h("legend", {}, "Группы и права"), boxes);
    if (draft.emails) return recipientList(draft, invite, groups, hide, auto);
    const email = h("input", {type:"email", placeholder:"name@example.org", maxlength:254, value:draft.email});
    const provider = providerPicker();
    function match() {
        const domain = email.value.trim().toLowerCase().split("@")[1];
        const known = Object.hasOwn(invite.domains, domain) ? invite.domains[domain] : "";
        provider.value = known;
        provider.disabled = !!known;
    }
    email.addEventListener("input", match);
    match();
    return editor("Бессрочное приглашение", [field("Адрес", email), field("Вход через", provider), groups],
        () => ({tool:"invite", email:email.value.trim(), source:provider.value, revision:invite.revision,
            groups:[...groups.querySelectorAll("input:checked")].map(el => el.value)}), hide, auto);
}

function actionEditor(tool, record, hide, suggestion, auto, direct) {
    const target = {tool, id:record.id, version:record.version};
    if (tool === "status") {
        const choices = ["todo", "doing", "blocked", "done"].filter(v => v !== record.status);
        const status = h("select", {"aria-label":"Статус задачи"},
            choices.map(v => h("option", {value:v}, labels.statuses[v])));
        if (choices.includes(suggestion)) status.value = suggestion;
        return editor("Изменить статус", [status], () => ({...target, status:status.value}), hide, auto, direct);
    }
    if (tool === "comment") {
        const text = h("textarea", {rows:3, maxlength:2000, "aria-label":"Текст комментария"});
        return editor("Комментарий к задаче", [text], () => ({...target, text:text.value}), hide, auto);
    }
    return editor(tool === "take" ? "Взять одну единицу" : "Вернуть всю выдачу", [], () => target, hide, auto);
}

export function results(data, hide, auto, direct) {
    const names = {status:"Сменить статус", comment:"Комментировать", take:"Взять на себя", return:"Вернуть"};
    const summary = data.count > data.rows.length ? "Показано " + data.rows.length + " из " + data.count :
        "Найдено " + data.count;
    return h("section", {class:"agent-results"},
        hint(labels.kinds[data.section] + " · " + summary),
        data.rows.map(item => {
            const slot = h("div");
            const tools = item.tools.map(tool => act(names[tool], () => {
                slot.replaceChildren(actionEditor(tool, item, hide, data.suggest, auto));
                slot.scrollIntoView({block:"nearest"});
            }, "small"));
            if (data.suggest && item.tools.includes("status") && item.status !== data.suggest && data.count === 1) {
                slot.append(actionEditor("status", item, hide, data.suggest, auto, direct));
            }
            const meta = [labels.statuses[item.status] || item.status,
                item.available != null && "доступно " + item.available + " " + item.unit,
                item.start && new Date(item.start).toLocaleString("ru-RU", {timeZone:session.zone})];
            return h("article", {}, recordLink(item.title, item.kind, item.id, hide),
                hint(meta.filter(Boolean).join(" · ")), tools.length ? row(...tools) : null, slot);
        }));
}

export function proposal(data, hide, auto, refine) {
    if (data.spec.tool === "create") return taskDraft(data.spec.titles, hide, auto, false, refine);
    const controls = [], inputs = [];
    for (const {key,label,kind} of data.controls) {
        const value=data.spec[key];
        let element;
        if (kind==="enum") {
            element=h("select",{},["todo","doing","blocked","done"].map(k=>h("option",{value:k},labels.statuses[k])));
            element.value=value;
        } else if (kind==="list" || kind==="multiline") {
            element=h("textarea",{rows:kind==="list"?Math.min(9,value.length+1):3,
                value:kind==="list"?value.join("\n"):value,maxLength:2000});
        } else if (kind==="boolean") element=h("input",{type:"checkbox",checked:value});
        else element=h("input",{type:"text",value,maxLength:200});
        controls.push(kind==="boolean"?h("label",{class:"agent-check"},element,label):field(label,element));
        inputs.push({element,key,kind});
    }
    function read() {
        const current={...data.spec};
        for (const {element,key,kind} of inputs) {
            current[key]=kind==="boolean"?element.checked:kind==="list"?
                element.value.split("\n").map(s=>s.trim()).filter(Boolean):element.value.trim();
        }
        return current;
    }
    return editor(data.title,controls,read,hide,auto,["command","links","batch"].includes(data.spec.tool) ? "review" : false,refine);
}

export function outline(proposed,hide,refine) {
    const title=h("input",{type:"text",value:proposed.title,maxLength:160});
    const body=h("textarea",{rows:10,value:proposed.body,maxLength:3000});
    const read=()=>({title:title.value,body:body.value});
    const card=h("section",{class:"agent-review"},field("Название шаблона",title),field("Текст и поля Word",body),
        hint("Разделитель ячеек — |. После сохранения шаблон увидят авторы документов. Уберите реальные личные данные."),
        row(asyncButton("Скачать образец",async()=>{
            const doc=await api("/api/v1/forms/outline?download=true",{method:"POST",body:read(),download:true});
            const href=URL.createObjectURL(doc);
            h("a",{href,download:"template.docx"}).click();
            setTimeout(()=>URL.revokeObjectURL(href),30000);
        },"small"),act("Уточнить",()=>refine({tool:"blueprint",...read()},card),"small")),
        asyncButton("Сохранить шаблон и заполнить",async()=>{
            const form=await api("/api/v1/forms/outline",{method:"POST",body:read()});
            card.replaceChildren(hint("Шаблон сохранён"));
            hide();
            nav("documents","wf-new-"+form.id);
        },"primary small"));
    return card;
}
