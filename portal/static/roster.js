import {api, empty, h, link, sectionHead, session} from "./ui.js";
import {teamBioButton} from "./forms.js";

const headers = ["ФИО", "Телефон", "Место работы", "Компетенции", "Email", "Ключи", "Курс", "Направление"];
const access = {rooms:"Помещения", collections:"Коллекции", applications:"Приложения"};

function keys(person) {
    const entries = Object.entries(access).filter(([key]) => person[key].length);
    if (!entries.length) return null;
    return h("dl", {class: "roster-keys"}, entries.map(([key, label]) =>
        [h("dt", {}, label), h("dd", {}, person[key].join(", "))]));
}

function row(person, labels, reload) {
    const phone = person.phone.replace(/[^\d+]/g, "");
    const at = person.email.lastIndexOf("@");
    const email = person.email && h("a", {href: "mailto:" + encodeURIComponent(person.email).replace("%40", "@")},
        person.email.slice(0, at + 1), h("wbr"), person.email.slice(at + 1));
    const cells = [
        /^\+?\d+$/.test(phone) ? h("a", {href: "tel:" + phone}, person.phone) : person.phone,
        person.workplace,
        person.groups.join(", "),
        email,
        keys(person),
        person.course,
        person.direction
    ];
    return h("tr", {}, h("th", {scope: "row"}, h("div", {class:"roster-name"}, person.fio,
        person.invited && h("small", {class:"muted"}, "Приглашение"),
        labels && teamBioButton(person, labels, reload, {roster:true}))),
        cells.map((value, i) => h("td", {"data-label":headers[i+1]},
            h("div", {}, value || h("span", {class: "roster-blank"}, "—")))));
}

function picker(people, title, categories) {
    const select = h("select", {class:"standalone", "aria-label":title}, h("option", {value:""}, title));
    for (const [key, label] of Object.entries(categories)) {
        const values = [...new Set(people.flatMap(p => p[key]))];
        if (!values.length) continue;
        const items = values.sort((a,b) => a.localeCompare(b, "ru", {numeric:true}))
            .map(name => h("option", {value:name, "data-field":key}, name));
        if (label) select.append(h("optgroup", {label}, items));
        else select.append(...items);
    }
    select.hidden = select.options.length === 1;
    return select;
}

function normalized(value) {
    return value.toLowerCase().replaceAll("ё", "е").trim();
}

function index(people) {
    return people.map(person => ({
        person,
        text: normalized([person.fio, person.invited ? "приглашение" : "", person.phone, person.workplace, ...person.groups, person.email,
            ...person.rooms, ...person.collections, ...person.applications, person.course, person.direction].join(" ")),
        phone: person.phone.replace(/\D/g, "")
    }));
}

export async function rosterPage() {
    const path = "/api/v1/forms/roster" + (session.me.registries.team_bios ? "?edit=true" : "");
    let {people, labels} = await api(path);
    let records = index(people);
    const count = h("span", {"aria-live": "polite"});
    const search = h("input", {class: "standalone", type: "search", placeholder: "Поиск по всем столбцам",
        "aria-label": "Поиск по составу", autocomplete: "off"});
    const group = picker(people, "Все группы", {groups:""});
    const key = picker(people, "Все ключи", access);
    const tools = h("div", {class: "roster-tools"}, search, group, key,
        session.me.registries.team_bios && link("Анкеты команды", "profile", "team", "btn"));
    const body = h("tbody");
    const table = h("table", {"aria-label": "Состав техгруппы"},
        h("thead", {}, h("tr", {}, headers.map(label => h("th", {scope: "col"}, label)))), body);
    const list = h("div", {class: "roster-list", tabindex: 0, role: "region", "aria-label": "Состав техгруппы"});

    async function reload() {
        const fresh = await api(path);
        if (!list.isConnected) return;
        people = fresh.people;
        labels = fresh.labels;
        records = index(people);
        draw(true);
    }

    function draw(keepPosition = false) {
        const query = normalized(search.value);
        const digits = /^[+\d()\s-]+$/.test(query) ? query.replace(/\D/g, "") : "";
        const words = query.split(/\s+/);
        const field = key.selectedOptions[0].dataset.field;
        const found = records.filter(item =>
            (!group.value || item.person.groups.includes(group.value)) &&
            (!field || item.person[field].includes(key.value)) &&
            (words.every(word => item.text.includes(word)) || (digits && item.phone.includes(digits))));
        count.textContent = query || group.value || field ?
            "Найдено " + found.length + " из " + people.length : "Участников · " + people.length;
        body.replaceChildren(...found.map(item => row(item.person, labels, reload)));
        list.replaceChildren(found.length ? table : empty(people.length ? "По запросу никого не найдено" : "Нет участников и приглашений", "", "users"));
        if (!keepPosition) list.scrollTo(0, 0);
    }
    search.addEventListener("input", () => draw());
    group.addEventListener("change", () => draw());
    key.addEventListener("change", () => draw());
    draw();
    return [sectionHead("Состав", count, tools), list];
}
