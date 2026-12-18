import {
    session, h, act, asyncButton, url, link, icon, firstName, getName, ds, can, status, sectionHead, panel,
    empty, itemRow, when, dayKey, interval, api, records, record, invalidate, safeLink, closeDialog
} from "./ui.js";
import { requestEditor, requestsPage, eventsPage, messagesPage, calendarPage, tasksPage, timelinePage } from "./work.js";
import { roomsPage, equipmentPage, bookingsPage, movementsPage, purchasesPage, compensationsPage } from "./store.js";
import { docsPage, sourcesPage, externalPage, profilePage, jobsPage, formErrorView } from "./settings.js";
const portal = document.querySelector("#app");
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
const pages = {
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
            "tasks",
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
            "documents"
        ]
    ],
    [
        "Управление",
        [
            "sources",
            "external",
            "archive",
            "jobs"
        ]
    ]
];
const navAllowed = (id)=>({
        series: can("series.create"),
        jobs: can("job.retry"),
        movements: can("stock.issue"),
        purchases: can("purchase.save"),
        compensations: can("compensation.create"),
        documents: (session.me.directions || []).length > 0 || can("document.save"),
        tasks: (session.me.directions || []).length > 0 || can("task.save"),
        timeline: (session.me.directions || []).length > 0 || can("task.save"),
        sources: can("source.save") || !!session.me.directions?.length,
        archive: !!session.me.directions?.length || can("request.create"),
        bookings: can("stock.reserve") || can("request.create")
    })[id] ?? true;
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
    }, h("h2", {}, "Вход в портал"), h("p", {}, "Используйте свою учётную запись Authentik. Доступные разделы зависят от ваших групп."), error && h("p", {
        class: "alert"
    }, error), h("a", {
        class: "btn primary",
        href: "/auth/login"
    }, icon("key"), "Войти через Authentik"), demo && h("details", {
        open: true
    }, h("summary", {}, "Демонстрационный вход"), h("p", {}, "Выберите роль для проверки локального сценария."), h("div", {
        class: "demo-grid"
    }, Object.entries(personas).map(([key, name])=>h("a", {
            class: "btn",
            href: "/auth/demo/" + key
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
            groups.append(h("a", {
                href: url(k),
                class: "nav-link" + (k === page ? " active" : ""),
                "aria-current": k === page ? "page" : null
            }, icon(sym), title));
        }
    }
    const roles = ds(me.directions) || ((me.groups || []).length ? "Участник портала" : "Пользователь");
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
    }, icon("clock"), tzone), h("a", {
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
    const [reqs, events, items, tasks, rooms] = await Promise.all([
        "requests",
        "events",
        "equipment",
        "tasks",
        "rooms"
    ].map((k)=>records(k, true)));
    const now = Date.now(), activeEvents = events.filter((e)=>![
            "archived",
            "deleted",
            "cancelled"
        ].includes(e.status)).sort((a, b)=>new Date(a.start) - new Date(b.start));
    const upcoming = activeEvents.filter((e)=>e.end && new Date(e.end) >= now);
    const next = upcoming[0];
    const focusDate = next ? new Date(next.start) : new Date();
    const weekday = new Intl.DateTimeFormat("ru-RU", {
        timeZone: session.zone,
        weekday: "short"
    }).format(focusDate);
    const top = sectionHead("Рабочий стол", when(new Date(), "long"), can("request.create") && asyncButton("Новая заявка", ()=>requestEditor(), "primary", "plus"));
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
    const m = (name, number, caption, page, sym)=>h("a", {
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
    }, sorted.slice(0, 5).map((r)=>itemRow(r, "requests", ds(r.directions) || "Заявка организатора"))) : empty("Заявок пока нет", "Черновик можно создать на рабочем столе.", "requests"), link("Все заявки", "requests", "", "btn small subtle"));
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
        banner,
        metrics,
        h("div", {
            class: "overview-grid"
        }, reqBlock, schedule),
        serviceBlock
    ];
}
let sequence = 0;
async function render() {
    const seq = ++sequence;
    closeDialog();
    const { page, id } = parseRoute();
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
        const imported = id && extKinds.includes(page) && (await record(page, id)).kind === "external";
        const parts = await (imported ? externalPage : route[2])(id);
        if (seq !== sequence) return;
        content.replaceChildren(...parts.flat(Infinity).filter((v)=>v instanceof Node));
    } catch (e) {
        if (seq !== sequence) return;
        if (e.status === 401) {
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
        session.me = await api("/api/v1/me");
        session.zone = session.me.timezone || session.public.timezone || "Europe/Moscow";
        await render();
    } catch (e) {
        if (e.status === 401 || e.status === 403) {
            session.me = null;
            invalidate();
            login();
            return;
        }
        login(e.message);
    }
}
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
    if (path.origin!==location.origin || !/^\/api\/v1\/(files\/[^/]+\/download|documents\/[^/]+\/export)$/.test(path.pathname)) return;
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
