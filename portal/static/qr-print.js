import {session, h, act, actions, api, modal, firstName, when, icon} from "./ui.js";

const root = "/api/v1/qr-print";
const mounts = {tape:"Под скотч", eye:"Ушко", usb:"USB", xlr:"XLR", speakon:"speakON", clip:"Свой Ø"};
const diameters = {usb:3.5, xlr:6.5, speakon:9, clip:5};
const stages = {
    sending:"Передача STL", queued:"В очереди", pending:"Ожидает", slicing:"Слайсинг",
    dispatching:"Назначение принтера", in_progress:"В работе", running:"В работе", printing:"Печать",
    completed:"Завершено", failed:"Ошибка", partial_failure:"Частичная ошибка",
    cancelled:"Отменено", uncertain:"Проверьте очередь перед повтором"
};
const mm = value => value.toLocaleString("ru", {maximumFractionDigits:2});
const select = (title, choices, value) => h("select", {"aria-label":title},
    Object.entries(choices).map(([id,label]) => h("option", {value:id, selected:id === value}, label)));

function attachment(name, initial, change) {
    const mount = select("Крепление · " + name, mounts, initial);
    const diameter = h("input", {type:"number", min:2.5, max:12, step:0.1, required:true,
        "aria-label":"Диаметр кабеля в мм · " + name});
    const size = h("label", {class:"tag-diameter"}, "Ø", diameter, "мм");
    function update() {
        const d = diameters[mount.value];
        size.hidden = !d;
        diameter.disabled = !d;
        diameter.value = d || "";
    }
    update();
    mount.addEventListener("change", () => { update(); change(); });
    diameter.addEventListener("input", change);
    return {
        el:h("div", {class:"tag-mount"}, mount, size),
        read:() => ({mount:diameter.disabled ? mount.value : "clip",
            diameter:diameter.disabled ? null : diameter.valueAsNumber}),
        apply:other => {
            mount.value = other.value();
            update();
            diameter.value = other.diameter();
        },
        value:() => mount.value, diameter:() => diameter.value
    };
}

function suggest(title) {
    if (/speak[\s-]?on|спикон/i.test(title)) return "speakon";
    if (/xlr|каннон/i.test(title)) return "xlr";
    if (/usb|type[- ]?c/i.test(title)) return "usb";
    return "tape";
}

function drawing({models,bed}) {
    const scale = Math.min(22, 1440 / Math.max(bed.width,bed.height));
    const canvas = h("canvas", {width:Math.ceil(scale*bed.width), height:Math.ceil(scale*bed.height),
        role:"img", "aria-label":"Расположение бирок на столе, вид сверху"});
    const ctx = canvas.getContext("2d");
    ctx.scale(scale,scale);
    for (const [i,x,y] of bed.positions) {
        const {side,pitch,tab,rows} = models[i];
        ctx.save();
        ctx.translate(x,y);
        ctx.fillStyle = "#fff";
        ctx.beginPath();
        ctx.roundRect(0,0,side,side,1.4);
        ctx.fill();
        for (const sign of [-1,1]) {
            if (!tab.length) continue;
            ctx.beginPath();
            for (const [u,,v] of tab) ctx.lineTo(side+u,side/2+sign*v);
            for (const [u,v] of [...tab].reverse()) ctx.lineTo(side+u,side/2+sign*v);
            ctx.closePath();
            ctx.fill();
        }
        ctx.fillStyle = "#111";
        rows.forEach((row,j) => {
            for (let k=0; k<row.length; k++) if (row[k] === "1")
                ctx.fillRect((k+4)*pitch,(j+4)*pitch,pitch+.01,pitch+.01);
        });
        ctx.restore();
    }
    return canvas;
}

function jobRow(job) {
    const state = h("strong");
    const message = h("span");
    const extra = h("small", {class:"muted"});
    const reload = act("Обновить", async () => {
        reload.disabled = true;
        try {
            show(await api(root + "/jobs/" + job.id));
        } catch (e) {
            message.textContent = e.message;
        } finally {
            reload.disabled = false;
        }
    }, "small", "refresh");
    function show(row) {
        state.textContent = (stages[row.status] || row.status) + " · " + row.quantity + " шт.";
        extra.textContent = [when(row.created*1000), "tg-qr-" + row.id + ".stl",
            row.file_id && "Файл #" + row.file_id, row.run_id && "Запуск #" + row.run_id].filter(Boolean).join(" · ");
        message.textContent = row.detail;
        reload.hidden = !row.run_id || ["failed","completed","cancelled","partial_failure"].includes(row.status);
    }
    show(job);
    return h("div",{class:"tag-job"},h("div",{},state,extra,message),reload);
}

export function printPlate(labels, current) {
    const body = h("div", {class:"tag-work"});
    const note = h("div", {role:"alert", class:"alert", hidden:true});
    const table = h("div", {class:"tag-table"});
    const search = h("input", {type:"search", placeholder:"Название, номер или экземпляр", "aria-label":"Фильтр бирок"});
    const count = h("strong", {"aria-live":"polite"});
    const size = select("Размер модуля QR", {small:"Пробный · 0,8 мм",normal:"Обычный · 0,9 мм",large:"Крупный · 1,05 мм"}, "normal");
    const format = select("Как сканировать", {short:"Сканером портала",link:"Камерой телефона"}, "short");
    const setup = h("form", {class:"tag-edit"});
    const file = act("Скачать STL", async () => {
        file.disabled = true;
        try {
            const blob = await api(root + "/stl", {method:"POST", body:plate, download:true});
            const href = URL.createObjectURL(blob);
            h("a", {href, download:"texgroup-qr.stl"}).click();
            setTimeout(()=>URL.revokeObjectURL(href), 30000);
        } catch (e) { fail(e); } finally { file.disabled = false; }
    }, "", "download");
    const review = h("button", {type:"submit", class:"btn primary"}, "Проверить раскладку", icon("right"));
    let plate;
    function fail(error) {
        note.textContent = error.message;
        note.hidden = false;
    }
    function update() {
        const total = rows.reduce((n,row)=>n + (row.checked.checked ? Number(row.qty.value) : 0), 0);
        count.textContent = total + " шт. из 48";
        review.disabled = total < 1 || total > 48;
        note.hidden = true;
    }
    const rows = labels.map(({item,instance}) => {
        const number = (instance || item.id).slice(-6).toUpperCase();
        const title = firstName(item);
        const name = title + " · " + number;
        const checked = h("input", {type:"checkbox", checked:labels.length === 1 || !!current && current === instance});
        const mount = attachment(name, suggest(title), update);
        const qty = h("input", {type:"number", "aria-label":"Копии · " + name, min:1, max:48, required:true, value:1});
        const info = [item.inventory, number].filter(Boolean).join(" · ");
        const controls = h("fieldset", {}, mount.el, h("label", {class:"tag-qty"}, qty, "шт."));
        const el = h("div", {class:"tag-row"},
            h("label", {}, checked, h("span",{},h("b",{},title),h("small",{},info))), controls);
        function sync() {
            controls.disabled = !checked.checked;
            el.classList.toggle("picked",checked.checked);
        }
        sync();
        checked.onchange = ()=>{ sync(); update(); };
        qty.oninput = update;
        return {checked,el,mount,qty,sync, item:item.id, instance, text:(name + " " + info).toLocaleLowerCase()};
    });
    table.append(...rows.map(r=>r.el));
    function filter() {
        for (const row of rows) row.el.hidden = !row.text.includes(search.value.trim().toLocaleLowerCase());
    }
    search.oninput = filter;
    function choose(value) {
        let left = 48 - rows.reduce((n,r)=>n + (r.checked.checked ? Number(r.qty.value) : 0),0);
        for (const r of rows) {
            if (!value) r.checked.checked = false;
            else if (!r.el.hidden && !r.checked.checked && left >= Number(r.qty.value)) {
                r.checked.checked = true;
                left -= Number(r.qty.value);
            }
            r.sync();
        }
        update();
    }
    const bulk = attachment("Выбранные", "tape", ()=>{});
    const group = h("details",{},h("summary",{},"Одно крепление для выбранных"),
        actions(bulk.el,act("Применить",()=>{
            for (const r of rows) if (r.checked.checked) r.mount.apply(bulk);
            update();
        },"small")));
    const history = h("details", {}, h("summary",{}, "Мои отправки"));
    const previous = h("div");
    history.append(previous);
    history.ontoggle = async () => {
        if (!history.open) return;
        try {
            const list = await api(root + "/jobs");
            previous.replaceChildren(...(list.length ? list.map(jobRow) : ["Отправок пока нет."]));
        } catch (e) { previous.textContent = e.message; }
    };
    setup.append(h("div",{class:"tag-options"},h("label",{},"Считывание",format),h("label",{},"Модуль QR",size)),
        h("div",{class:"tag-toolbar"},search,act("Выбрать до 48",()=>choose(true),"small"),
            act("Снять все",()=>choose(false),"small subtle")),
        table, h("small",{class:"muted"},"Для защёлки измерьте диаметр оболочки. У USB, XLR и speakON указаны примерные размеры. ",
            h("a",{href:"#/guide/qr-print",target:"_blank",rel:"noopener"},"Как печатать и красить")),
        group, h("div",{class:"tag-foot"},count, review));
    function display(...nodes) {
        note.hidden = true;
        body.replaceChildren(...nodes, note);
        if (body.parentElement) body.parentElement.scrollTop = 0;
    }
    function edit() {
        history.open = false;
        display(setup, session.me.qr_print ? history : document.createTextNode(""));
        update();
    }
    setup.onsubmit = async e => {
        e.preventDefault();
        const tags = rows.filter(r=>r.checked.checked).map(r=>({item:r.item, instance:r.instance,
            ...r.mount.read(), copies:r.qty.valueAsNumber}));
        const spec = {tags, size:size.value, link:format.value==="link"};
        review.disabled = true;
        setup.inert = true;
        review.textContent = "Проверяем…";
        try {
            const result = await api(root + "/preview",{method:"POST",body:spec});
            if (!body.isConnected) return;
            plate = spec;
            preview(result);
        } catch (err) { fail(err); } finally {
            review.disabled = false;
            setup.inert = false;
            review.replaceChildren("Проверить раскладку",icon("right"));
        }
    };
    function preview(result) {
        const {models, bed, labels, profile, token} = result;
        const stats = h("div", {class:"tag-stats"},
            h("strong",{},bed.positions.length + " шт. · " + mm(bed.width) + " × " + mm(bed.height) + " мм"),
            h("span",{}, plate.link ? "Камера телефона и портал" : "Сканер портала"),
            h("span",{},"Белый PLA · слой 0,2 мм · без поддержек"));
        const legend = h("ol",{class:"tag-legend"},bed.positions.map(([index])=>{
            const model = models[index], tag = plate.tags[index], label = labels[index];
            const text = tag.diameter ? "Защёлка Ø " + mm(tag.diameter) : mounts[tag.mount];
            return h("li",{}, h("b",{},label.title + " · " + label.number),
                h("small",{},text + " · " + mm(model.width) + " × " + mm(model.side) + " × 1,4 мм"));
        }));
        const front = h("div", {class:"tag-front"},h("div",{class:"tag-bed"},drawing(result)),
            h("div",{},stats, legend));
        const back = act("Изменить",edit,"", "left");
        const footer = actions(back, file);
        if (!token) {
            display(front,h("div",{class:"alert info"},result.problem),footer);
            return;
        }
        const check = h("input",{type:"checkbox"});
        const submit = act("Отправить в Bambuddy", async () => {
            if (!check.checked || submit.disabled) return;
            for (const b of [check,submit,back,file]) b.disabled = true;
            submit.textContent = "Отправляем…";
            try {
                const job = await api(root + "/jobs",{method:"POST",body:{token,autostart:true}});
                const target = session.me.services.find(item=>item.name === "Bambuddy");
                const buttons = actions(act("К списку",edit,"","left"));
                if (target) buttons.append(h("a",{class:"btn primary", href:target.url,
                    target:"_blank",rel:"noopener"},"Открыть Bambuddy",icon("external")));
                display(jobRow(job),buttons);
            } catch (err) {
                display(act("К списку",edit));
                history.open = false;
                body.append(history);
                fail(Error(err.message + " Проверьте «Мои отправки» до повторной отправки."));
            } finally { file.disabled = false; }
        }, "primary", "print");
        submit.disabled = true;
        check.onchange = () => { submit.disabled = !check.checked; };
        const confirm = h("div", {class:"tag-approve"},
            h("strong",{},profile.printer + " · A1 · 0,4 мм"),
            h("small",{},profile.plate + " · " + profile.filament + " · профиль #" + profile.pipeline_id),
            h("label", {class:"check"},check,"Подтверждаю автозапуск этой партии, когда подойдёт её очередь."));
        footer.append(submit);
        display(front,confirm,footer);
    }
    modal("3D-бирки оборудования", body, true);
    edit();
}
