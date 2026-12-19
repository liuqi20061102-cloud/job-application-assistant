"use strict";
const $=s=>document.querySelector(s);
let token="",demo=false,paused=true,jobs=[],view="all",selected=null,profile={},targeting={};
function node(tag,text,cls){const e=document.createElement(tag);if(text!=null)e.textContent=text;if(cls)e.className=cls;return e;}
function notice(message){$("#notice").hidden=!message;$("#notice").textContent=message;}
async function api(path,data){const response=await fetch(path,{method:data===undefined?"GET":"POST",headers:{Authorization:`Bearer ${token}`,"Content-Type":"application/json"},body:data===undefined?undefined:JSON.stringify(data)});const result=await response.json();if(!response.ok)throw new Error(result.error||"请求失败");return result;}
async function task(button,fn){button.disabled=true;notice("");try{await fn();}catch(e){notice(e.message);}finally{button.disabled=false;}}
function isAttention(job){return ["需你处理","待核对"].includes(job.status);}
function render(){
 const q=$("#search").value.trim().toLowerCase();
 const filtered=jobs.filter(j=>(view!=="human"||isAttention(j))&&[j.company,j.title,j.hr_id,j.note].join(" ").toLowerCase().includes(q));
 $("#total").textContent=jobs.length;$("#attention").textContent=jobs.filter(isAttention).length;$("#empty").hidden=filtered.length>0;
 const rows=$("#rows");rows.replaceChildren();
 for(const job of filtered){
  const tr=node("tr"),name=node("td");name.append(node("strong",job.company),node("small",job.title));
  if(job.fit)name.append(node("small",`${job.fit.score} 分 · ${job.fit.category}${job.fit.remote?" · 远程":""}${job.fit.eligible?"":" · 需核对条件"}`));
  tr.append(name,node("td",job.hr_id));const status=node("td");
  status.append(node("span",job.status,"status"+(isAttention(job)?" attention":"")));
  tr.append(status,node("td",new Date(job.updated_at).toLocaleString("zh-CN",{month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit"})));
  const cell=node("td"),button=node("button","查看记录");button.addEventListener("click",()=>task(button,()=>showDetail(job.id)));cell.append(button);tr.append(cell);rows.append(tr);
 }
}
async function refresh(){
 const [list,health,selection]=await Promise.all([api("/api/jobs"),api("/api/health"),api("/api/targeting")]);
 jobs=list.jobs;paused=health.paused;targeting=selection.preferences;
 const usage=selection.usage,g=usage.greeting;
 $("#daily-usage").textContent=`${usage.day} · 首次沟通已确认 ${g.confirmed} / ${targeting.daily_limit} · 执行中或待核对 ${g.reserved-g.confirmed} · 简历附件已确认 ${usage.resume.confirmed}`;
 $("#control").textContent=paused?"开始处理":"暂停处理";$("#run-status").textContent=paused?"● 当前已暂停":"● 正在处理已加入的岗位";
 $("#mode").textContent=demo?"演示模式":"本地运行";
 $("#setup-status").textContent=profile.name?`${profile.name} · ${profile.blocks?.length||0} 个简历段落`+(demo?"":" · "+(health.model_configured?"模型已配置":"待配置模型 Key")):"先填写简历资料，再开始处理。";render();
}
function section(title,text){const wrap=node("section",null,"detail-section");wrap.append(node("h3",title));if(text!==undefined)wrap.append(node("pre",text));return wrap;}
async function showDetail(id){selected=id;const detail=await api(`/api/jobs/${id}`),j=detail.job;$("#detail-title").textContent=j.company+" · "+j.title;const body=$("#detail-body");body.replaceChildren();const top=node("p",`${j.status} · HR ${j.hr_id}`),link=node("a","打开岗位 ↗");link.href=j.url;link.target="_blank";link.rel="noopener";body.append(top,link);const trigger=detail.messages.find(m=>m.event_id===j.resume_request_id);if(trigger)body.append(section("HR 索要简历的原消息",trigger.text));body.append(section("最近情况",j.note||"暂无备注"),section("招呼语",j.greeting||"尚未生成"));if(j.resume.version){const part=section("岗位版简历",`版本：${j.resume.version}\n已采用改写：${j.resume.accepted.length} 条；拦截：${j.resume.dropped.length} 条\n缺失项：${j.resume.missing.join("、")||"无"}`);const download=node("button","下载 PDF","secondary");download.onclick=()=>task(download,async()=>{const file=await api(`/api/jobs/${id}/file`);saveFile(Uint8Array.from(atob(file.base64),c=>c.charCodeAt(0)),file.filename,"application/pdf");});part.append(download);
if(j.resume.accepted.length){const changes=node("details");changes.append(node("summary","查看采用的改写与依据"));for(const change of j.resume.accepted){changes.append(section(change.block_id,`原文：${change.original}\n改写：${change.revised}\n依据：${change.basis}`));}part.append(changes);}
body.append(part);}
if(j.fit)body.append(section("岗位匹配",`${j.fit.score} 分 · ${j.fit.category}\n${j.fit.reasons.join("\n")}\n${j.fit.blocked.map(v=>"不符合："+v).join("\n")}\n${j.fit.gaps.map(v=>"待确认："+v).join("\n")}`));
const messages=section("HR 消息");if(!detail.messages.length)messages.append(node("p","暂无已记录消息","muted"));for(const m of detail.messages){const p=node("div",m.text,"message");p.append(node("small",new Date(m.created_at).toLocaleString()));messages.append(p);}body.append(messages);
const actions=section("发送记录");for(const a of detail.actions){const p=node("p",`${a.kind==="greeting"?"招呼语":"简历"} · ${{pending:"待发送",claimed:"执行中",confirmed:"已确认发送",uncertain:"待人工核对"}[a.state]}`);actions.append(p);if(a.receipt)actions.append(node("p",a.receipt,"muted"));if(!demo&&a.kind==="resume"&&a.state==="pending"&&detail.manual_resume_ready){const b=node("button","登记手动发送的 PDF","secondary");b.onclick=()=>task(b,async()=>{if(!window.confirm("请确认 BOSS 对应 HR 会话已出现同名附件。\n"+a.payload.filename))return;await api(`/api/actions/${a.id}/manual-resume`,{filename:a.payload.filename});await refresh();await showDetail(id);});actions.append(b);}if(a.state==="uncertain"){for(const [label,sent]of [["网页中已发送",true],["确认未发送，允许重试",false]]){const b=node("button",label,"secondary");b.onclick=()=>task(b,async()=>{await api(`/api/actions/${a.id}/resolve`,{sent});await refresh();await showDetail(id);});actions.append(b);}}}if(!detail.actions.length)actions.append(node("p","暂无发送任务","muted"));body.append(actions);
const notes=section("备注");const input=node("textarea");input.value=j.note;input.rows=3;input.style.width="100%";const save=node("button","保存备注","secondary");save.onclick=()=>task(save,async()=>{await api(`/api/jobs/${id}/note`,{note:input.value});await refresh();});notes.append(input,save);body.append(notes);
if(j.status==="需你处理"&&!detail.manual_resume_ready){const retry=node("button","重新生成简历","secondary");retry.onclick=()=>task(retry,async()=>{await api(`/api/jobs/${id}/retry-resume`,{});await refresh();await showDetail(id);});const resume=node("button","我已处理，恢复监听","secondary");resume.onclick=()=>task(resume,async()=>{await api(`/api/jobs/${id}/resume-automation`,{});await refresh();await showDetail(id);});body.append(retry,resume);}
body.append(section("岗位 JD",j.jd));if(!$("#detail").open)$("#detail").showModal();}
function saveFile(content,name,type){const url=URL.createObjectURL(new Blob([content],{type})),a=node("a");a.href=url;a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);}
$("#search").addEventListener("input",render);document.querySelectorAll(".tab").forEach(b=>b.onclick=()=>{view=b.dataset.view;document.querySelectorAll(".tab").forEach(x=>x.classList.toggle("active",x===b));render();});document.querySelectorAll("[data-close]").forEach(b=>b.onclick=()=>document.getElementById(b.dataset.close).close());
$("#refresh").onclick=e=>task(e.currentTarget,refresh);$("#control").onclick=e=>task(e.currentTarget,async()=>{await api("/api/control",{paused:!paused});await refresh();});
$("#pair").onclick=e=>task(e.currentTarget,async()=>{await navigator.clipboard.writeText(token);notice("本地连接码已复制，请粘贴到浏览器扩展。连接码仅用于本机服务配对。");});
$("#open-targeting").onclick=()=>{
 const f=$("#targeting-form");
 for(const k of ["enabled","nationwide","prefer_remote"])f.elements[k].checked=!!targeting[k];
 for(const k of ["daily_limit","related_limit","min_score","weekly_days","internship_months"])f.elements[k].value=targeting[k]??"";
 f.elements.cities.value=(targeting.cities||[]).join("、");$("#targeting").showModal();
};
$("#targeting-form").onsubmit=e=>{
 e.preventDefault();const f=e.currentTarget;
 task(e.submitter,async()=>{
  const data={cities:f.elements.cities.value.split(/[,，、\s]+/).filter(Boolean)};
  for(const k of ["enabled","nationwide","prefer_remote"])data[k]=f.elements[k].checked;
  for(const k of ["daily_limit","related_limit","min_score"])data[k]=Number(f.elements[k].value);
  for(const k of ["weekly_days","internship_months"])data[k]=f.elements[k].value?Number(f.elements[k].value):null;
  await api("/api/targeting",data);$("#targeting").close();await refresh();notice("筛选设置已保存；自动发送开关仍由扩展弹窗控制。");
 });
};
$("#open-model").onclick=e=>task(e.currentTarget,async()=>{if(demo){notice("演示模式不需要模型 Key。运行“启动助手.command”后可配置正式模型。");return;}const config=await api("/api/model");const f=$("#model-form");f.elements.base_url.value=config.base_url;f.elements.model.value=config.model;f.elements.api_key.value="";$("#model").showModal();});
$("#model-form").onsubmit=e=>{e.preventDefault();task(e.submitter,async()=>{const f=e.currentTarget;await api("/api/model",{base_url:f.elements.base_url.value,model:f.elements.model.value,api_key:f.elements.api_key.value});f.elements.api_key.value="";$("#model").close();await refresh();notice("模型配置已保存。Key 仅保存在本机 .env。");});};
$("#open-setup").onclick=()=>{const f=$("#profile-form");for(const k of ["name","headline","contact","facts"])f.elements[k].value=profile[k]||"";$("#blocks").value=(profile.blocks||[]).map(b=>b.section+" | "+b.text.replaceAll("\n","\\n")).join("\n");const summary=$("#source-summary");summary.replaceChildren();for(const source of profile.project_sources||[]){const p=node("p",source.title+" · ");const a=node("a","查看项目来源 ↗");a.href=source.url;a.target="_blank";a.rel="noopener";p.append(a,node("small","（公开教程背景，个人经历以简历为准）"));summary.append(p);}$("#setup").showModal();};
$("#profile-form").onsubmit=e=>{e.preventDefault();task(e.submitter,async()=>{const f=e.currentTarget;const previous=profile.blocks||[];const blocks=$("#blocks").value.split("\n").filter(l=>l.trim()).map((line,i)=>{const pos=line.indexOf("|");if(pos<0)throw Error("每行简历段落请使用“栏目 | 内容”格式");const section=line.slice(0,pos).trim(),text=line.slice(pos+1).trim().replaceAll("\\n","\n");return{...previous[i],id:previous[i]?.id||"block_"+(i+1),section,text,editable:previous[i]?.editable??!(/教育|基本信息|联系方式/.test(section))};});const data={...profile,blocks};for(const k of ["name","headline","contact","facts"])data[k]=f.elements[k].value.trim();await api("/api/profile",data);profile=data;$("#setup").close();await refresh();});};
$("#seed").onclick=e=>task(e.currentTarget,async()=>{await api("/api/demo/seed",{});await refresh();});$("#export").onclick=e=>task(e.currentTarget,async()=>{saveFile(JSON.stringify(await api("/api/export"),null,2),"投递记录备份.json","application/json");});
(async()=>{try{const bootstrap=await(await fetch("/bootstrap")).json();token=bootstrap.token;demo=bootstrap.demo;$("#demo-bar").hidden=!demo;profile=await api("/api/profile");await refresh();setInterval(()=>{if(!document.hidden)refresh().catch(()=>notice("本地服务已断开，请重新启动助手"));},5000);}catch(e){notice(e.message);}})();
