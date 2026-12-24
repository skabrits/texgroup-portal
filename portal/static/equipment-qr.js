import { session, h, act, actions, api, modal, asyncButton, firstName, refresh, url, can } from "./ui.js";

export const tagNumber = id => id.slice(-6).toUpperCase();

export function equipmentRoute(hash) {
    const match = /^#\/equipment\/([0-9a-f]{20})(?:\/([0-9a-f]{20}))?$/.exec(hash);
    return match && {item: match[1], instance: match[2] || ""};
}

export function roomRoute(hash) {
    const match = /^#\/rooms\/([^/?#]+)$/.exec(hash);
    if (!match) return "";
    try {
        const id = decodeURIComponent(match[1]);
        return /^[\p{L}\p{N}_ .-]+$/u.test(id) && ![".", ".."].includes(id) ? id : "";
    } catch {
        return "";
    }
}

function tagPath(item, instance) {
    return url("equipment", item) + (instance ? "/" + instance : "");
}

export function labelButton(getItems, rooms = false, current = "") {
    const only3D = !rooms && !can("equipment.save");
    return asyncButton(only3D ? "3D-бирки" : "QR-этикетки", async () => {
        const items = getItems().filter(item => !item.source && item.kind === (rooms ? "rooms" : "equipment"));
        const labels = items.flatMap(item => (item.tracking === "serial" ? item.instances || [] : [""])
            .map(instance => ({item, instance})));
        if (!labels.length) throw Error("Нет этикеток для печати.");
        async function openPlate() {
            const {printPlate} = await import("./qr-print.js");
            printPlate(labels, current);
        }
        if (only3D) return openPlate();
        const {default: qrcode} = await import("./vendor/qrcode.mjs");
        const grid = h("div", {class:"qr-sheet"});
        const bar = h("div", {class:"qr-print-bar"});
        const perSheet = 24;
        function draw(start) {
            const page = labels.slice(start, start + perSheet);
            const tags = page.map(({item, instance}) => {
                const path = rooms ? url("rooms", item.id) : tagPath(item.id, instance);
                const value = session.me.public_url + "/" + path;
                const code = qrcode(0, "M");
                code.addData(value);
                code.make();
                const number = tagNumber(instance || item.id);
                return h("article", {class:"qr-label"},
                    h("img", {src:code.createDataURL(6, 24), alt:"QR " + number}),
                    h("div", {}, h("strong", {}, firstName(item)),
                        item.inventory && h("span", {}, item.inventory),
                        h("b", {}, rooms ? (item.warehouse ? "Склад · возврат" : "Помещение") : number)));
            });
            grid.replaceChildren(...tags);
            bar.replaceChildren(actions(
                start > 0 && act("Назад", () => draw(start - perSheet), "", "left"),
                h("span", {}, (start + 1) + "–" + (start + page.length) + " из " + labels.length),
                start + page.length < labels.length && act("Далее", () => draw(start + perSheet), "", "right")
            ), actions(!rooms && asyncButton("3D-бирки", openPlate, "", "box"), asyncButton("Печатать", async () => {
                await Promise.all([...grid.querySelectorAll("img")].map(el => el.decode()));
                window.print();
            }, "primary", "print")));
        }
        draw(0);
        modal("QR-этикетки", [bar, grid], true, () => document.body.classList.remove("print-labels"));
        document.body.classList.add("print-labels");
    }, "", "qr");
}

async function resolveCode(raw) {
    const value = raw.trim();
    if (!value || value.length > 500) throw Error("Неизвестный код.");
    async function shortTag(code) {
        const tag = await api("/api/v1/qr-print/resolve/" + code);
        return tagPath(tag.item, tag.instance);
    }
    if (/^TG-[A-Z2-7]{16}$/.test(value)) return shortTag(value);
    if (/^[a-z][\w+.-]*:|^\/\//i.test(value)) {
        let target;
        try { target = new URL(value); } catch { throw Error("Неверный адрес в QR-коде."); }
        const short = /^\/Q\/(TG-[A-Z2-7]{16})$/.exec(target.pathname);
        if (short && !target.hash && !target.search && !target.username && !target.password &&
            [location.origin, new URL(session.me.public_url).origin].includes(target.origin)) return shortTag(short[1]);
        const route = equipmentRoute(target.hash);
        const room = roomRoute(target.hash);
        if ((!route && !room) || target.username || target.password || target.pathname !== "/" || target.search ||
            ![location.origin, new URL(session.me.public_url).origin].includes(target.origin)) {
            throw Error("Нужна этикетка оборудования или помещения этого портала.");
        }
        return room ? url("rooms", room) : tagPath(route.item, route.instance);
    }
    // Existing stickers can contain an inventory number. Never follow a scanned URL.
    if (value.length > 100 || /[\r\n\0]/.test(value)) throw Error("Ожидается инвентарный номер.");
    const items = await api("/api/v1/equipment?q=" + encodeURIComponent(value));
    const matches = items.filter(item => (item.inventory || "").toLowerCase() === value.toLowerCase());
    if (matches.length !== 1) throw Error(matches.length ? "Номер повторяется. Выберите вещь в каталоге." : "Номер отсутствует в каталоге.");
    return tagPath(matches[0].id);
}

export function scannerButton() {
    return act("Поиск по QR", () => openScanner(), "", "qr");
}

export function openScanner(batch = null) {
    const video = h("video", {playsinline:true, muted:true, "aria-label":"Камера"});
    video.muted = true;
    const preview = h("div", {class:"qr-preview", hidden:true}, video);
    const status = h("p", {class:"qr-status", role:"status"}, "Разрешите доступ к камере или выберите снимок.");
    const file = h("input", {type:"file", accept:"image/*", hidden:true});
    const canvas = h("canvas");
    const context = canvas.getContext("2d", {willReadFrequently:true});
    const decoder = import("./vendor/jsQR.js").then(() => window.jsQR).catch(() => null);
    let stream, timer;
    let processing = false;
    let lastCode = "";
    let blankFrames = 0;
    let generation = 0;
    const retry = act("Включить камеру", start);
    const photo = act("Выбрать фото", () => file.click());
    const close = modal(batch ? "Взять оборудование" : "Поиск по QR", [
        batch?.hint, preview, status, batch?.list,
        actions(retry, photo, batch && act("Готово", () => close(), "primary")), file
    ], false, () => {
        stop();
        window.removeEventListener("pagehide", stop);
        document.removeEventListener("visibilitychange", pause);
        batch?.finish();
    });

    function stop() {
        generation++;
        clearTimeout(timer);
        stream?.getTracks().forEach(track => track.stop());
        stream = null;
        video.srcObject = null;
        preview.hidden = true;
        retry.hidden = false;
    }
    function pause() {
        if (document.hidden && retry.hidden) {
            stop();
            status.textContent = "Камера выключена.";
        }
    }
    async function scan(source, width, height, attempt) {
        const decode = await decoder;
        if (attempt !== generation) return false;
        if (!decode) throw Error("Не удалось загрузить сканер. Обновите страницу.");
        const scale = Math.min(1, (source === video ? 800 : 1800) / Math.max(width, height));
        canvas.width = Math.round(width * scale);
        canvas.height = Math.round(height * scale);
        context.drawImage(source, 0, 0, canvas.width, canvas.height);
        const pixels = context.getImageData(0, 0, canvas.width, canvas.height);
        const code = decode(pixels.data, pixels.width, pixels.height);
        if (processing) return false;
        if (!code) {
            if (source === video && ++blankFrames >= 4) lastCode = "";
            return false;
        }
        if (batch && source === video) {
            blankFrames = 0;
            if (code.data === lastCode) return false;
            lastCode = code.data;
        }
        processing = true;
        photo.disabled = retry.disabled = true;
        const active = () => attempt === generation;
        try {
            status.classList.remove("scan-error");
            status.textContent = "Проверяем этикетку…";
            const path = await resolveCode(code.data);
            if (!active()) return false;
            if (batch) {
                const message = await batch.process(path, active);
                if (active()) status.textContent = message;
                return true;
            }
            close();
            if (location.hash === path) refresh();
            else location.hash = path;
            return true;
        } catch (error) {
            if (!batch) throw error;
            if (active()) {
                status.classList.add("scan-error");
                status.textContent = error.message;
            }
            return true;
        } finally {
            processing = false;
            photo.disabled = retry.disabled = false;
        }
    }
    async function frame(attempt) {
        if (attempt !== generation) return;
        try {
            if (video.readyState >= 2 && video.videoWidth) {
                const found = await scan(video, video.videoWidth, video.videoHeight, attempt);
                if (found && !batch) return;
            }
            if (attempt === generation) timer = setTimeout(() => frame(attempt), 180);
        } catch (error) {
            if (attempt !== generation) return;
            stop();
            status.textContent = error.message;
        }
    }
    async function start() {
        stop();
        lastCode = "";
        if (!navigator.mediaDevices?.getUserMedia) {
            status.textContent = "Откройте портал по HTTPS в браузере или выберите фотографию QR-кода.";
            return;
        }
        const attempt = generation;
        retry.hidden = true;
        try {
            const camera = await navigator.mediaDevices.getUserMedia({
                audio:false, video:{facingMode:{ideal:"environment"}, width:{ideal:1280}}
            });
            if (attempt !== generation) {
                camera.getTracks().forEach(track => track.stop());
                return;
            }
            stream = camera;
            video.srcObject = stream;
            preview.hidden = false;
            await video.play();
            if (attempt !== generation) return;
            status.textContent = "Наведите камеру на одну этикетку.";
            frame(attempt);
        } catch {
            if (attempt !== generation) return;
            stop();
            status.textContent = "Камера недоступна. Разрешите доступ в браузере или выберите снимок.";
        }
    }
    file.addEventListener("change", async () => {
        const selected = file.files[0];
        if (!selected) return;
        stop();
        const attempt = generation;
        const image = new Image();
        image.src = URL.createObjectURL(selected);
        file.value = "";
        status.textContent = "Читаем снимок…";
        try {
            await image.decode();
            const found = await scan(image, image.naturalWidth, image.naturalHeight, attempt);
            if (!found && attempt === generation) status.textContent = "Код не найден. Снимите этикетку ближе.";
        } catch (error) {
            if (attempt === generation) status.textContent = error instanceof DOMException ? "Не удалось прочитать снимок." : error.message;
        } finally {
            URL.revokeObjectURL(image.src);
        }
    });
    window.addEventListener("pagehide", stop);
    document.addEventListener("visibilitychange", pause);
    start();
}
