import {h, act, api, modal} from "./ui.js";

const base = "/api/v1/agent/apps";

export function links(items) {
    return h("div", {class:"agent-choices"}, items.map(item => {
        const url = new URL(item.url);
        if (url.protocol !== "https:" || url.username || url.password) return null;
        return h("a", {class:"btn small",href:url.href,rel:"noopener noreferrer",target:"_blank"},item.name);
    }));
}

function vaultPicker(service, insert) {
    const options = h("div");
    const sensitive = /pass|token|ключ|секрет|парол|код|пин|токен|восстанов|pin|otp|key|secret|login|логин|auth|code|recovery|seed|credential|cookie|session|сесси|private|2fa|mfa|cvv|cvc/i;
    const choose = h("input", {type:"file",accept:".json","aria-label":"JSON одной записи Bitwarden"});
    choose.addEventListener("change", async () => {
        const file = choose.files[0];
        choose.value = "";
        options.replaceChildren();
        if (!file) return;
        try {
            if (file.size > 128 * 1024) throw Error();
            // Parse one locally unlocked item. Never serialize the item, login or field objects.
            const item = JSON.parse(await file.text());
            if (!item || Array.isArray(item) || item.items || typeof item.name !== "string" ||
                    !Number.isInteger(item.type) || item.encrypted) throw Error();
            const candidates = new Set(["Название · " + item.name.slice(0,200)]);
            for (const entry of item.login?.uris || []) {
                try {
                    const u = new URL(entry.uri);
                    if (["https:","http:"].includes(u.protocol)) candidates.add("Сайт · " + u.origin);
                } catch {}
            }
            for (const field of item.fields || []) {
                if (field.type !== 0 || typeof field.value !== "string" || !field.name ||
                        sensitive.test(String(field.name).normalize("NFKC").replace(/[\s_\-\u200b-\u200f]/g, ""))) continue;
                candidates.add(String(field.name).slice(0,80) + " · " + field.value.slice(0,300));
            }
            const selected = new Set();
            for (const text of Array.from(candidates).slice(0,24)) {
                const box = h("input",{type:"checkbox",onchange:()=>{
                    if (box.checked) selected.add(text);
                    else selected.delete(text);
                    use.disabled = !selected.size;
                }});
                options.append(h("label",{class:"agent-check"},box,text));
            }
            const use = act("Вставить отмеченное в сообщение",()=>insert([...selected].join("\n")),"primary");
            use.disabled = true;
            options.append(use);
        } catch {
            options.textContent = "Выберите JSON одной записи из bw get item.";
        }
    });
    return h("details",{},h("summary",{},"Vaultwarden · выбрать поля"),
        h("p",{},service.collections.length ? "Коллекции IAM · " + service.collections.join(", ") : "Нет назначенных коллекций IAM."),
        h("p",{},"Откройте JSON одной записи из bw get item. Браузер покажет доступные поля. Проверьте содержимое перед отправкой."),
        choose,options);
}

function personalKey(info) {
    const key = h("input",{type:"password",autocomplete:"off",placeholder:"Личный API-ключ","aria-label":"Личный API-ключ Bambuddy"});
    const message = h("p",{role:"status"});
    async function change(value) {
        key.value = "";
        submit.disabled = drop.disabled = true;
        try {
            const result = await api(base+"/key",{method:"POST",body:{key:value}});
            message.textContent = result.connected ? "Подключено на 15 минут · " + result.username : "Ключ удалён";
            drop.hidden = !result.connected;
        } catch (e) {
            message.textContent = e.message;
        } finally {
            submit.disabled = drop.disabled = false;
        }
    }
    const submit = act("Подключить",()=>{ if (key.value.trim()) change(key.value.trim()); },"small primary");
    const drop = act("Отключить",()=>change(""),"small");
    drop.hidden = !info.connected;
    return h("details",{open:true},h("summary",{},"Bambuddy"),
        h("p",{},"Личный ключ из Settings → API Keys хранится в памяти портала 15 минут. Для чтения достаточно Read Status."),
        key,h("div",{class:"agent-row"},submit,drop),message);
}

export async function connections(input) {
    const body = h("div",{class:"agent-manual"},"Проверяю права…");
    const close = modal("Приложения",body);
    try {
        const info = await api(base);
        const items = Object.values(info.services);
        body.replaceChildren(items.length ? links(items) : "Подключённых приложений нет.");
        if (info.personal) body.append(personalKey(info));
        if (info.services.vaultwarden) body.append(vaultPicker(info.services.vaultwarden,text=>{
            input.value = [input.value,text].filter(Boolean).join("\n");
            close();
            input.focus();
        }));
    } catch (e) { body.textContent = e.message; }
}

export function cancellation(job) {
    const row = job.row;
    const card = h("section",{class:"agent-review"});
    async function choose(confirm) {
        yes.disabled = no.disabled = true;
        try {
            await api(base+"/decision",{method:"POST",body:{token:job.token,confirm}});
            card.textContent = confirm ? "Bambuddy принял отмену задания №"+row.id : "Предложение отклонено";
        } catch (e) { card.textContent = e.message; }
    }
    const yes = act("Отменить задание",()=>choose(true),"small primary");
    const no = act("Оставить в очереди",()=>choose(false),"small");
    card.append(h("strong",{},"Bambuddy · отмена задания №"+row.id),
        h("div",{},[row.filename || row.name || row.title,row.printer_name,row.status].filter(Boolean).join(" · ")),
        h("div",{class:"agent-row"},yes,no));
    return card;
}
