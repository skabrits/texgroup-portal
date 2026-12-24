import {
    session, act, actions, api, asyncButton, can, closeDialog, command, field, firstName, formDialog, getName,
    grid, h, isExternal, link, modal, nonce, notice, orderButton, panel, records, refresh, when
} from "./ui.js";
import { equipmentRoute, openScanner, roomRoute, tagNumber } from "./equipment-qr.js";

const amount = (n, unit) => Number(n).toLocaleString("ru-RU", {maximumFractionDigits:3}) + " " + unit;

function receipt(booking) {
    const text = {
        issued: "Теперь у вас",
        returned: "Возврат записан",
        cancelled: "Запрос отменён",
        awaiting: "Запрос отправлен владельцу",
        reserved: "Можно забрать"
    };
    notice(firstName(booking) + " · " + (text[booking.status] || "Сохранено"), "stock");
    refresh();
}

function oneTap(label, action, payload, variant = "primary", personal = false) {
    const key = nonce();
    return asyncButton(label, async () => {
        try {
            receipt(await command(action, payload, key));
        } catch (error) {
            if (error.status !== 409) throw error;
            modal("Выдача не завершена", [
                h("p", {}, error.message),
                actions(act("Обновить", refresh),
                    personal && can("stock.ask") && oneTap("Запросить у владельца", "stock.ask", payload))
            ]);
        }
    }, variant);
}

export function loanActions(booking) {
    if (!booking.self_service || booking.owner !== session.me.id) return null;
    const payload = {id:booking.id, version:booking.version};
    if (booking.status === "issued") {
        const inRoom = Number(booking.carried) < remaining(booking);
        return actions(
            inRoom && can("stock.collect") && oneTap("Забрать с собой", "stock.collect", payload),
            can("stock.give_back") && oneTap("Вернуть", "stock.give_back", payload, "")
        );
    }
    if (!["reserved","awaiting"].includes(booking.status) || booking.issued) return null;
    const ready = booking.status === "reserved" && (!booking.end || Date.parse(booking.end) > Date.now());
    return actions(ready && can("stock.take") && oneTap("Забрать", "stock.take", {booking:booking.id, version:booking.version}),
        can("stock.withdraw") && oneTap("Отменить запрос", "stock.withdraw", payload, "subtle"));
}

const remaining = b => Math.round((b.issued - b.consumed - b.returned) * 1000) / 1000;
const mine = b => b.self_service && b.owner === session.me.id;
const carried = rows => rows.filter(b => mine(b) && b.status === "issued" && b.carried > 0);
const snapshot = rows => rows.map(({id, version}) => ({id, version}));

function summary(rows) {
    return h("ul", {class:"carried-list"}, rows.map(b =>
        h("li", {}, h("span", {}, firstName(b), b.instances?.length === 1 && " · " + tagNumber(b.instances[0])),
            h("strong", {}, amount(b.carried,b.unit)))));
}

export function collectButton(item, position = item, instance = "") {
    if (!position.pickup || !can("stock.collect")) return null;
    if (position.instances) {
        const codes = instance ? [instance] : position.instances;
        return actions(...codes.map(code => oneTap("Забрать · " + tagNumber(code),
            "stock.collect", {...position.pickup, instance:code})));
    }
    const choose = () => {
        const qty = field("Количество · " + item.unit, "number", position.qty,
            {min:0.001, max:position.qty, step:0.001, required:true});
        formDialog(firstName(item), [qty.el], key => command("stock.collect",
            {...position.pickup, qty:qty.read()}, key), "Забрать", {after:receipt});
    };
    return actions(act(amount(position.qty, item.unit), choose, "loan-options", "edit"),
        oneTap("Забрать", "stock.collect", position.pickup));
}

function destinationAction(room) {
    return room.warehouse ? "stock.give_back" : "stock.deliver";
}

function delivered(room, result) {
    const action = room.warehouse ? "Возвращено на склад" : "Перенесено";
    notice(action + " · «" + firstName(room) + "» · позиций " + result.count, "stock");
}

export function deliverButton(bookings, rooms, destination = null) {
    const rows = carried(bookings);
    const targets = rooms.filter(r => !isExternal(r) && can(destinationAction(r)));
    if (!rows.length || !targets.length || (destination && !can(destinationAction(destination)))) return null;
    const label = destination?.warehouse ? "Вернуть всё на склад"
        : destination ? "Перенести всё сюда" : "Перенести всё в помещение";
    return asyncButton(label, async () => {
        const events = destination?.warehouse ? [] : (await records("events", true)).filter(e =>
            !isExternal(e) && e.status === "confirmed" && ["event","rehearsal"].includes(e.event_type));
        const room = field("Куда перенести", "select", destination?.id || "", {
            choices:{"":"Выберите помещение", ...Object.fromEntries(targets.map(r =>
                [r.id, firstName(r) + (r.warehouse ? " · возврат на склад" : "")]))}, required:true
        });
        const target = () => targets.find(r => r.id === room.read());
        const eventBox = h("div");
        const paperwork = h("div", {class:"transfer-draft"});
        const buildings = new Map(rooms.map(r => [r.id, r.building]));
        let event;
        function updateEvents() {
            const dest = target()?.building;
            const marked = rows.filter(b => dest && !b.order_returns?.includes(room.read()) &&
                b.order_origins?.some(id => buildings.get(id) && buildings.get(id) !== dest));
            paperwork.hidden = !marked.length;
            paperwork.replaceChildren();
            if (marked.length) {
                paperwork.append(h("span", {}, "Между зданиями · ",
                    marked.map(firstName).join(", ")), orderButton(marked.map(b => b.id), room.read()));
            }
            if (target()?.warehouse) {
                eventBox.replaceChildren(h("p", {class:"muted"}, "Все вещи из списка вернутся на хранение."));
                return;
            }
            const candidates = events.filter(e => e.room === room.read() && Date.parse(e.teardown_end) > Date.now())
                .sort((a,b) => a.start.localeCompare(b.start));
            const current = candidates.filter(e => Date.parse(e.setup_start) <= Date.now());
            const choices = Object.fromEntries(candidates.map(e => [e.id, firstName(e) + " · " + when(e.start)]));
            event = field("Мероприятие", "select", current.length === 1 ? current[0].id : "", {
                choices:{"":"Просто в помещение", ...choices}
            });
            eventBox.replaceChildren(...(candidates.length ? [event.el] : []));
        }
        room.control.addEventListener("change", updateEvents);
        updateEvents();
        if (destination) room.control.disabled = true;
        formDialog(destination?.warehouse ? "Возврат на склад" : "Перенести оборудование", [room.el, paperwork, eventBox, summary(rows)],
            key => command(destinationAction(target()), {room:room.read(), loans:snapshot(rows),
                event:target().warehouse ? undefined : event.read()}, key),
            destination?.warehouse ? "Вернуть всё" : "Перенести всё", {after: result => {
                delivered(target(), result);
                refresh();
            }});
    }, "primary");
}

export function myLoans(bookings, rooms, instance = "", complete = true) {
    const active = bookings.filter(b => mine(b) && ["issued", "reserved", "awaiting"].includes(b.status)
        && (!instance || (b.instances.length === 1 && b.instances[0] === instance)));
    if (!active.length) return null;
    function row(b) {
        const issued = b.status === "issued";
        const qty = issued ? remaining(b) : b.qty;
        let state = "";
        if (!issued) {
            state = b.status === "reserved" ? "Можно забрать" : "Ожидает решения владельца";
            if (b.end && Date.parse(b.end) <= Date.now()) state = "Прошлый запрос истёк";
        } else if (b.carried < qty) {
            state = [b.room && getName(rooms, b.room), b.carried && "С собой " + amount(b.carried,b.unit)]
                .filter(Boolean).join(" · ");
        }
        const numbers = (b.instances || []).map(tagNumber).join(", ");
        const [room, ...shelf] = (b.pickup_place || "").split("|");
        const place = room && [getName(rooms,room), shelf.join("|")].filter(Boolean).join(" · ");
        return h("div", {class:"loan-row"}, h("div", {},
            link(firstName(b), "bookings", b.id),
            h("div", {class:"muted"}, [amount(qty,b.unit), numbers, state].filter(Boolean).join(" · ")),
            place && h("div", {class:"gear-place"}, (issued ? "Куда вернуть · " : "Где забрать · ") + place)),
            loanActions(b));
    }
    const hands = carried(active);
    const placed = active.filter(b => b.status === "issued" && !b.carried);
    const waiting = active.filter(b => b.status !== "issued");
    return h("div", {class:"loan-panel"},
        hands.length > 0 && panel("У меня", [hands.map(row), complete && deliverButton(bookings, rooms)]),
        placed.length > 0 && panel("В помещениях", placed.map(row)),
        waiting.length > 0 && panel("Мои запросы", waiting.map(row)));
}

export function takeScanner() {
    if (!can("stock.take") && !can("stock.collect") && !can("stock.give_back") && !can("stock.deliver")) return null;
    return asyncButton("Взять по QR", async () => {
        const currentBookings = async () => (await api("/api/v1/bookings")).filter(b => mine(b) &&
            ["issued","reserved","awaiting"].includes(b.status) && (!b.end || Date.parse(b.end) > Date.now()));
        let bookings = await currentBookings();
        const list = h("div", {class:"scan-load"});
        const done = new Set();
        const pending = new Map();
        const transfers = new Map();
        const deliver = can("stock.deliver");
        const giveBack = can("stock.give_back");
        let changed = false;
        let cancelChoice;
        function draw() {
            const rows = carried(bookings);
            list.replaceChildren(h("strong", {}, "У меня · " + rows.length), summary(rows));
        }
        draw();
        async function selectBatch(gear, active) {
            const rooms = await records("rooms", true);
            if (!active()) return null;
            const options = gear.positions.filter(p => p.pickup ||
                (p.status === "stored" && gear.available && can("stock.take")));
            return new Promise(resolve => {
                const finish = position => {
                    cancelChoice = null;
                    draw();
                    resolve(position);
                };
                cancelChoice = () => finish(null);
                list.replaceChildren(h("strong", {}, firstName(gear) + " · откуда берёте?"),
                    actions(...options.map(p => act([getName(rooms,p.room), p.shelf,
                        p.pickup ? "в работе" : "на хранении", p.responsible, amount(p.qty,gear.unit)].filter(Boolean).join(" · "),
                        () => finish(p))), act("Отмена", cancelChoice)));
            });
        }
        async function process(path, active) {
            const room = roomRoute(path);
            if (room) {
                const rows = carried(bookings);
                if (!rows.length) throw Error("У вас пока ничего нет. Отсканируйте вещь.");
                const dest = await api("/api/v1/rooms/" + encodeURIComponent(room));
                if (!active()) return;
                const action = destinationAction(dest);
                if (!can(action)) throw Error(dest.warehouse ? "Нет права вернуть на склад." : "Нет права перенести в помещение.");
                const payload = {room, loans:snapshot(rows)};
                const request = JSON.stringify({action, payload});
                if (!transfers.has(request)) transfers.set(request, nonce());
                let result;
                try {
                    result = await command(action, payload, transfers.get(request));
                } catch (error) {
                    if (error.status !== 409) throw error;
                    bookings = await currentBookings();
                    draw();
                    throw Error("Список обновлён. Проверьте его и отсканируйте помещение снова.");
                }
                changed = true;
                delivered(dest, result);
                if (active()) closeDialog();
                else refresh();
                return;
            }
            const {item, instance:tag} = equipmentRoute(path);
            if (done.has(path)) return "Эта этикетка уже учтена. Сканируйте следующую.";
            const gear = await api("/api/v1/equipment/" + item);
            if (!active()) return;
            if (isExternal(gear) || !["none","owner"].includes(gear.issue_policy)) {
                throw Error(firstName(gear) + " · требуется внешнее согласование.");
            }
            const serial = gear.tracking === "serial";
            const instance = tag || (serial && gear.instances.length === 1 ? gear.instances[0] : "");
            if (serial && !instance) {
                throw Error("Отсканируйте этикетку конкретного экземпляра или выберите его в каталоге.");
            }
            if (tag && !gear.instances.includes(tag)) throw Error("Проверьте этикетку экземпляра.");
            const positions = gear.positions.filter(p => !instance || p.instances?.includes(instance));
            const placed = positions.filter(p => p.pickup);
            const same = bookings.find(b => b.item === item && ["issued","reserved","awaiting"].includes(b.status)
                && (instance ? b.instances.includes(instance) : b.status !== "issued"));
            if (!pending.has(path)) {
                let source = placed[0];
                if (!serial && (placed.length > 1 || (placed.length && gear.on_hand && gear.available && can("stock.take")))) {
                    source = await selectBatch(gear, active);
                    if (!active() || !source) return "Сканируйте следующую вещь.";
                }
                let action = "stock.take";
                const qty = Math.min(1, gear.available, source?.qty ?? gear.on_hand);
                const place = source?.status === "stored" ? source.room + "|" + source.shelf : undefined;
                let payload = {item, version:gear.version, qty, instance:instance || undefined, place};
                if (source?.pickup) {
                    action = "stock.collect";
                    payload = {...source.pickup, instance:instance || undefined};
                } else if (positions.some(p => instance && p.status === "carried")) {
                    const holder = positions.find(p => p.status === "carried");
                    return holder.holder === session.me.id ? firstName(gear) + " уже у вас."
                        : firstName(gear) + " на руках у " + holder.holder_name + ".";
                } else if (same?.status === "awaiting") {
                    return firstName(gear) + " · ждём ответа владельца.";
                } else if (same?.status === "reserved") {
                    payload = {booking:same.id, version:same.version};
                } else {
                    if (!qty) throw Error(firstName(gear) + " · сейчас нет свободного остатка.");
                    if (gear.issue_policy === "owner" && !gear.auto_approve) {
                        if (!can("stock.ask")) throw Error("Нужно согласие владельца.");
                        action = "stock.ask";
                    }
                }
                if (!can(action)) throw Error("Нет права на эту операцию с оборудованием.");
                pending.set(path, {action, payload, key:nonce()});
            }
            const request = pending.get(path);
            let loan;
            try {
                loan = await command(request.action, request.payload, request.key);
            } catch (error) {
                if (error.status >= 400 && error.status < 500) pending.delete(path);
                if (error.status === 409) {
                    bookings = await currentBookings();
                    draw();
                }
                throw error;
            }
            changed = true;
            pending.delete(path);
            done.add(path);
            bookings = request.action === "stock.collect" ? await currentBookings()
                : [loan, ...bookings.filter(b => b.id !== loan.id)];
            if (!active()) {
                refresh();
                return;
            }
            draw();
            if (loan.status === "awaiting") return firstName(gear) + " · запрос отправлен владельцу.";
            const next = gear.next_booking ? " · следующая бронь " + when(gear.next_booking) : "";
            return "Взято · " + firstName(gear) + " · " + amount(loan.carried,loan.unit) + next;
        }
        openScanner({list, process, finish: () => { cancelChoice?.(); if (changed) refresh(); },
            hint:h("p", {class:"scan-hint"}, "Сканируйте вещи по одной. ",
                deliver && "QR зала перенесёт туда всё, что у вас на руках. ",
                giveBack && "QR склада вернёт всё на хранение.")});
    }, "primary", "qr");
}

function options(item, rooms, instance, place, action, label) {
    const fields = {};
    const locations = Object.entries(item.locations).filter(([,qty]) => qty > 0);
    const available = Math.min(item.on_hand, item.available);
    const serial = item.tracking === "serial";
    if (!instance && (available > 1 || !serial)) {
        fields.qty = field("Количество · " + item.unit, "number", Math.min(1,available),
            {min:serial ? 1 : 0.001, max:available, step:serial ? 1 : 0.001, required:true});
    }
    if (!instance && serial && item.instances.length > 1) {
        const free = item.instances.filter(code => !item.busy_instances.includes(code));
        fields.instance = field("Экземпляр", "select", "", {
            choices:{"":"Любой свободный", ...Object.fromEntries(free.map(id => [id,tagNumber(id)]))}
        });
        fields.instance.control.addEventListener("change", () => {
            if (fields.qty) {
                fields.qty.control.disabled = !!fields.instance.read();
                if (fields.qty.control.disabled) fields.qty.control.value = 1;
            }
        });
    }
    if (locations.length > 1) {
        fields.place = field("Откуда берёте", "select", place, {
            choices:Object.fromEntries(locations.map(([key,qty]) => {
                const [room, ...shelf] = key.split("|");
                return [key,[getName(rooms,room),shelf.join("|"),amount(qty,item.unit)].filter(Boolean).join(" · ")];
            }))
        });
        fields.instance?.control.addEventListener("change", () => {
            const code = fields.instance.read();
            const match = item.positions.find(p => p.instances?.includes(code));
            fields.place.control.disabled = !!match;
            if (match) fields.place.control.value = match.room + "|" + match.shelf;
        });
    }
    formDialog(firstName(item), grid(Object.values(fields)), key => command(action, {
        item:item.id, version:item.version, instance:instance || fields.instance?.read() || undefined,
        qty:fields.qty?.read() ?? 1, place:fields.place?.read() || place
    }, key), label, {after:receipt});
}

export function checkout(item, rooms, instance = "") {
    if (isExternal(item) || !["none","owner"].includes(item.issue_policy)) return null;
    if (!item.locations) return null;
    const position = instance ? item.positions.find(p => p.instances?.includes(instance))
        : item.positions.length === 1 && item.positions[0];
    if (position?.pickup) return collectButton(item, position, instance);
    if (instance && item.busy_instances.includes(instance)) return h("span", {class:"muted"}, "Экземпляр занят");
    const manual = item.issue_policy === "owner" && !item.auto_approve;
    const action = manual ? "stock.ask" : "stock.take";
    if (!can(action)) return null;
    if (manual && !item.owner_id) return h("span", {class:"muted"}, "Нужна привязка владельца");
    const label = manual ? "Запросить" : "Взять";
    const places = Object.keys(item.locations).filter(key => item.locations[key] > 0);
    const home = item.room + "|" + item.shelf;
    const place = position?.status === "stored" ? position.room + "|" + position.shelf : places.includes(home) ? home : places[0];
    if (!place || !item.available) return null;
    const qty = Math.min(1, item.available, item.locations[place]);
    const caption = amount(qty, item.unit);
    const editable = !instance && (places.length > 1 || item.tracking !== "serial" || item.instances.length > 1);
    const change = editable ? act(caption, () => options(item, rooms, instance, place, action, label), "loan-options", "edit")
        : h("span", {class:"muted"}, caption);
    if (editable) change.setAttribute("aria-label", "Количество и место · " + caption);
    const payload = {item:item.id, version:item.version, qty, place, instance:instance || undefined};
    const take = oneTap(label, action, payload, "primary", item.issue_policy === "owner" && !manual);
    return h("div", {class:"quick-checkout"}, change, take);
}
