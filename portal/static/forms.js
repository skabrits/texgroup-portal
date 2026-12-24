import {h, act, api, link, nav, panel, sectionHead, table, actions, session, asyncButton, notice, empty, when} from "./ui.js";
import {unlock, saveProfile, signatureImage, seal, contribution, completedFile} from "./private-doc.js";

let suggestion;
export function openSuggestion(result) {
    suggestion={account:session.me.id,form:result.template,
        values:Object.fromEntries(result.fields.map(x=>[x.key,x.value])),rows:result.rows};
    const path="wf-new-"+result.template;
    if (location.hash==="#/documents/"+path) window.dispatchEvent(new Event("hashchange"));
    else nav("documents",path);
}
const root="/api/v1/forms";
const labels={year:"Год",recipient:"Адресат",rooms:"Помещения",greeting:"Обращение",address:"Адрес",deputy:"Инициалы и фамилия",title:"Название",qty:"Количество",inventory:"Инвентарный номер",route:"Откуда и куда",date:"Дата"};
const phases={cancelled:"Запрос отозван",draft:"Черновик",waiting:"На согласовании",issued:"Выдан",pending:"Ожидает решения",approve:"Подтверждено",decline:"Отклонено",withdraw:"Отозвано"};
const input=(value="",attrs={})=>h("input",{type:"text",value,maxLength:500,...attrs});
const password=()=>input("",{type:"password",autocomplete:"off",maxLength:256});
const field=(text,control)=>h("label",{class:"wf-field"},text,control);
const stack=(...nodes)=>h("div",{class:"wf-stack"},...nodes);
const grid=(...nodes)=>h("div",{class:"wf-grid"},...nodes);
const hint=text=>h("small",{class:"wf-hint"},text);
const page=(name,dest,cls="")=>link(name,"documents","wf-"+dest,cls);
const post=(path,body)=>api(root+path,{method:"POST",body});
const keyLabel=k=>Object.hasOwn(labels,k)?labels[k]:k.replaceAll("_"," ");
const personal=k=>"{{ person."+k+" }}";
const picture=data=>h("img",{class:"wf-sign",src:"data:image/png;base64,"+data,alt:"Образец подписи"});
function preview(rows, values={}, names={}) {
    const output=h("div",{class:"wf-sheet"});
    function show(line) {
        return line.split(/(⟦[a-z][a-z0-9_]*⟧)/).map(part=>{
            if (!part.startsWith("⟦") || !part.endsWith("⟧")) return part;
            const key=part.slice(1,-1);
            if (!Object.hasOwn(values,key)) return h("strong",{},names[key]||key);
            if (key==="signature" && values[key]) return picture(values[key]);
            return values[key] || "—";
        });
    }
    let group,headers;
    for (const cells of rows) {
        if (cells.length===1) {
            group=null;
            if (cells[0].trim()) output.append(h("p",{},show(cells[0])));
        } else {
            if (!group) {
                group=h("tbody");
                headers=cells;
                output.append(h("div",{class:"table-scroll"},h("table",{class:cells.some(v=>v.includes("⟦"))?"":"wf-headed"},group)));
            }
            group.append(h("tr",{},cells.map((v,i)=>h("td",{"data-column":headers[i]||""},show(v)))));
        }
    }
    return output;
}

export function formTabs(active="registry",write=true,count=0) {
    const tabs=[["registry","Реестр"],...(write?[["mine","Черновики и выпуск"],["templates","Шаблоны"]]:[]),
        ["inbox","На подпись"+(count?" · "+count:"")],["profile","Мои данные"]];
    return h("nav",{class:"wf-tabs","aria-label":"Документы"},tabs.map(([id,label])=>
        link(label,"documents",id==="registry"?"":"wf-"+id,id===active?"current":"")));
}
function categoryEditor(names) {
    const label=input("",{placeholder:"Учебная группа",maxLength:160});
    const key=input("",{placeholder:"study_group",maxLength:40});
    return h("details",{class:"wf-help"},h("summary",{},"Категории личных данных"),
        stack(hint("Коды используются в шаблонах. После добавления код и назначение поля фиксируются."),
        h("div",{class:"wf-tags"},Object.entries(names).map(([k,v])=>h("code",{},v+" · "+k))),
        grid(field("Название категории",label),field("Код латиницей",key)),
        actions(asyncButton("Добавить категорию",async()=>{
            await post("/fields",{code:key.value,label:label.value});
            location.reload();
        }))));
}
export async function adminFields() {
    const data=await api(root+"/fields");
    return panel("Личные поля участников",categoryEditor(data.labels));
}
function profile(data) {
    const frame=stack();
    const pass=password();
    function edit(profile=null) {
        const fields=Object.fromEntries(Object.keys(data.labels).map(k=>[k,input(profile?.values[k])]));
        let image=profile?.signature||"";
        const view=h("div",{},image&&picture(image));
        const upload=input("",{type:"file",accept:"image/png,image/jpeg"});
        const remove=act("Убрать",()=>{
            upload.value="";
            image="";
            view.replaceChildren();
        },"small");
        const next=password(), repeat=password();
        upload.onchange=async()=>{
            if (!upload.files.length) return;
            save.disabled=true;
            try {
                image=await signatureImage(upload.files[0]);
                view.replaceChildren(picture(image));
            } catch(e) { notice(e.message,"error"); upload.value=""; }
            finally {save.disabled=false;}
        };
        const save=asyncButton("Зашифровать и сохранить",async()=>{
            if (next.value!==repeat.value) throw Error("Фразы различаются.");
            const values=Object.fromEntries(Object.entries(fields).map(([k,c])=>[k,c.value.trim()]));
            await saveProfile(profile,next.value || pass.value,values,image);
            pass.value="";
            data.hasVault=true;
            locked();
            notice("Личные данные зашифрованы");
        },"primary");
        frame.replaceChildren(grid(Object.entries(fields).map(([k,c])=>field(data.labels[k],c))),
            field("Образец подписи · PNG или JPEG",upload),actions(view,remove),
            hint("Фраза защищает личные поля, подпись и ключ получения ответов. При её потере восстановить их через Authentik невозможно."),
            grid(field(profile?"Новая фраза для смены":"Отдельная парольная фраза",next),field("Повторите фразу",repeat)),
            hint("Минимум 12 символов. "+(profile?"Для сохранения текущей фразы оставьте оба поля пустыми.":"")),
            actions(save,profile&&act("Закрыть без сохранения",locked)));
    }
    function locked() {
        pass.value="";
        frame.replaceChildren(field("Парольная фраза",pass),actions(asyncButton("Открыть мои данные",async()=>{
            edit(await unlock(pass.value));
        },"primary")));
    }
    if (data.hasVault) locked(); else edit();
    return panel("Мои данные",stack(hint("Заполните только нужные поля. Каждый запрос на подпись подтверждается отдельно."),frame,
        data.admin&&categoryEditor(data.labels)));
}
function templates(data) {
    const file=input("",{type:"file",accept:".docx"});
    const title=input("",{maxLength:160,placeholder:"Например, выдача ключей"});
    file.onchange=()=>{if (!title.value) title.value=file.files[0]?.name.replace(/\.docx$/i,"")||"";};
    return stack(panel("Шаблоны Word",stack(
        data.templates.map(t=>h("div",{class:"drive-row"},stack(h("strong",{},t.title),
            hint([t.fields.doc.length+" общих полей",t.fields.person.length+" полей участника",t.fields.row.length+" столбцов"].join(" · "))),
            actions(asyncButton("Скачать DOCX",async()=>{
                const file=await api(root+"/templates/"+t.id,{download:true});
                const href=URL.createObjectURL(file);
                h("a",{href,download:t.title+".docx"}).click();
                setTimeout(()=>URL.revokeObjectURL(href),30000);
            },"small"),page("Заполнить","new-"+t.id,"btn")))),
        h("details",{class:"wf-help",open:!data.templates.length},h("summary",{},"Загрузить шаблон DOCX"),
            stack(hint("Шаблон виден авторам документов. Удалите реальные подписи и личные данные. Используйте обычные абзацы и таблицы Word без ссылок, рисунков, макросов и колонтитулов."),
                grid(field("Файл Word",file),field("Название шаблона",title)),
                actions(asyncButton("Загрузить и заполнить",async()=>{
                    if (!file.files.length) throw Error("Выберите файл DOCX.");
                    const form=new FormData();
                    form.append("title",title.value);
                    form.append("file",file.files[0]);
                    const result=await post("/templates",form);
                    nav("documents","wf-new-"+result.id);
                },"primary")))))),
        panel("Поля и таблицы",stack(
            h("p",{},"Введите в Word ",h("code",{},"{{ doc.year }}")," для года или придумайте другое имя латиницей. Для необязательного блока поместите ",h("code",{},"{% if doc.address %}")," и ",h("code",{},"{% endif %}")," отдельными абзацами вокруг текста."),
            h("p",{},"В таблице создайте строку-образец. Поставьте ",h("code",{},"{{ loop.index }}")," для номера и поля участника в соседние ячейки. Для перечня вещей используйте отдельную строку с ",h("code",{},"{{ row.title }}")," и ",h("code",{},"{{ row.qty }}"),". Строки повторяются автоматически."),
            hint("Подписи нужна отдельная ячейка или абзац. Личные поля вне таблицы допускают одного участника. Нажмите на поле для копирования."),
            h("div",{class:"wf-tags"},Object.entries({...data.labels,signature:"Подпись"}).map(([k,label])=>
                asyncButton(label+" · "+personal(k),async()=>{await navigator.clipboard.writeText(personal(k));notice("Поле скопировано");},"small"))))));
}
function draftEditor(data,form,doc={}) {
    const spec=form.fields;
    let id=doc.id||"",revision=doc.revision||0;
    const title=input(doc.title||form.title,{maxLength:160});
    const fields=Object.fromEntries(spec.doc.map(k=>[k,input(doc.values?.[k],{maxLength:3000})]));
    const attendees=data.people.map(p=>({person:p,box:input(p.id,{type:"checkbox",checked:doc.people?.includes(p.id)})}));
    const rowBox=stack(), rows=[];
    function addRow(initial={}) {
        const refs=Object.fromEntries(spec.row.map(k=>[k,input(initial[k],{maxLength:3000})]));
        const line=grid(Object.entries(refs).map(([k,c])=>field(keyLabel(k),c)),act("Убрать строку",()=>{
            rows.splice(rows.indexOf(refs),1); line.remove();
        },"small"));
        rowBox.append(line);
        rows.push(refs);
    }
    (doc.rows||[]).forEach(addRow);
    const read=refs=>Object.fromEntries(Object.entries(refs).map(([k,c])=>[k,c.value.trim()]));
    function body() {
        return {title:title.value,template:form.id,values:read(fields),people:attendees.filter(r=>r.box.checked).map(r=>r.person.id),
            rows:rows.map(read),id,revision};
    }
    const feedback=stack(), result=stack();
    const instruction=h("textarea",{rows:2,maxLength:4000,placeholder:"Заполни год и адрес. Оставь обращение пустым."});
    async function fill() {
        const {values,rows}=body();
        if (!instruction.value.trim()) throw Error("Опишите, какие поля заполнить.");
        let proposal;
        const progress=h("span",{role:"status"},"Подбираю поля…");
        const controller=new AbortController();
        feedback.replaceChildren(actions(progress,act("Остановить",()=>controller.abort(),"small")));
        const started=Date.now();
        try {
            await api("/api/v1/agent/compose-form",{method:"POST",signal:controller.signal,body:{
                template:form.id,question:instruction.value,values,rows},onUpdate:data=>{
                if (data.state==="generating") progress.textContent=(data.thinking?"Qwen обдумывает":"Заполняю поля")+
                    " · "+Math.ceil((Date.now()-started)/1000)+" с";
                else proposal=data;
            }});
        } catch (e) {
            feedback.replaceChildren();
            if (controller.signal.aborted) return;
            throw e;
        }
        if (proposal?.state!=="form") {
            feedback.replaceChildren(hint(proposal?.detail || (proposal?.state==="busy"?
                "Помощник занят. Повторите чуть позже.":"Предложение не получено. Уточните запрос.")));
            return;
        }
        const changes=proposal.fields.map(change=>[change.key,change.value]);
        const proposedRows=proposal.rows;
        feedback.replaceChildren(h("strong",{},"Предложение помощника"),hint(proposal.message),
            changes.map(([k,v])=>h("div",{},keyLabel(k)+" → "+(v||"очистить"))),
            proposedRows.length?table(spec.row.map(keyLabel),proposedRows.map(r=>spec.row.map(k=>r[k]||""))):null,
            actions((changes.length||proposedRows.length)?act("Применить к черновику",()=>{
                const now=body();
                if (JSON.stringify([now.values,now.rows])!==JSON.stringify([values,rows])) {
                    notice("Поля изменились. Запросите предложение ещё раз.","error");
                    return;
                }
                for (const [key,value] of changes) fields[key].value=value;
                if (proposedRows.length) {
                    rows.length=0;
                    rowBox.replaceChildren();
                    proposedRows.forEach(addRow);
                }
                feedback.replaceChildren();instruction.value="";result.replaceChildren();
            },"primary small"):null,act("Закрыть",()=>feedback.replaceChildren(),"small")));
    }
    async function save() {
        const current=body();
        const saved=await post("/drafts",current);
        id=saved.id;
        revision=saved.revision;
        const snap=JSON.stringify(body());
        if (!doc.id) history.replaceState(null,"","#/documents/wf-edit-"+id);
        result.replaceChildren(h("strong",{},"Черновик сохранён"),preview(saved.preview,{},data.labels),
            hint("После подтверждения текст и состав фиксируются. Для исправлений создайте копию и запросите согласия заново."),
            actions(asyncButton(current.people.length?"Отправить на подпись":"Подтвердить выпуск",async()=>{
                if (snap!==JSON.stringify(body())) throw Error("Сохраните изменения перед отправкой.");
                await post("/drafts",{...body(),send:true});
                nav("documents","wf-view-"+id);
            },"primary")));
        result.scrollIntoView({block:"nearest"});
    }
    const agent=session.me.agent;
    return panel(form.title,stack(field("Название документа",title),
        spec.doc.length?grid(Object.entries(fields).map(([k,c])=>field(keyLabel(k),c))):null,
        spec.row.length?stack(h("strong",{},"Строки таблицы"),rowBox,actions(act("Добавить строку",()=>addRow(),"small"))):null,
        spec.person.length?stack(h("strong",{},spec.single?"Один участник":"Участники"),
            hint("Запрашиваются "+spec.person.map(k=>data.labels[k]||"подпись").join(", ")),
            h("div",{class:"wf-people"},attendees.map(({person:p,box})=>h("label",{},box,p.name))),
            !data.hasVault&&page("Создайте профиль для получения подписей","profile")):null,
        agent?.propose && agent?.lookup && (spec.doc.length||spec.row.length)?
            h("details",{class:"wf-help"},h("summary",{},"Заполнить с помощником"),stack(
                hint("Помощнику передаются общие поля и строки предметов. Вопросы о личных данных участник решает сам."),
                instruction,actions(asyncButton("Предложить заполнение",fill)),feedback)):null,
        actions(asyncButton("Сохранить и проверить",save,"primary"),page("К черновикам","mine")),result));
}

function review(data,id,doc) {
    const pass=password();
    const stage=stack(preview(doc.preview,{},data.labels));
    const choice=async payload=>{
        await post("/inbox/"+id,{...payload,binding:doc.binding});
        pass.value="";
        stage.replaceChildren();
        nav("documents","wf-inbox");
    };
    const approve=async()=>{
        const profile=await unlock(pass.value);
        pass.value="";
        const values=contribution(doc,profile);
        const consent=input("",{type:"checkbox"});
        const signing=doc.required.includes("signature");
        stage.replaceChildren(preview(doc.preview,values,data.labels),
            hint("Автор получит заполненный DOCX и сможет сохранить показанные данные"+(signing?" и изображение подписи.":".")+" Отозвать согласие можно до первого выпуска."),
            h("label",{},consent," Разрешаю передать эти поля"+(signing?" и поставить мою подпись":"")+" в этой версии документа"),
            actions(asyncButton(signing?"Подписать документ":"Подтвердить передачу",async()=>{
                if (!consent.checked) throw Error("Подтвердите согласие для этой версии.");
                await choice(await seal(doc,profile));
            },"primary"),act("Закрыть",()=>nav("documents","wf-inbox"))));
    };
    if (doc.phase==="waiting") {
        if (doc.decision==="approve") stage.append(actions(asyncButton("Отозвать согласие",()=>choice({choice:"withdraw"}))));
        else stage.append(data.hasVault?stack(field("Парольная фраза",pass),actions(asyncButton("Показать мою строку",approve,"primary"))):page("Создать профиль","profile","btn"),
            actions(asyncButton("Отклонить",()=>choice({choice:"decline"}),"small")));
    }
    return panel(doc.title,stack(hint("Автор · "+doc.author+" · Версия "+doc.binding.slice(0,10)+" · "+phases[doc.decision]),
        hint("Вам показаны общий текст и ваша строка. Запрашиваются "+doc.required.map(k=>data.labels[k]||"подпись").join(", ")),stage));
}
function completed(data,doc) {
    const pass=password();
    const ready=doc.phase!=="cancelled" && doc.decisions.every(d=>d.decision==="approve");
    async function issue() {
        const profile=doc.people.length?await unlock(pass.value):null;
        pass.value="";
        const response=await post("/issue/"+doc.id,{});
        const file=await completedFile(response,profile);
        const url=URL.createObjectURL(file);
        h("a",{href:url,download:doc.title.replace(/[\\/:*?"<>|]/g,"_")+".docx"}).click();
        setTimeout(()=>URL.revokeObjectURL(url),30000);
        notice("Документ собран в браузере");
    }
    return panel(doc.title,stack(hint(phases[doc.phase]+" · Версия "+doc.binding.slice(0,10)),
        doc.decisions.length?table(["Участник","Решение"],doc.decisions.map(d=>[d.name,phases[d.decision]])):null,
        ready?stack(doc.people.length?field("Парольная фраза автора",pass):null,actions(asyncButton("Скачать DOCX",issue,"primary"))):
            doc.phase==="waiting" && hint("Скачать документ можно после согласия всех участников."),
        preview(doc.preview,{},data.labels),actions(page("Создать копию","copy-"+doc.id),
            doc.phase==="waiting" && asyncButton("Отозвать запрос",async()=>{
                if (!confirm("Закрыть эту версию и удалить зашифрованные ответы участников?")) return;
                await post("/cancel/"+doc.id,{binding:doc.binding});
                nav("documents","wf-mine");
            },"small"))));
}
export async function formsPage(route) {
    const data=await api(root);
    const [,view,id]=route.split("-");
    const pending=data.inbox.filter(x=>x.decision==="pending").length;
    let active=view, content;
    if (view==="profile") content=profile(data);
    else if (view==="inbox") content=panel("Запросы на подпись",table(["Документ","Автор","Решение"],
        data.inbox.map(d=>[page(d.title,"sign-"+d.id),d.author,phases[d.decision]]),"Нет запросов на подпись"));
    else if (view==="sign") {
        active="inbox";content=review(data,id,await api(root+"/inbox/"+id));
    } else if (view==="templates" && data.write) content=templates(data);
    else if (view==="mine" && data.write) content=panel("Мои документы",table(["Документ","Этап","Согласия","Обновлён"],
        data.mine.map(d=>[page(d.title,(d.phase==="draft"?"edit-":"view-")+d.id),phases[d.phase],d.total?d.signed+" / "+d.total:"—",when(d.updated)]),
        "Выберите шаблон для первого документа"),page("Из шаблона","templates","btn primary"));
    else if (data.write && ["new","edit","view","copy"].includes(view)) {
        active="mine";
        const doc=view==="new"?{}:await api(root+"/drafts/"+id);
        const form=data.templates.find(t=>t.id===(doc.template||id));
        if (!form) throw Error("Шаблон недоступен");
        if (view==="new" && suggestion) {
            if (suggestion.account===session.me.id && suggestion.form===id) {
                doc.values=suggestion.values;
                doc.rows=suggestion.rows;
            }
            suggestion=null;
        }
        if (view==="copy") {doc.id="";doc.revision=0;doc.title+=" · копия";}
        content=doc.phase && doc.phase!=="draft" && view!=="copy"?completed(data,doc):draftEditor(data,form,doc);
    } else content=empty("Раздел недоступен");
    return [sectionHead("Документы"),formTabs(active,data.write,pending),h("div",{class:"wf-root"},content)];
}
