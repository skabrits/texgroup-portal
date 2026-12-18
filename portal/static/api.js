const byId=id=>document.getElementById(id);
let routes=[];
function show() {
  const {path,method,spec}=routes[Number(byId("route").value)];
  const root=byId("params");root.replaceChildren();
  for(const p of spec.parameters||[]) {
    const label=document.createElement("label"),input=document.createElement("input");
    label.textContent=p.name+(p.required?" *":"");input.dataset.name=p.name;input.dataset.where=p.in;
    label.append(input);root.append(label);
  }
  const json=spec.requestBody?.content?.["application/json"];
  byId("data-label").hidden=!json;
  byId("data").value=json?JSON.stringify(json.example||{},null,2):"";
  byId("output").textContent=method.toUpperCase()+" "+path;
}
async function init(){
  const schema=await (await fetch("/api/v1/openapi.json")).json();
  for(const [path,ops] of Object.entries(schema.paths))for(const [method,spec] of Object.entries(ops)){
    if(!path.startsWith("/api/v1/")||!["get","post"].includes(method)||spec.requestBody?.content?.["multipart/form-data"])continue;
    const option=document.createElement("option");option.value=routes.length;option.textContent=method.toUpperCase()+" "+path;
    routes.push({path,method,spec});byId("route").append(option);
  }
  byId("route").addEventListener("change",show);show();
}
byId("run").addEventListener("click",async()=>{
  try{
    let {path,method,spec}=routes[Number(byId("route").value)];const query=new URLSearchParams(),headers={};
    for(const el of byId("params").querySelectorAll("input")){
      if(el.dataset.where==="path"){if(!el.value)throw Error("Заполните "+el.dataset.name);path=path.replace("{"+el.dataset.name+"}",encodeURIComponent(el.value));}
      else if(el.dataset.where==="header"){if(el.value)headers[el.dataset.name]=el.value;}
      else if(el.value)query.set(el.dataset.name,el.value);
    }
    const token=byId("token").value.trim();if(token)headers.Authorization="Bearer "+token;
    const opts={method:method.toUpperCase(),headers};if(spec.requestBody){headers["Content-Type"]="application/json";opts.body=JSON.stringify(JSON.parse(byId("data").value||"{}"));}
    const res=await fetch(path+"?"+query,opts);const txt=await res.text();let content=txt;try{content=JSON.stringify(JSON.parse(txt),null,2);}catch{}
    byId("output").textContent=res.status+" "+res.statusText+"\n"+content.slice(0,120000);
  }catch(e){byId("output").textContent=e.message;}
});
init().catch(e=>byId("output").textContent=e.message);
