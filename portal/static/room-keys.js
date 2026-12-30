import {
    act, actions, api, back, empty, field, firstName, formDialog, grid, h, isExternal, link,
    modal, nav, nonce, notice, opts, records, refresh, sectionHead, session
} from "./ui.js";
import {documentPreview, receivingKey} from "./forms.js";

const root = "/api/v1/room-keys";
const post = (path, body, download = false) => api(root + path, {method:"POST", body, download});
const states = {active:"Действует", upcoming:"Запланирован", expired:"Истёк", disabled:"Участник недоступен"};
const dateLabel = day => day.split("-").reverse().join(".");
const term = row => "С " + dateLabel(row.starts) + (row.ends ? " по " + dateLabel(row.ends) : " · бессрочно");
const fits = (row, day) => row.starts <= day && (!row.ends || row.ends >= day);

function terms(row) {
    const start = field("Действует с", "date", row.starts, {required:true});
    const end = field("Последний день", "date", row.ends, {min:row.starts, hint:"Оставьте пустым для бессрочного допуска"});
    start.control.addEventListener("change", () => end.control.min = start.read());
    const note = field("Условия выдачи", "text", row.note, {placeholder:"Например, только по будням", wide:true});
    note.control.maxLength = 240;
    return {
        el:grid(start, end, note),
        read:() => ({starts:start.read(), ends:end.read(), note:note.read()})
    };
}

function checklist(title, choices, initial) {
    const list = field(title, "many", initial, {choices});
    list.el.classList.add("key-checks");
    if (Object.keys(choices).length > 10) {
        const search = h("input", {type:"search", placeholder:"Найти в списке", "aria-label":"Найти · " + title});
        search.addEventListener("input", () => {
            const q = search.value.trim().toLowerCase();
            for (const item of list.control.children) item.hidden = !item.textContent.toLowerCase().includes(q);
        });
        list.el.insertBefore(search, list.control);
    }
    return list;
}

function grantDialog(data, rooms, room) {
    const names = Object.fromEntries(Object.entries(data.people).map(([id,p]) => [id,p.label || p.name]));
    const people = checklist("Участники · " + Object.keys(names).length, names, []);
    const places = checklist("Помещения", opts(rooms), room ? [room] : []);
    const validity = terms({starts:data.today});
    const passage = h("div", {class:"key-via"});
    function suggest() {
        const ids = new Set(places.read());
        const recipients = people.read();
        const dates = validity.read();
        const covered = id => recipients.length && recipients.every(person => data.grants.some(g =>
            g.room === id && g.person === person && g.starts <= dates.starts && (!g.ends || (dates.ends && g.ends >= dates.ends))));
        const needed = new Set(rooms.filter(r => ids.has(r.id) && r.via && !ids.has(r.via) && !covered(r.via)).map(r => r.via));
        passage.hidden = !needed.size;
        passage.replaceChildren("Для прохода может понадобиться ещё один ключ.", ...rooms.filter(r => needed.has(r.id)).map(r =>
            act("Добавить «" + firstName(r) + "»", () => {
                const input = [...places.control.querySelectorAll("input")].find(el => el.value === r.id);
                input.checked = true;
                suggest();
            }, "small", "plus")));
    }
    places.control.addEventListener("change", suggest);
    people.control.addEventListener("change", suggest);
    validity.el.addEventListener("change", suggest);
    suggest();
    formDialog("Выдать допуск", [grid(people, places), passage, validity.el], async () => {
        if (!people.read().length || !places.read().length) throw Error("Выберите участников и помещения.");
        return post("/grant", {...validity.read(), rooms:places.read(), people:people.read()});
    }, "Выдать допуск", {wide:true, after:({created}) => {
        notice(created.length ? "Добавлено допусков · " + created.length : "Такие допуски уже есть");
        refresh();
    }});
}

function editDialog(row) {
    const validity = terms(row);
    const version = {id:row.id, revision:row.revision};
    const heading = h("strong", {}, row.name + " · " + firstName(row.place));
    const revoke = act("Отозвать допуск", () => {
        formDialog("Отозвать допуск?", [heading, term(row)], () => post("/revoke", version), "Отозвать", {danger:true});
    }, "small danger");
    formDialog("Условия допуска", [heading, validity.el, actions(revoke)],
        () => post("/change", {...version, ...validity.read()}));
}

function documentDialog(data, rows, selected) {
    const first = selected.map(row => row.starts).sort()[0];
    const day = field("Список на дату", "date", first > data.today ? first : data.today, {required:true, min:data.today});
    const recipient = field("Адресат", "text", "На вахту физического факультета", {required:true});
    recipient.control.maxLength = 160;
    const signers = Object.fromEntries(Object.entries(data.people).filter(([,p]) => p.signer)
        .map(([id,p])=>[id,{name:p.label || p.name}]));
    const signing = field("Подпись ответственного", "select", "", {choices:{"":"На бумаге · скачать Word", ...signers}});
    const eligibility = data.can_send && Object.keys(signers).length;
    const list = h("div", {class:"key-pick"});
    const count = h("strong", {"aria-live":"polite"});
    const passage = h("div", {class:"key-via", hidden:true});
    const picked = new Set(selected.map(r => r.id));
    let boxes = new Map();
    const checkedIds = () => [...boxes.keys()].filter(id => picked.has(id));
    function total() {
        count.textContent = "В списке · " + checkedIds().length;
        const missing = new Set();
        let unavailable = false;
        for (const r of rows) {
            if (!r.place.via || !boxes.has(r.id) || !picked.has(r.id)) continue;
            const match = rows.find(g => g.room === r.place.via && g.person === r.person && boxes.has(g.id));
            if (!match) unavailable = true;
            else if (!picked.has(match.id)) missing.add(match.id);
        }
        passage.hidden = !missing.size && !unavailable;
        passage.replaceChildren();
        if (unavailable) passage.append("У части участников нет допуска на проход на выбранную дату.");
        if (missing.size) passage.append(act("Включить ключи для прохода · " + missing.size, () => {
            for (const id of missing) {
                picked.add(id);
                boxes.get(id).checked = true;
            }
            total();
        }, "small", "plus"));
    }
    function fill() {
        const good = rows.filter(r => r.status !== "disabled" && fits(r, day.read()));
        boxes = new Map();
        const options = good.map(r => {
            const box = h("input", {type:"checkbox", value:r.id, checked:picked.has(r.id), onchange:() => {
                if (box.checked) picked.add(r.id);
                else picked.delete(r.id);
                total();
            }});
            boxes.set(r.id, box);
            return h("label", {}, box, h("span", {}, r.name, h("small", {}, firstName(r.place))), h("small", {}, term(r)));
        });
        list.replaceChildren(...options);
        if (!good.length) list.append("На эту дату нет действующих допусков.");
        total();
    }
    fill();
    day.control.addEventListener("change", fill);
    function selectAll(checked) {
        for (const [id, box] of boxes) {
            box.checked = checked;
            if (checked) picked.add(id);
            else picked.delete(id);
        }
        total();
    }
    const fields = h("div", {class:"wf-stack"}, grid(recipient, day),
        actions(count, act("Выбрать все", () => selectAll(true), "small"), act("Снять все", () => selectAll(false), "small")),
        list, passage, eligibility ? signing.el : h("small", {class:"muted"}, "Бумажный список с местом для подписи. ",
            "Для подписи в портале нужны права на создание документов и ответственный с доступом к реестру ключей и документам."));
    const stage = h("div", {class:"wf-stack", hidden:true});
    const error = h("div", {class:"form-error", role:"alert"});
    const submit = h("button", {class:"btn primary", type:"submit"}, "Проверить список");
    const previous = act("Изменить", () => {
        request = null;
        setup = null;
        stage.replaceChildren();
        error.textContent = "";
        fields.hidden = false;
        stage.hidden = previous.hidden = true;
        submit.textContent = "Проверить список";
    });
    previous.hidden = true;
    const form = h("form", {class:"form key-document"}, fields, stage, error, h("div", {class:"form-foot"}, previous, submit));
    const close = modal("Список для вахты", form, true);
    let request, setup;
    form.addEventListener("submit", async event => {
        event.preventDefault();
        if (submit.disabled) return;
        error.textContent = "";
        submit.disabled = previous.disabled = true;
        try {
            if (!request) {
                const ids = checkedIds();
                if (!ids.length || ids.length > 200) throw Error("Отметьте от 1 до 200 допусков.");
                const body = {grants:ids, day:day.read(), recipient:recipient.read(), signer:eligibility ? signing.read() : ""};
                const result = await post("/preview", body);
                request = {...body, stamp:result.stamp, nonce:nonce()};
                setup = body.signer && !data.has_vault ? receivingKey(() => {data.has_vault = true;}) : null;
                stage.replaceChildren(h("strong", {}, body.signer ? "На подпись · " + signers[body.signer].name :
                    "Проверьте имена и условия выдачи перед печатью."),
                    documentPreview(() => post("/pages?stamp=" + encodeURIComponent(result.stamp), body),
                        result.preview, {fio:"ФИО"}));
                if (setup) stage.append(setup.el);
                fields.hidden = true;
                stage.hidden = previous.hidden = false;
                submit.textContent = body.signer ? "Отправить на подпись" : "Скачать DOCX";
                form.parentElement.scrollTop = 0;
            } else if (request.signer) {
                if (setup && !await setup.prepare()) return;
                const sent = await post("/document", request);
                close();
                nav("documents", (request.signer === session.me.id ? "wf-sign-" : "wf-view-") + sent.id);
            } else {
                const file = await post("/document", request, true);
                const href = URL.createObjectURL(file);
                h("a", {href, download:"Ключи — " + request.day + ".docx"}).click();
                setTimeout(() => URL.revokeObjectURL(href), 30000);
                close();
            }
        } catch (e) {
            error.textContent = e.message;
            error.scrollIntoView({block:"nearest"});
        } finally {
            submit.disabled = previous.disabled = false;
        }
    });
}

export async function roomKeysPage(id) {
    const [data, all] = await Promise.all([api(root), records("rooms")]);
    const rooms = all.filter(r => !isExternal(r) && !r.source).sort((a,b) => firstName(a).localeCompare(firstName(b), "ru"));
    const places = new Map(rooms.map(r => [r.id,r]));
    const rows = data.grants.filter(g => places.has(g.room)).map(g => {
        const name = data.manage ? data.people[g.person]?.label || data.people[g.person]?.name || g.former_name : session.me.name;
        const place = places.get(g.room);
        return {...g, place, name, search:(name + " " + firstName(place) + " " + g.note).toLowerCase()};
    }).sort((a,b) => a.name.localeCompare(b.name, "ru") || firstName(a.place).localeCompare(firstName(b.place), "ru"));
    const room = field("Помещение", "select", places.has(id) ? id : "", {choices:{"":"Все помещения", ...opts(rooms)}});
    const status = field("Статус", "select", "", {choices:{"":"Все статусы", ...states}});
    const search = h("input", {type:"search", placeholder:"Имя, помещение или условие", "aria-label":"Поиск допусков"});
    const query = () => search.value.trim().toLowerCase();
    const list = h("div", {class:"key-list"});
    let selected = [];
    const documentButton = act("Список для вахты", () => documentDialog(data, rows, selected), "", "file");
    const grantButton = act("Выдать допуск", () => grantDialog(data, rooms, room.read()), "primary", "plus");
    function entry(r) {
        const via = places.get(r.place.via);
        const covered = via && rows.some(g => g.room === via.id && g.person === r.person && g.status !== "disabled" &&
            g.starts <= (r.starts > data.today ? r.starts : data.today) && (!g.ends || (r.ends && g.ends >= r.ends)));
        const showPassage = via && ["active","upcoming"].includes(r.status);
        return h("article", {class:"key-entry"},
            data.manage && h("strong", {}, r.name),
            h("div", {}, link(firstName(r.place), "rooms", r.room),
                showPassage && h("small", {class:covered ? "" : "key-gap"},
                    (covered ? "Вход через · " : "Проверьте допуск на проход · ") +
                    (via.building === r.place.building ? via.title : firstName(via)))),
            h("div", {}, term(r), r.note && h("small", {}, r.note)),
            h("span", {class:"key-status " + r.status}, states[r.status]),
            data.manage && act("Изменить", () => editDialog(r), "small", "edit"));
    }
    function draw() {
        const shown = rows.filter(r => (!room.read() || r.room === room.read()) && r.search.includes(query()) &&
            (!status.read() || status.read() === r.status));
        list.replaceChildren(...shown.map(entry));
        if (!shown.length) list.append(empty(rows.length ? "По этим условиям допусков нет" :
            data.manage ? "Допусков пока нет" : "У вас пока нет допусков", "", "key"));
        selected = shown.filter(r => ["active","upcoming"].includes(r.status));
        documentButton.disabled = !selected.length;
        grantButton.disabled = !rooms.length;
    }
    search.addEventListener("input", draw);
    room.control.addEventListener("change", draw);
    status.control.addEventListener("change", draw);
    draw();
    return [back("Все помещения", "rooms"),
        sectionHead(data.manage ? "Ключи помещений" : "Мои ключи", null,
            data.manage && actions(documentButton, grantButton)),
        h("section", {class:"panel room-keys" + (data.manage ? "" : " key-personal")},
            h("div", {class:"filters key-filters"}, data.manage && search, room.control, data.manage && status.control), list)];
}
