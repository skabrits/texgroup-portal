import {
    session, h, act, actions, switchAccount, asyncButton, url, link, icon, firstName, getName, ds, can, status, sectionHead, panel,
    empty, itemRow, when, dayKey, interval, api, records, record, invalidate, safeLink, closeDialog, notice
} from "./ui.js";
import { requestEditor, requestsPage, eventsPage, messagesPage, calendarPage, tasksPage, timelinePage } from "./work.js";
import { roomsPage, equipmentPage, bookingsPage, movementsPage, purchasesPage, compensationsPage } from "./store.js";
import { roomKeysPage } from "./room-keys.js";
import { equipmentRoute, roomRoute, scannerButton } from "./equipment-qr.js";
import { myLoans, takeScanner } from "./checkout.js";
import { docsPage, sourcesPage, externalPage, profilePage, dashboardWelcome, jobsPage, formErrorView } from "./settings.js";
import {drivePage} from "./drive.js";
import {SUPPORT} from "./task-access.js";

function themeControl() {
    const theme = window.portalTheme;
    if (!theme) return null;
    const control = h("select", {class:"theme-select", title:"Тема оформления", "aria-label":"Тема оформления",
        onchange:event => theme.set(event.target.value)},
        h("option", {value:"auto"}, "Как в системе"),
        h("option", {value:"light"}, "Светлая"),
        h("option", {value:"dark"}, "Тёмная"));
    control.value = theme.mode;
    return h("label", {class:"theme-button btn icon"}, h("span", {"aria-hidden":"true"}, "◐"), control);
}
const portal = document.querySelector("#app");
const loginMessages = {
    denied: "У выбранного аккаунта нет доступа к порталу. Войдите под аккаунтом, приглашённым в TeXgroup.",
    cancelled: "Вход отменён. Можно войти снова или выбрать другой аккаунт.",
    verification: "Порталу не удалось проверить ответ Authentik. Начните вход заново.",
    stale: "Попытка входа устарела. Начните вход заново в этой вкладке.",
    unavailable: "Не удалось подтвердить доступ через Authentik. Повторите вход чуть позже."
};
const loginReason = new URLSearchParams(location.search).get("login");
const loginMessage = Object.hasOwn(loginMessages, loginReason) ? loginMessages[loginReason] : null;
if (loginMessage) history.replaceState(null, "", "/" + location.hash);
const accountTabs = typeof BroadcastChannel === "function" ? new BroadcastChannel("texgroup-portal") : null;
accountTabs?.addEventListener("message", ({data}) => {
    if (session.miniSession) return;
    if (session.me && data !== session.me.id) location.reload();
    else if (!session.me && data && document.querySelector(".login-shell")) location.reload();
});
window.addEventListener("pageshow", event => {
    if (event.persisted && !session.miniSession) location.reload();
});
const personas = {
    organizer: "Организатор",
    rookie: "Новый участник",
    sound: "Специалист звука",
    chief: "Глава техгруппы",
    store: "Склад",
    finance: "Закупки",
    integrator: "Интеграции"
};
import { seriesPage } from "./annual.js";
import { iamPage } from "./iam.js";
import { rosterPage } from "./roster.js";
import { wikiPage, helpLink } from "./wiki.js";
import { assistantButton, resetAssistant } from "./assistant.js";
import { tourPage } from "./tour.js";
const pages = {
    tour: ["С чего начать", "help", tourPage],
    guide: ["Инструкции", "book", id => wikiPage("guide", id)],
    dev: ["Разработчикам", "book", id => wikiPage("dev", id)],
    drive: ["Диск", "folder", drivePage],
    support: ["Задачи", "board", () => [empty("Нет доступа к техподдержке")]],
    board: ["Задачи", "board", () => tasksPage("", "board")],
    iam: ["Центр доступа", "key", iamPage],
    roster: ["Состав", "users", rosterPage],
    series: ["Ежегодные мероприятия","calendar",seriesPage],
    desk: [
        "Рабочий стол",
        "desk",
        dashboard
    ],
    requests: [
        "Заявки",
        "requests",
        requestsPage
    ],
    calendar: [
        "Календарь",
        "calendar",
        calendarPage
    ],
    events: [
        "Мероприятия",
        "event",
        eventsPage
    ],
    messages: [
        "Переписка",
        "chat",
        messagesPage
    ],
    tasks: [
        "Задачи",
        "tasks",
        tasksPage
    ],
    timeline: [
        "Таймлайн",
        "timeline",
        timelinePage
    ],
    equipment: [
        "Оборудование",
        "equipment",
        equipmentPage
    ],
    bookings: [
        "Брони и выдача",
        "bookings",
        bookingsPage
    ],
    rooms: [
        "Помещения",
        "rooms",
        roomsPage
    ],
    "room-keys": ["Ключи помещений", "key", roomKeysPage],
    movements: [
        "Складской журнал",
        "log",
        movementsPage
    ],
    purchases: [
        "Закупки",
        "purchases",
        purchasesPage
    ],
    compensations: [
        "Компенсации",
        "purchases",
        compensationsPage
    ],
    documents: [
        "Документы",
        "documents",
        docsPage
    ],
    sources: [
        "Источники данных",
        "sources",
        sourcesPage
    ],
    external: [
        "Внешние записи",
        "sync",
        externalPage
    ],
    archive: [
        "Архив",
        "archive",
        ()=>eventsPage(null, true)
    ],
    jobs: [
        "Очередь доставки",
        "sync",
        jobsPage
    ],
    profile: [
        "Профиль",
        "user",
        profilePage
    ]
};
const navGroups = [
    [
        "Рабочее пространство",
        [
            "desk",
            "requests",
            "calendar",
            "events",
            "series",
            "messages",
            "board",
            "timeline"
        ]
    ],
    [
        "Ресурсы",
        [
            "equipment",
            "bookings",
            "rooms",
            "movements",
            "purchases",
            "compensations",
            "drive",
            "documents"
        ]
    ],
    ["Помощь", ["tour", "guide", "dev"]],
    [
        "Управление",
        [
            "roster",
            "iam",
            "sources",
            "external",
            "archive",
            "jobs"
        ]
    ]
];
const accessible = page => {
    const resources = session.me.resources;
    if (page === "roster") return !!session.me.registries?.roster;
    if (page === "drive") return !!session.me.drive?.includes("drive.read");
    if (page === "support") return !!session.me.task_directions?.[SUPPORT];
    if (["tour", "guide", "dev"].includes(page)) return !!session.me.wiki?.[page === "dev" ? "dev" : "guide"];
    if (!resources || ["desk", "profile", "iam"].includes(page)) return true;
    if (page === "calendar") return resources.includes("events");
    return resources.includes(({timeline:"tasks", board:"tasks", archive:"events"})[page] || page);
};
const navAllowed = (id)=>accessible(id) && (({
        iam: !!session.me.iam_access,
        series: (session.me.permissions || []).some(op => op.startsWith("series.")),
        jobs: session.me.registries?.integrations || can("job.retry"),
        movements: session.me.registries?.warehouse || can("stock.issue"),
        purchases: session.me.registries?.finance || can("purchase.save"),
        compensations: session.me.registries?.finance || can("compensation.create"),
        documents: session.me.registries?.team || (session.me.directions || []).length > 0 || can("document.save"),
        tasks: session.me.registries?.team || can("task.save"),
        board: session.me.registries?.team || can("task.save"),
        timeline: session.me.registries?.team || can("task.save"),
        sources: session.me.registries?.integrations || can("source.save") || !!session.me.directions?.length,
        archive: !!session.me.directions?.length || can("request.create"),
        bookings: session.me.registries?.warehouse || can("stock.consent") || can("stock.reserve") || can("request.create") ||
            can("stock.take") || can("stock.ask") || can("stock.give_back") || can("stock.withdraw") ||
            can("stock.deliver") || can("stock.collect")
    })[id] ?? true);
function mark() {
    return h("span", {
        class: "mark",
        "aria-hidden": "true"
    }, h("i"), h("i"), h("i"), h("i"));
}
function brand() {
    return h("a", {
        class: "brand",
        href: url("desk")
    }, mark(), h("div", {}, h("strong", {}, "Техгруппа"), h("small", {}, "Физический факультет")));
}
function login(error = null) {
    portal.removeAttribute("aria-busy");
    const route = equipmentRoute(location.hash);
    const room = roomRoute(location.hash);
    const page = location.hash.slice(2);
    let destination = "";
    if (route) destination = "?equipment=" + [route.item, route.instance].filter(Boolean).join("/");
    else if (room) destination = "?room=" + encodeURIComponent(room);
    else if (/^(?:board|timeline|roster|profile\/start|(?:guide|dev|tour|tasks|drive|support|room-keys)(?:\/[a-z0-9-]{1,80})?)$/.test(page)) {
        destination = "?page=" + encodeURIComponent(page);
    }
    document.title = "Вход · Техгруппа";
    const demo = session.public.demo;
    const heights = [
        16,
        28,
        39,
        60,
        45,
        30,
        58,
        74,
        92,
        62,
        28,
        24,
        48,
        80,
        103,
        80,
        51,
        25,
        38,
        62,
        87,
        55,
        33,
        44,
        72,
        54,
        27,
        18
    ];
    portal.replaceChildren(h("div", {
        class: "login-shell"
    }, h("div", {
        class: "login-brand"
    }, brand(), h("div", {}, h("div", {
        class: "console",
        "aria-hidden": "true"
    }, heights.map((n)=>h("i", {
            style: {
                height: n + "px"
            }
        }))), h("h1", {}, "Рабочий портал"), h("p", {}, "Заявки на мероприятия, расписание и оборудование техгруппы физического факультета.")), h("div", {
        class: "login-footer"
    }, h("span", {
        class: "swatch"
    }), "Техгруппа физфака")), h("main", {
        class: "login-main",
        id: "content"
    }, h("div", {class:"login-heading"}, h("h2", {}, "Вход в портал"), themeControl()), h("p", {}, "Используйте свою учётную запись Authentik. Доступные разделы зависят от ваших групп."), error && h("p", {
        class: "alert"
    }, error), actions(h("a", {
        class: error ? "btn" : "btn primary",
        href: "/auth/login" + destination
    }, icon("key"), "Войти через Authentik"), switchAccount(destination, !!error)), demo && h("details", {
        open: true
    }, h("summary", {}, "Демонстрационный вход"), h("p", {}, "Выберите роль для проверки локального сценария."), h("div", {
        class: "demo-grid"
    }, Object.entries(personas).map(([key, name])=>h("a", {
            class: "btn",
            href: "/auth/demo/" + key + destination
        }, name)))))));
}
function parseRoute() {
    const raw = location.hash.replace(/^#\/?/, "");
    if (!raw || raw === "content") return {
        page: "desk",
        id: ""
    };
    const [p, id = ""] = raw.split("/");
    try {
        return {
            page: decodeURIComponent(p),
            id: decodeURIComponent(id)
        };
    } catch  {
        return {
            page: "",
            id: ""
        };
    }
}
function initials(name) {
    return String(name || "Участник").trim().split(/\s+/).slice(0, 2).map((s)=>s[0].toUpperCase()).join("");
}
function scaffold(page) {
    const me = session.me;
    const content = h("main", {
        class: "main",
        id: "content",
        tabindex: "-1",
        "aria-busy": "true"
    });
    const rail = h("aside", {
        class: "rail",
        id: "navigation"
    }), scrim = h("button", {
        type: "button",
        class: "scrim",
        "aria-label": "Закрыть меню"
    }), groups = h("nav", {
        class: "nav-scroller",
        "aria-label": "Разделы портала"
    });
    for (const [group, keys] of navGroups){
        const subset = keys.filter(navAllowed);
        if (!subset.length) continue;
        groups.append(h("div", {
            class: "nav-label"
        }, group));
        for (const k of subset){
            const [title, sym] = pages[k];
            const current = k === page || (page === "tasks" && k === "board") || (page === "room-keys" && k === "rooms");
            groups.append(h("a", {
                href: url(k),
                class: "nav-link" + (current ? " active" : ""),
                "aria-current": current ? "page" : null
            }, icon(sym), title));
        }
    }
    const roles = ds(me.directions) || (me.portal_roles || []).join(", ") || "Участник портала";
    rail.append(brand(), groups, h("div", {
        class: "rail-footer"
    }, h("a", {
        class: "rail-profile",
        href: url("profile")
    }, h("span", {
        class: "avatar"
    }, initials(me.name)), h("div", {}, h("strong", {}, me.name || "Профиль"), h("small", {}, roles)))));
    const menu = act("Меню", ()=>toggle(!rail.classList.contains("open")), "icon menu-toggle", "menu");
    menu.setAttribute("aria-controls", "navigation");
    menu.setAttribute("aria-expanded", "false");
    const toggle = (open)=>{
        rail.classList.toggle("open", open);
        scrim.classList.toggle("open", open);
        menu.setAttribute("aria-expanded", String(open));
    };
    scrim.addEventListener("click", ()=>toggle(false));
    const tzone = session.zone === "Europe/Moscow" ? "Москва" : session.zone;
    const bar = h("header", {
        class: "topbar"
    }, h("div", {
        class: "stack-inline"
    }, menu, h("div", {
        class: "crumb"
    }, h("span", {}, "Портал техгруппы"), h("span", {
        "aria-hidden": "true"
    }, "/"), h("b", {}, pages[page]?.[0] || "Страница"))), h("div", {
        class: "top-tools"
    }, h("span", {
        class: "clock"
    }, icon("clock"), tzone), assistantButton(page, navAllowed), themeControl(), helpLink(page), h("a", {
        class: "btn icon",
        href: url("profile"),
        title: "Профиль",
        "aria-label": "Профиль"
    }, icon("user"))));
    portal.replaceChildren(h("div", {
        class: "layout"
    }, rail, scrim, h("div", {
        class: "frame"
    }, bar, content)));
    portal.removeAttribute("aria-busy");
    return content;
}
async function dashboard() {
    const [reqs, events, items, tasks, rooms, bookings] = await Promise.all([
        "requests",
        "events",
        "equipment",
        "tasks",
        "rooms",
        "bookings"
    ].map((k)=>records(k, true)));
    const now = Date.now(), activeEvents = events.filter((e)=>![
            "archived",
            "deleted",
            "cancelled"
        ].includes(e.status)).sort((a, b)=>new Date(a.start) - new Date(b.start));
    const upcoming = activeEvents.filter((e)=>e.end && new Date(e.end) >= now);
    const pending = bookings.filter(b => b.my_equipment && b.status === "awaiting" && b.needs_consent);
    const next = upcoming[0];
    const focusDate = next ? new Date(next.start) : new Date();
    const weekday = new Intl.DateTimeFormat("ru-RU", {
        timeZone: session.zone,
        weekday: "short"
    }).format(focusDate);
    const top = sectionHead("Рабочий стол", when(new Date(), "long"), h("div", {class: "actions desk-actions"},
        accessible("equipment") && takeScanner(),
        accessible("equipment") && link("Найти оборудование", "equipment", "", "btn"),
        accessible("equipment") && scannerButton(),
        session.me.iam_access && link("Центр доступа", "iam", "", "btn"),
        can("request.create") && asyncButton("Новая заявка", ()=>requestEditor(), "primary", "plus")));
    const setup = session.me.iam_admin && !can("equipment.save") && !can("room.save") && !can("request.create");
    const banner = h("div", {
        class: "agenda-banner"
    }, h("div", {
        class: "day-tile"
    }, h("strong", {}, Number(dayKey(focusDate).slice(-2))), h("small", {}, weekday)), h("div", {}, h("div", {
        class: "overline"
    }, next ? "Ближайшее мероприятие" : "Расписание"), h("h2", {}, next ? firstName(next) : "Ближайших мероприятий пока нет"), h("p", {}, next ? [
        interval(next),
        next.room && getName(rooms, next.room)
    ].filter(Boolean).join(" · ") : "Утверждённые мероприятия и репетиции появятся в календаре.")), next ? link("Карточка", "events", next.id, "btn small") : link("Календарь", "calendar", "", "btn small"));
    const openRequests = reqs.filter((r)=>r.status === "submitted"), drafts = reqs.filter((r)=>r.status === "draft" && r.owner === session.me.id), pendingTasks = tasks.filter((t)=>![
            "done",
            "closed",
            "archived"
        ].includes(t.status));
    const m = (name, number, caption, page, sym)=>accessible(page) && h("a", {
            class: "metric",
            href: url(page)
        }, h("div", {
            class: "metric-head"
        }, icon(sym), name), h("div", {
            class: "metric-value numeric"
        }, number), h("div", {
            class: "metric-label"
        }, caption));
    const metrics = h("div", {
        class: "metrics"
    }, m("Заявки", openRequests.length, "на рассмотрении", "requests", "requests"), m("Мероприятия", upcoming.length, "в расписании", "events", "calendar"), m("Оборудование", items.length, "позиций в каталоге", "equipment", "equipment"), navAllowed("tasks") ? m("Задачи", pendingTasks.length, "в работе команды", "tasks", "tasks") : m("Черновики", drafts.length, "ваших заявок", "requests", "edit"));
    const sorted = [
        ...reqs
    ].sort((a, b)=>String(b.updated || b.start || "").localeCompare(String(a.updated || a.start || "")));
    const reqBlock = panel("Последние заявки", sorted.length ? h("div", {
        class: "rows"
    }, sorted.slice(0, 5).map((r)=>itemRow(r, "requests", ds(r.directions) || "Заявка организатора"))) : empty("Заявок пока нет",
        can("request.create") ? "Нажмите «Новая заявка», чтобы сохранить черновик." : "Здесь появятся доступные вам заявки.",
        "requests"), link("Все заявки", "requests", "", "btn small subtle"));
    const schedule = panel("Предстоящие события", upcoming.length ? h("div", {
        class: "rows"
    }, upcoming.slice(0, 4).map((e)=>itemRow(e, "events", interval(e)))) : empty("Расписание свободно", "", "calendar"), link("Календарь", "calendar", "", "btn small subtle"));
    const services = Array.isArray(session.me.services) ? session.me.services : Object.values(session.me.services || {});
    const serviceBlock = services.length && h("section", {}, h("h2", {
        class: "section-title"
    }, "Сервисы"), h("div", {
        class: "grid-cards"
    }, [
        ...services
    ].sort((a, b)=>(a.order || 0) - (b.order || 0)).filter((s)=>s.url && safeLink(s.url)).map((s)=>h("a", {
            class: "service",
            href: safeLink(s.url),
            target: "_blank",
            rel: "noopener noreferrer"
        }, h("div", {
            class: "card-line"
        }, h("div", {}, icon(s.icon === "box" ? "equipment" : s.icon || "external"), h("strong", {}, s.name)), icon("external"))))));
    return [
        top,
        await dashboardWelcome(),
        navAllowed("tour") && h("div", {class: "desk-help"},
            link("С чего начать", "tour", "", "desk-tour"), link("Инструкции", "guide"),
            navAllowed("board") && link("Открыть канбан", "board")),
        setup && h("section", {class: "role-setup"},
            h("div", {}, h("h2", {}, "Настройте рабочие роли"),
                h("p", {}, "Вы управляете доступом. Добавьте себя в группу с ролью «Склад» для помещений и оборудования или «Организатор» для подачи заявок.")),
            link("Настроить группы", "iam", "groups", "btn primary")),
        myLoans(bookings, rooms),
        pending.length > 0 && panel("Нужно ваше согласие на выдачу",
            h("div", {class:"rows"}, pending.map(b => itemRow(b, "bookings", interval(b))))),
        accessible("events") && banner,
        metrics,
        h("div", {
            class: "overview-grid"
        }, accessible("requests") && reqBlock, accessible("events") && schedule),
        serviceBlock
    ];
}
let sequence = 0;
async function render() {
    const seq = ++sequence;
    closeDialog();
    let { page, id } = parseRoute();
    // Existing bookmarks and assistant links select a direction on the shared board.
    const supportLink = page === "support" && session.me.task_directions?.[SUPPORT];
    if (supportLink) {
        page = id === "list" ? "tasks" : "board";
        id = "";
        history.replaceState(null, "", url(page));
    }
    const content = scaffold(page);
    const route = pages[page];
    document.title = (route?.[0] || "Страница") + " · Техгруппа";
    try {
        if (!route) throw Error("Страница не найдена.");
        const extKinds = [
            "equipment",
            "rooms",
            "requests",
            "events",
            "tasks",
            "purchases",
            "documents",
            "movements"
        ];
        const item = page === "equipment" && id ? await api("/api/v1/equipment/" + encodeURIComponent(id)) : null;
        const formRoute = page === "documents" && id.startsWith("wf-");
        const imported = id && !formRoute && extKinds.includes(page) && (item || await record(page, id)).kind === "external";
        const parts = supportLink
            ? await tasksPage("", page === "tasks" ? "list" : "board", SUPPORT)
            : await (imported ? externalPage : route[2])(id, item || undefined);
        if (seq !== sequence) return;
        content.replaceChildren(...parts.flat(Infinity).filter((v)=>v instanceof Node));
    } catch (e) {
        if (seq !== sequence) return;
        if (e.status === 401) {
            resetAssistant();
            session.me = null;
            invalidate();
            login("Сессия завершена. Войдите снова.");
            return;
        }
        content.replaceChildren(formErrorView(e));
    } finally{
        content.removeAttribute("aria-busy");
    }
}
async function renew() {
    try {
        const previous = session.me?.id;
        const previousAccess = JSON.stringify([session.me?.agent, session.me?.actions, session.me?.groups]);
        session.me = await api("/api/v1/me");
        const currentAccess = JSON.stringify([session.me.agent, session.me.actions, session.me.groups]);
        if (previous && (session.me.id !== previous || previousAccess !== currentAccess)) resetAssistant();
        if (!session.miniSession && session.me.id !== previous) accountTabs?.postMessage(session.me.id);
        session.zone = session.me.timezone || session.public.timezone || "Europe/Moscow";
        await render();
    } catch (e) {
        if (e.status === 401 || e.status === 403) {
            resetAssistant();
            session.me = null;
            invalidate();
            if (e.status === 403 && e.message === "Ожидается привязка учётной записи") {
                portal.replaceChildren(h("main", {class:"boot"}, h("div", {},
                    h("h2", {}, "Проверяем приглашение"),
                    h("p", {}, "Привязка через Authentik занимает до двух минут. Если страница не обновится, уточните адрес и способ входа у администратора."),
                    actions(act("Проверить", renew, "primary"), switchAccount()))));
                if (Date.now() - startedAt < 120000) setTimeout(renew, 10000);
            } else login(e.status === 403 ? e.message : loginMessage);
            if (!session.miniSession) accountTabs?.postMessage(null);
            return;
        }
        login(e.message);
    }
}
const startedAt = Date.now();
async function start() {
    try {
        session.public = await api("/api/v1/public");
        session.zone = session.public.timezone || "Europe/Moscow";
        const rawHash = location.hash.slice(1), split = rawHash.indexOf("?"), params = new URLSearchParams(split >= 0 ? rawHash.slice(split + 1) : rawHash), data = window.Telegram?.WebApp?.initData || params.get("tgWebAppData");
        if (data) {
            const authenticated = await api("/auth/telegram", {
                method: "POST",
                body: {
                    init_data: data
                }
            });
            session.miniSession = authenticated.mini_session;
            const start = params.get("tgWebAppStartParam") || new URLSearchParams(data).get("start_param") || new URLSearchParams(location.search).get("section") || (split >= 0 ? rawHash.slice(0, split) : rawHash.split("&")[0]);
            const candidate = String(start || "").replace(/^\//, "");
            history.replaceState(null, "", location.pathname + (candidate && pages[candidate.split("/")[0]] ? "#/" + candidate : url("desk")));
            window.Telegram?.WebApp?.ready?.();
        } else if (session.public.has_session_cookie === false) {
            login(loginMessage);
            accountTabs?.postMessage(null);
            return;
        }
        await renew();
    } catch (e) {
        login(e.message);
    }
}
window.addEventListener("hashchange", ()=>{
    if (session.me) {
        invalidate();
        render();
    }
});
document.addEventListener("click", async (event)=>{
    const a=event.target.closest?.("a[href]");
    if (!session.miniSession || !a) return;
    const path=new URL(a.href, location.href);
    if (path.origin!==location.origin || !/^\/api\/v1\/(files\/[^/]+\/download|documents\/[^/]+\/export|drive\/[a-z0-9]+\/download\/\d+)$/.test(path.pathname)) return;
    event.preventDefault();
    try {
        const res=await fetch(path.pathname,{headers:{"X-Mini-Session":session.miniSession},cache:"no-store"});
        if (!res.ok) throw Error("Файл недоступен");
        const tmp=URL.createObjectURL(await res.blob()), link=document.createElement("a");
        const name=/filename\*=UTF-8''(.+)/i.exec(res.headers.get("Content-Disposition")||"");
        link.href=tmp;
        link.download=name?decodeURIComponent(name[1]):"attachment";
        link.click();
        setTimeout(()=>URL.revokeObjectURL(tmp),30000);
    } catch (e) { notice(e.message); }
});
window.addEventListener("portal:refresh", ()=>{
    if (session.me) {
        invalidate();
        renew();
    }
});
document.addEventListener("visibilitychange", ()=>{
    if (document.visibilityState === "visible" && session.me && !document.querySelector(".overlay")) {
        invalidate();
        renew();
    }
});
document.querySelector(".skip")?.addEventListener("click", (e)=>{
    e.preventDefault();
    document.querySelector("#content")?.focus();
});
start();
