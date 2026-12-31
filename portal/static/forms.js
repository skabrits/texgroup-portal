import {h, act, api, link, nav, panel, sectionHead, table, actions, session, asyncButton, notice, empty, when, modal, formDialog, closeDialog, refresh} from "./ui.js";
import {unlock, saveProfile, resetProfile, prepareMigration, signatureImage, documentSignature, seal, contribution, completedFile} from "./private-doc.js";
import {pageViewer} from "./word-preview.js";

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
const phases={cancelled:"Запрос отозван",draft:"Черновик",waiting:"На согласовании",issued:"Выдан",pending:"Ожидает решения",invited:"Ожидает первого входа",approve:"Подтверждено",decline:"Отклонено",withdraw:"Отозвано"};
const input=(value="",attrs={})=>h("input",{type:"text",value,maxLength:500,...attrs});
const password=()=>input("",{type:"password",autocomplete:"off",maxLength:256});
const field=(text,control)=>h("label",{class:"wf-field"},text,control);
const stack=(...nodes)=>h("div",{class:"wf-stack"},...nodes);
const grid=(...nodes)=>h("div",{class:"wf-grid"},...nodes);
const hint=text=>h("small",{class:"wf-hint"},text);
const page=(name,dest,cls="")=>link(name,"documents","wf-"+dest,cls);
const post=(path,body)=>api(root+path,{method:"POST",body});
function downloadDocx(file,title) {
    const href=URL.createObjectURL(file);
    h("a",{href,download:title.replace(/[\\/:*?"<>|]/g,"_")+".docx"}).click();
    setTimeout(()=>URL.revokeObjectURL(href),30000);
}
const keyLabel=k=>Object.hasOwn(labels,k)?labels[k]:k.replaceAll("_"," ");
const personal=k=>"{{ person."+k+" }}";
const picture=data=>h("img",{class:"wf-sign",src:"data:image/png;base64,"+data,alt:"Образец подписи"});
export function preview(rows, values={}, names={}) {
    const output=h("div",{class:"wf-sheet"});
    function show(line) {
        return line.split(/(⟦[a-z][a-z0-9_]*⟧)/).map(part=>{
            if (!part.startsWith("⟦") || !part.endsWith("⟧")) return part;
            const key=part.slice(1,-1);
            if (!Object.hasOwn(values,key)) return h("strong",{},key==="signature"?"Подпись":names[key]||key);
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
    if (session.me.registries?.team_bios) tabs.push(["team","Анкеты команды"]);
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
function bioEditor(data, {participant, onSaved, compact=false}={}) {
    let migratedVault;
    const fields=Object.fromEntries(Object.keys(data.labels).map(k=>[k,input(data.values[k],{autocomplete:"off"})]));
    const message=h("small",{class:"wf-hint",role:"status"});
    const legacy=h("details",{class:"wf-help"});
    if (data.legacy && data.documents) {
        const pass=password();
        legacy.append(h("summary",{},"Перенести поля из прежнего профиля"),
            stack(hint("Откройте старую анкету один раз. Проверьте поля перед сохранением. Заполненные строки сохранят свои значения."),
            field("Прежняя парольная фраза",pass),
            actions(asyncButton("Подставить старые данные",async()=>{
                let old;
                try {
                    old=await prepareMigration(pass.value);
                } catch (error) {
                    message.textContent=error.message;
                    return;
                } finally {
                    pass.value="";
                }
                if (old.account!==data.account) throw Error("Аккаунт изменился.");
                migratedVault=old.vault;
                for (const [key,control] of Object.entries(fields)) {
                    if (!control.value.trim() && old.values?.[key]) control.value=old.values[key];
                }
                legacy.open=false;
                if (extraFields) extraFields.open=true;
                message.textContent="Проверьте поля. При сохранении они перейдут из защищённого профиля в анкету.";
            }))));
    }
    const save=asyncButton("Сохранить анкету",async()=>{
        if (data.account!==session.me?.id) throw Error("Аккаунт изменился.");
        const values={};
        for (const [key,control] of Object.entries(fields)) {
            const value=control.value.trim();
            if (!participant || value!==(data.values[key]||"")) values[key]=value;
        }
        if (participant && !Object.keys(values).length) {
            message.textContent="Изменений нет";
            return;
        }
        let saved;
        try {
            const body={revision:data.revision,values};
            if (participant) saved=await post("/bio/team/"+encodeURIComponent(participant.id),body);
            else saved=await post("/bio",{...body,migrated_vault:migratedVault});
        } catch (error) {
            message.textContent=error.message;
            return;
        }
        if (migratedVault) {
            migratedVault=undefined;
            legacy.remove();
        }
        data.revision=saved.revision;
        data.values=saved.values;
        const owner=participant?.id || data.account;
        if (session.me?.id===owner && session.me.onboarding) {
            session.me.onboarding.bio=Object.keys(saved.values).length>0;
        }
        message.textContent="Анкета сохранена";
        if (save.isConnected) await onSaved?.(saved);
    },"primary");
    const main=[], more=[];
    for (const [key,control] of Object.entries(fields)) {
        const extra=compact && !["fio","course","direction","phone"].includes(key);
        (extra?more:main).push(field(data.labels[key],control));
    }
    const extraFields=more.length>0 && h("details",{class:"wf-help"},
        h("summary",{},"Остальные поля анкеты"),grid(more));
    const controls=stack(grid(main),extraFields);
    controls.addEventListener("input",()=>{
        if (!migratedVault) message.textContent="";
    });
    const help=participant ? participant.email && hint(participant.email) :
        hint("Вы и глава техгруппы можете заполнять и исправлять анкету. В «Составе» участники с правом просмотра видят ФИО, мобильный или служебный телефон, место работы, курс и направление. Передачу данных автору документа вы подтверждаете отдельно.");
    const buttons=actions(save,participant && act("Отмена",closeDialog),message);
    if (participant) buttons.classList.add("bio-actions");
    const content=stack(help,data.legacy && data.documents && legacy,controls,buttons);
    return onSaved ? content : panel("Анкета · Bio",content);
}

export async function openBioEditor(button) {
    const data=await api(root+"/bio");
    if (!button.isConnected || data.account!==session.me?.id) return;
    const content=bioEditor(data,{
        compact:true,
        onSaved:()=>{
            close();
            notice("Анкета сохранена");
            refresh();
        }
    });
    const close=modal("Анкета · Bio",content,true);
}

export function teamBioButton(person, labels, onSaved, {roster=false}={}) {
    const account=session.me.id;
    const name=person.name || person.fio;
    const editLabel=roster ? "Изменить Bio" : "Открыть анкету";
    const label=person.filled ? editLabel : "Заполнить Bio";
    const button=asyncButton(label,async()=>{
        const bio=await api(root+"/bio/team/"+encodeURIComponent(person.id));
        if (!button.isConnected || account!==session.me?.id) return;
        document.querySelector('#notices [data-category="team-bio"]')?.remove();
        const content=bioEditor({...bio,labels,account},{
            participant:person,
            onSaved:async saved=>{
                close();
                if (account!==session.me?.id) return;
                notice("Анкета сохранена","team-bio",2500);
                if (button.isConnected) await onSaved(saved);
            }
        });
        const close=modal("Bio · "+name,content,true);
    },roster ? "small subtle roster-edit" : "small","edit");
    button.setAttribute("aria-label",label+" · "+name);
    return button;
}

async function teamBios() {
    const {people,labels}=await api(root+"/bio/team");
    const search=input("",{type:"search",placeholder:"Найти участника","aria-label":"Найти участника"});
    const list=h("div");
    function row(person) {
        return [person.name,teamBioButton(person,labels,saved=>{
            person.filled=Object.keys(saved.values).length>0;
            draw();
        })];
    }
    function draw() {
        const query=search.value.trim().toLowerCase();
        const found=people.filter(p=>p.name.toLowerCase().includes(query));
        list.replaceChildren(table(["Участник","Анкета"],found.map(row),"Участников не найдено"));
    }
    search.addEventListener("input",draw);
    draw();
    return panel("Анкеты команды",list,actions(link("Состав","roster","","btn"),search));
}

function newPhrase(label, optional=false) {
    const first=password(), repeat=password();
    first.autocomplete=repeat.autocomplete="new-password";
    const el=grid(field(label,first),field("Повторите фразу",repeat));
    el.addEventListener("input",()=>{
        first.setCustomValidity("");
        repeat.setCustomValidity("");
    });
    function read() {
        const short=first.value.length<12 && (!optional || first.value.length>0);
        const invalid=short ? first : first.value!==repeat.value ? repeat : null;
        if (invalid) {
            invalid.setCustomValidity(short?"Введите не менее 12 символов.":"Фразы различаются.");
            invalid.reportValidity();
            return null;
        }
        return first.value;
    }
    return {
        el,
        read,
        clear() { first.value=repeat.value=""; }
    };
}

export function receivingKey(onSaved) {
    const phrase=newPhrase("Парольная фраза автора");
    const account=session.me.id;
    const el=stack(h("strong",{},"Первый запрос подписи"),
        hint("Придумайте фразу от 12 символов и сохраните её. Она понадобится для скачивания подписанных документов."),
        phrase.el);
    let ready=false;
    async function prepare() {
        if (ready) return true;
        if (account!==session.me?.id) throw Error("Аккаунт изменился.");
        const value=phrase.read();
        if (value===null) return false;
        await saveProfile(null,value,"");
        ready=true;
        phrase.clear();
        onSaved();
        el.replaceChildren(hint("Ключ для получения подписей сохранён."));
        return el.isConnected && account===session.me?.id;
    }
    return {el,prepare};
}

async function resetPanel() {
    const info=await api(root+"/vault/reset");
    const back=page("Отмена","profile","btn");
    const content=stack(
        h("p",{},"Для подписи и получения новых документов браузер создаст новый ключ. Образец подписи потребуется загрузить заново."),
        info.legacy && hint("После сброса вы потеряете доступ к полям старой зашифрованной анкеты. Поля, уже перенесённые в Bio, сохранятся."),
        (info.waiting+info.issued)>0 && h("p",{},"Для скачивания ваших прежних документов понадобится старая фраза. На согласовании — "+
            info.waiting+", выпущено — "+info.issued+". Если вы забыли фразу, запросите подписи заново."));
    if (!info.ready) {
        content.append(hint("Войдите повторно под своей учётной записью. После входа у вас будет пять минут, чтобы задать фразу."),
            actions(asyncButton("Подтвердить вход",async()=>{
                if (info.account!==session.me?.id) throw Error("Аккаунт изменился.");
                const {url}=await post("/vault/reset/login",{revision:info.revision});
                if (url===location.pathname+location.hash) refresh();
                else location.assign(url);
            },"primary"),back));
    } else {
        const phrase=newPhrase("Новая парольная фраза");
        const file=input("",{type:"file",accept:"image/png,image/jpeg"});
        const consent=input("",{type:"checkbox"});
        content.append(phrase.el,hint("Минимум 12 символов. Фраза остаётся в браузере."),
            field("Новая подпись · PNG или JPEG, можно добавить позже",file),
            h("label",{},consent," Заменить мой ключ и образец подписи"),
            actions(asyncButton("Сбросить фразу",async()=>{
                const value=phrase.read();
                if (value===null) return;
                if (!consent.checked) throw Error("Подтвердите замену ключа.");
                const image=file.files.length?await signatureImage(file.files[0]):"";
                await resetProfile(info,value,image);
                phrase.clear();
                notice("Новая парольная фраза сохранена");
                nav("documents","wf-profile");
            },"primary"),back));
    }
    return panel("Сброс парольной фразы",content);
}

function signatureEditor(data, onReady, label="Открыть подпись") {
    const frame=stack();
    const pass=password();
    function edit(profile=null) {
        let image=profile?.signature||"";
        const view=h("div",{},image&&picture(image));
        const upload=input("",{type:"file",accept:"image/png,image/jpeg"});
        const remove=act("Убрать",()=>{
            upload.value="";
            image="";
            view.replaceChildren();
        },"small");
        const phrase=profile && onReady ? null :
            newPhrase(profile?"Новая фраза для смены":"Отдельная парольная фраза",!!profile);
        upload.onchange=async()=>{
            if (!upload.files.length) return;
            save.disabled=upload.disabled=remove.disabled=true;
            image="";
            view.replaceChildren();
            try {
                image=await signatureImage(upload.files[0]);
                view.replaceChildren(picture(image));
            } catch(e) { notice(e.message,"error"); upload.value=""; }
            finally {save.disabled=upload.disabled=remove.disabled=false;}
        };
        const save=asyncButton(onReady?"Сохранить и проверить подпись":"Зашифровать и сохранить",async()=>{
            if (onReady && !image) throw Error("Выберите изображение своей подписи.");
            const value=phrase ? phrase.read() : pass.value;
            if (value===null) return;
            const account=session.me.id;
            const signature=image;
            await saveProfile(profile,value || pass.value,signature);
            phrase?.clear();
            data.hasVault=true;
            locked();
            if (onReady) await onReady({account, signature, values:profile?.values});
            else notice("Настройки подписи сохранены");
        },"primary");
        frame.replaceChildren(field("Образец подписи · PNG или JPEG",upload),actions(view,remove),
            hint(onReady ? "Браузер зашифрует образец. На следующем шаге проверьте документ и подтвердите подпись." :
                "Парольная фраза защищает подпись и ключ получения подписанных документов. Чтобы только получать подписи, оставьте изображение пустым."));
        if (phrase) frame.append(phrase.el,
            hint("Минимум 12 символов. "+(profile?"Для сохранения текущей фразы оставьте оба поля пустыми.":"")));
        frame.append(actions(save,profile&&act("Закрыть без сохранения",locked)));
    }
    function locked() {
        pass.value="";
        frame.replaceChildren(field("Парольная фраза",pass),actions(asyncButton(label,async()=>{
            const profile=await unlock(pass.value);
            if (onReady && profile.signature) {
                pass.value="";
                await onReady({account:profile.account, signature:profile.signature, values:profile.values});
            } else edit(profile);
        },"primary"),page("Забыли фразу?","profile-reset","btn subtle")));
    }
    if (data.hasVault) locked(); else edit();
    if (onReady) return frame;
    return panel("Подпись",stack(hint("Подписание каждого документа подтверждается отдельно."),frame));
}

export async function personalPanel(view) {
    if (view==="team") return teamBios();
    const bio=await api(root+"/bio");
    return stack(bioEditor(bio),bio.documents && signatureEditor(bio),
        bio.admin && panel("Поля анкеты",categoryEditor(bio.labels)));
}
function uploader(previous) {
    const file=input("",{type:"file",accept:".docx"});
    const title=input(previous?.title||"",{maxLength:160,placeholder:"Например, выдача ключей"});
    const stage=stack();
    file.onchange=()=>{
        stage.replaceChildren();
        if (!title.value) title.value=file.files[0]?.name.replace(/\.docx$/i,"")||"";
    };
    function selected() {
        if (!file.files.length) throw Error("Выберите файл DOCX.");
        const form=new FormData();
        form.append("file",file.files[0]);
        return form;
    }
    function inspect() {
        const form=selected();
        stage.replaceChildren(pageViewer(()=>post("/templates/preview",form)));
    }
    async function upload() {
        const form=selected();
        form.append("title",title.value);
        if (previous) form.append("previous",previous.id);
        const result=await post("/templates",form);
        nav("documents","wf-new-"+result.id);
    }
    return stack(hint(previous?
        "Новая версия появится в списке шаблонов. У созданных документов и черновиков останется прежняя версия.":
        "Шаблон виден авторам документов. Уберите реальные подписи и личные данные. Сохраните в Word или LibreOffice как DOCX. Примите или отклоните исправления перед загрузкой."),
        grid(field("Файл Word",file),field("Название шаблона",title)),
        actions(asyncButton("Предпросмотр",inspect),asyncButton(previous?"Обновить и заполнить":"Загрузить и заполнить",upload,"primary")),
        stage);
}
function deleteTemplateButton(t) {
    return act("Удалить",()=>{
        const details=h("p",{},"Шаблон «",t.title,"» исчезнет из списка у всех авторов. ",
            "Созданные по нему документы и черновики сохранятся.");
        formDialog("Удалить шаблон?",details,
            ()=>post("/templates/"+encodeURIComponent(t.id)+"/delete",{confirmed:true}),"Удалить",{
                danger:true,
                after:()=>{
                    notice("Шаблон удалён");
                    refresh();
                }
            });
    },"small danger");
}
function templateRow(t) {
    const url=root+"/templates/"+t.id;
    const update=t.can_update && uploader(t);
    if (update) update.hidden=true;
    return stack(h("div",{class:"wf-template-row"},stack(h("strong",{},t.title),
        hint([t.fields.doc.length+" общих полей",t.fields.person.length+" полей участника",t.fields.row.length+" столбцов"].join(" · "))),
        actions(act("Предпросмотр",()=>modal(t.title,pageViewer(()=>api(url+"/pages")),true),"small"),
            asyncButton("Скачать DOCX",async()=>{
                const file=await api(url,{download:true});
                downloadDocx(file,t.title);
            },"small"),update && act("Загрузить версию",e=>{
                update.hidden=!update.hidden;
                e.currentTarget.setAttribute("aria-expanded",String(!update.hidden));
                e.currentTarget.textContent=update.hidden?"Загрузить версию":"Свернуть";
            },"small"),page("Заполнить","new-"+t.id,"btn"),t.can_update && deleteTemplateButton(t))),update);
}
function templates(data) {
    return stack(panel("Шаблоны Word",stack(
        data.templates.map(templateRow),
        h("details",{class:"wf-help",open:!data.templates.length},h("summary",{},"Загрузить шаблон DOCX"),uploader()))),
        panel("Поля и таблицы",stack(
            h("p",{},"Введите в Word ",h("code",{},"{{ doc.year }}")," для года или придумайте другое имя латиницей. Для необязательного блока поместите ",h("code",{},"{% if doc.address %}")," и ",h("code",{},"{% endif %}")," отдельными абзацами вокруг текста."),
            h("p",{},"В таблице создайте строку-образец. Поставьте ",h("code",{},"{{ loop.index }}")," для номера и поля участника в соседние ячейки. Для перечня вещей используйте отдельную строку с ",h("code",{},"{{ row.title }}")," и ",h("code",{},"{{ row.qty }}"),". Строки повторяются автоматически."),
            hint("Подписи нужна отдельная ячейка или абзац. Личные поля вне таблицы допускают одного участника. Нажмите на поле для копирования."),
            h("div",{class:"wf-tags"},Object.entries({...data.labels,signature:"Подпись"}).map(([k,label])=>
                asyncButton(label+" · "+personal(k),async()=>{await navigator.clipboard.writeText(personal(k));notice("Поле скопировано");},"small"))))));
}
export function documentPreview(load, fallback, names) {
    const label=key=>names[key]||keyLabel(key);
    function describe({empty,bio},messages) {
        if (empty?.length) messages.push("Пустые поля документа — "+empty.map(keyLabel).join(", ")+".");
        if (!bio?.missing) return "";
        for (const [key,rows] of Object.entries(bio.missing)) {
            messages.push("«"+label(key)+"» "+(bio.snapshot?"пропущено в документе":"не заполнено в Bio")+
                " у участников № "+rows.join(", ")+".");
        }
        if (bio.snapshot) return "Здесь показаны данные, согласованные при выпуске.";
        const notes=[];
        if (bio.directory_names) notes.push("Для участников со скрытым Bio показаны имена аккаунтов.");
        if (bio.restricted.length) notes.push("Скрыто по правам доступа — "+bio.restricted.map(label).join(", ")+".");
        notes.push("Предпросмотр использует доступные данные на текущий момент. При выпуске в DOCX попадут данные, подтверждённые участниками.");
        return notes.join(" ");
    }
    return pageViewer(load,{text:fallback && preview(fallback,{},names),
        renderText:rows=>preview(rows,{},names),describe});
}
function authorPreview(data,doc) {
    return documentPreview(()=>api(root+"/drafts/"+doc.id+"/pages?revision="+doc.revision),doc.preview,data.labels);
}
function deleteDraftButton(doc,after) {
    return act("Удалить",()=>{
        const {id,revision,title}=doc;
        formDialog("Удалить черновик?",h("p",{},"Черновик «",title,"» будет удалён без возможности восстановления."),
            ()=>post("/drafts/"+encodeURIComponent(id)+"/delete",{revision}),"Удалить",{
                danger:true,
                after:()=>{
                    notice("Черновик удалён");
                    after();
                }
            });
    },"small danger");
}
function deleteDocumentButton(doc,after) {
    return asyncButton("Удалить",async()=>{
        const path="/drafts/"+encodeURIComponent(doc.id)+"/remove";
        const info=await api(root+path);
        const details=stack(
            h("strong",{},info.title),
            hint(phases[info.phase]+" · "+when(info.updated)+" · Версия "+info.version),
            info.total>0 && h("p",{},"Согласия · "+info.signed+" из "+info.total),
            h("p",{},info.total
                ? "Документ, запросы и ответы участников с подписями будут удалены навсегда."
                : "Документ будет удалён навсегда.")
        );
        formDialog("Удалить документ?",details,
            ()=>post(path,{stamp:info.stamp,confirmed:true}),"Удалить",{
                danger:true,
                after:()=>{
                    notice("Документ удалён");
                    after();
                }
            });
    },"small danger");
}
function draftEditor(data,form,doc={}) {
    const spec=form.fields;
    const remove=deleteDraftButton(doc,()=>nav("documents","wf-mine"));
    remove.hidden=!doc.id;
    const title=input(doc.title||form.title,{maxLength:160});
    const fields=Object.fromEntries(spec.doc.map(k=>[k,input(doc.values?.[k],{maxLength:3000})]));
    const attendees=data.people.map(p=>({person:p,box:input(p.id,{type:"checkbox",checked:doc.people?.includes(p.id)})}));
    const rowBox=stack(), rows=[];
    function addRow(initial={}) {
        const refs=Object.fromEntries(spec.row.map(k=>[k,input(initial[k],{maxLength:3000})]));
        const line=grid(Object.entries(refs).map(([k,c])=>field(keyLabel(k),c)),act("Убрать строку",()=>{
            rows.splice(rows.indexOf(refs),1); line.remove(); result.replaceChildren();
        },"small"));
        rowBox.append(line);
        rows.push(refs);
    }
    (doc.rows||[]).forEach(addRow);
    const read=refs=>Object.fromEntries(Object.entries(refs).map(([k,c])=>[k,c.value.trim()]));
    function body() {
        return {title:title.value,template:form.id,values:read(fields),people:attendees.filter(r=>r.box.checked).map(r=>r.person.id),
            rows:rows.map(read),id:doc.id||"",revision:doc.revision||0};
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
                template:form.id,draft_id:doc.id,question:instruction.value,values,rows},onUpdate:data=>{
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
    function inspect() {
        const current=body();
        result.replaceChildren(documentPreview(()=>post("/pages",current),null,data.labels));
        result.scrollIntoView({block:"nearest"});
    }
    async function paper() {
        const current=body();
        const file=await api(root+"/download",{method:"POST",body:current,download:true});
        downloadDocx(file,current.title+" — для печати");
    }
    async function save() {
        const current=body();
        const saved=await post("/drafts",current);
        const changed=JSON.stringify(current)!==JSON.stringify(body());
        if (!doc.id) history.replaceState(null,"","#/documents/wf-edit-"+saved.id);
        Object.assign(doc,{id:saved.id,revision:saved.revision,title:current.title.trim()});
        remove.hidden=false;
        if (changed) {
            result.replaceChildren(hint("Во время сохранения поля изменились. Сохраните черновик ещё раз."));
            return;
        }
        const savedBody=body();
        const signing=current.people.length>0 && spec.person.includes("signature");
        const setup=signing && !data.hasVault ? receivingKey(()=>{data.hasVault=true;}) : null;
        const label=signing ? "Отправить на подпись" : current.people.length ? "Запросить согласие" : "Подтвердить выпуск";
        result.replaceChildren(h("strong",{},"Черновик сохранён"),authorPreview(data,{...current,...saved}),
            hint(form.deleted ? "Шаблон удалён. После отправки текст и состав зафиксируются." :
                "После подтверждения текст и состав фиксируются. Для исправлений создайте копию и запросите согласия заново."));
        if (setup) result.append(setup.el);
        result.append(actions(asyncButton(label,async()=>{
            if (setup && !await setup.prepare()) return;
            if (JSON.stringify(savedBody)!==JSON.stringify(body())) throw Error("Сохраните изменения перед отправкой.");
            await post("/drafts",{...savedBody,send:true});
            nav("documents","wf-view-"+saved.id);
        },"primary")));
        result.scrollIntoView({block:"nearest"});
    }
    const agent=session.me.agent;
    const editor=stack(field("Название документа",title),
        spec.doc.length?grid(Object.entries(fields).map(([k,c])=>field(keyLabel(k),c))):null,
        spec.row.length?stack(h("strong",{},"Строки таблицы"),rowBox,actions(act("Добавить строку",()=>{
            addRow(); result.replaceChildren();
        },"small"))):null,
        spec.person.length?stack(h("strong",{},spec.single?"Один участник":"Участники"),
            hint("Запрашиваются "+spec.person.map(k=>data.labels[k]||"подпись").join(", ")),
            h("div",{class:"wf-people"},attendees.map(({person:p,box})=>h("label",{},box,p.name)))):null,
        agent?.propose && agent?.lookup && (spec.doc.length||spec.row.length)?
            h("details",{class:"wf-help"},h("summary",{},"Заполнить с помощником"),stack(
                hint("Помощнику передаются общие поля и строки предметов. Вопросы о личных данных участник решает сам."),
                instruction,actions(asyncButton("Предложить заполнение",fill)),feedback)):null,
        actions(act("Предпросмотр",inspect),asyncButton("Скачать DOCX для печати",paper,"","download"),
            asyncButton("Сохранить и проверить",save,"primary"),page("К черновикам","mine"),remove));
    editor.addEventListener("input",event=>{
        if (event.target!==instruction) result.replaceChildren();
    });
    return panel(form.title,stack(editor,result));
}

function review(data,id,doc) {
    const signing=doc.required.includes("signature");
    const pages=root+"/inbox/"+id+"/pages?binding="+encodeURIComponent(doc.binding);
    const stage=stack(documentPreview(()=>api(pages),doc.preview,data.labels));
    const choice=async payload=>{
        await post("/inbox/"+id,{...payload,binding:doc.binding});
        stage.replaceChildren();
        nav("documents","wf-inbox");
    };
    const approve=async(profile)=>{
        const bio=await api(root+"/bio");
        profile ??= {account:bio.account};
        if (profile.account!==bio.account || bio.account!==session.me?.id) throw Error("Аккаунт изменился.");
        if (!signing && !bio.revision) throw Error("Сначала сохраните анкету в разделе «Мои данные».");
        profile.values=bio.revision?bio.values:(profile.values || {});
        const values=contribution(doc,profile);
        if (signing && !values.signature) throw Error("Загрузите подпись в «Мои данные».");
        if (signing) values.signature=await documentSignature(values.signature);
        if (doc.key_list && !values.fio?.trim()) throw Error("Заполните ФИО в разделе «Мои данные».");
        const consent=input("",{type:"checkbox"});
        const local=preview(doc.preview,values,data.labels);
        const shared=h("div",{class:"wf-share"},doc.required.map(key=>
            stack(hint(key==="signature"?"Подпись":data.labels[key]||key),
                key==="signature" && values[key]?picture(values[key]):h("span",{},values[key]||"—"))));
        const legacy=!bio.revision && Object.keys(profile.values).length>0;
        stage.replaceChildren(legacy?local:pageViewer(()=>api(pages+"&bio_revision="+bio.revision),
            {text:local,signature:values.signature}),
            shared,
            hint("Автор получит заполненный DOCX и сможет сохранить показанные данные"+(signing?" и изображение подписи.":".")+" Отозвать согласие можно до первого выпуска."),
            h("label",{},consent," Разрешаю передать эти поля"+(signing?" и поставить мою подпись":"")+" в этой версии документа"),
            actions(asyncButton(signing?"Подписать документ":"Подтвердить передачу",async()=>{
                if (!consent.checked) throw Error("Подтвердите согласие для этой версии.");
                if (profile.account!==session.me?.id) throw Error("Аккаунт изменился.");
                if (doc.bio_only) await choice({choice:"approve",bio_revision:bio.revision});
                else await choice(await seal(doc,profile));
            },"primary"),act("Закрыть",()=>nav("documents","wf-inbox"))));
    };
    if (doc.phase==="waiting") {
        if (doc.decision==="approve") stage.append(actions(asyncButton("Отозвать согласие",()=>choice({choice:"withdraw"}))));
        else {
            const label=doc.key_list?"Проверить подпись":"Показать мою строку";
            stage.append(signing ? signatureEditor(data,approve,label) : actions(asyncButton(label,approve,"primary")),
                actions(page("Мои данные","profile"),asyncButton("Отклонить",()=>choice({choice:"decline"}),"small")));
        }
    }
    return panel(doc.title,stack(hint("Автор · "+doc.author+" · Версия "+doc.binding.slice(0,10)+" · "+phases[doc.decision]),
        hint((doc.key_list ? "Проверьте список для вахты. " : "Вам показаны общий текст и ваша строка. ")+
            "Запрашиваются "+doc.required.map(k=>data.labels[k]||"подпись").join(", ")),stage));
}
function completed(data,doc) {
    const pass=password();
    const encrypted=doc.people.length>0 && !doc.bio_only;
    const ready=doc.phase!=="cancelled" && doc.decisions.every(d=>d.decision==="approve");
    async function issue() {
        const profile=encrypted?await unlock(pass.value,doc.id):null;
        pass.value="";
        const response=await post("/issue/"+doc.id,{});
        const file=await completedFile(response,profile);
        downloadDocx(file,doc.title);
        notice("Документ собран в браузере");
    }
    return panel(doc.title,stack(hint(phases[doc.phase]+" · Версия "+doc.binding.slice(0,10)),
        doc.decisions.length?table(["Участник","Решение"],doc.decisions.map(d=>[d.name,phases[d.decision]])):null,
        doc.archived_vault && doc.phase!=="cancelled" && hint("Для этого документа нужна прежняя фраза автора. Если вы её забыли, запросите подписи заново."),
        ready?stack(encrypted?field(doc.archived_vault?"Прежняя фраза автора":"Парольная фраза автора",pass):null,
            actions(asyncButton("Скачать DOCX",issue,"primary"),
                encrypted && !doc.archived_vault && page("Забыли фразу?","profile-reset","btn subtle"))):
            doc.phase==="waiting" && hint("Скачать документ можно после согласия всех участников."),
        authorPreview(data,doc),actions(doc.key_list ? link("К ключам помещений","room-keys") :
            !doc.form.deleted && page("Создать копию","copy-"+doc.id),
            doc.phase==="waiting" && asyncButton("Отозвать запрос",async()=>{
                if (!confirm("Закрыть эту версию и удалить зашифрованные ответы участников?")) return;
                await post("/cancel/"+doc.id,{binding:doc.binding});
                nav("documents","wf-mine");
            },"small"),
            deleteDocumentButton(doc,()=>nav("documents","wf-mine")))));
}
function myDocuments(docs) {
    const list=table(["Документ","Этап","Согласия","Обновлён","Действия"],docs.map(doc=>{
        const editable=doc.phase==="draft";
        return [page(doc.title,(editable?"edit-":"view-")+doc.id),phases[doc.phase],
            doc.total?doc.signed+" / "+doc.total:"",when(doc.updated),
            editable?deleteDraftButton(doc,refresh):deleteDocumentButton(doc,refresh)];
    }),"Выберите шаблон для первого документа");
    list.classList.add("wf-mine");
    return panel("Мои документы",list,page("Из шаблона","templates","btn primary"));
}
export async function formsPage(route) {
    const data=await api(root);
    const [,view,id]=route.split("-");
    const pending=data.inbox.filter(x=>x.decision==="pending").length;
    let active=view, content;
    if (view==="profile" && id==="reset") content=await resetPanel();
    else if (view==="profile" || view==="team") content=await personalPanel(view);
    else if (view==="inbox") content=panel("Запросы на подпись",table(["Документ","Автор","Решение"],
        data.inbox.map(d=>[page(d.title,"sign-"+d.id),d.author,phases[d.decision]]),"Нет запросов на подпись"));
    else if (view==="sign") {
        active="inbox";content=review(data,id,await api(root+"/inbox/"+id));
    } else if (view==="templates" && data.write) content=templates(data);
    else if (view==="mine" && data.write) content=myDocuments(data.mine);
    else if (data.write && ["new","edit","view","copy"].includes(view)) {
        active="mine";
        const doc=view==="new"?{}:await api(root+"/drafts/"+id);
        const form=data.templates.find(t=>t.id===(doc.template||id))||doc.form;
        if (!form && !(doc.key_list && view === "view")) throw Error("Шаблон недоступен");
        if (view==="new" && suggestion) {
            if (suggestion.account===session.me.id && suggestion.form===id) {
                doc.values=suggestion.values;
                doc.rows=suggestion.rows;
            }
            suggestion=null;
        }
        if (view==="copy") {
            if (form.deleted) throw Error("Шаблон удалён. Для нового документа выберите другой шаблон.");
            doc.id="";doc.revision=0;doc.title+=" · копия";
        }
        content=doc.phase && doc.phase!=="draft" && view!=="copy"?completed(data,doc):draftEditor(data,form,doc);
    } else content=empty("Раздел недоступен");
    return [sectionHead("Документы"),formTabs(active,data.write,pending),h("div",{class:"wf-root"},content)];
}
