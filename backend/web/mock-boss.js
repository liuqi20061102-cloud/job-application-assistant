"use strict";
let nextMessage=0,uploaded=null;
const chat=document.querySelector("[data-assistant-chat]");
function addMessage(direction,text){const e=document.createElement("div");e.className="message-item item-"+(direction==="hr"?"friend":"self");e.dataset.direction=direction;e.dataset.messageId="demo-message-"+(++nextMessage);const content=document.createElement("span");content.dataset.messageText="";content.textContent=text;e.append(content);chat.append(e);}
document.querySelector("[data-assistant-send]").onclick=()=>{const input=document.querySelector("#chat-input");if(input.textContent.trim()){addMessage("self",input.textContent.trim());input.textContent="";}};
document.querySelector("[data-assistant-upload]").onchange=e=>{uploaded=e.target.files[0];document.querySelector("[data-assistant-upload-name]").textContent=uploaded?.name||"";document.querySelector("[data-assistant-send-file]").disabled=!uploaded;};
document.querySelector("[data-assistant-send-file]").onclick=()=>{if(uploaded){addMessage("self","已发送附件："+uploaded.name);uploaded=null;document.querySelector("[data-assistant-upload-name]").textContent="";document.querySelector("[data-assistant-send-file]").disabled=true;}};
for(const[id,text]of [["hr-greeting","您好"],["hr-resume","请发一份简历"],["hr-question","明天下午能面试吗？"],["hr-reject","岗位已招满"]])document.getElementById(id).onclick=()=>addMessage("hr",text);
document.querySelector("#switch-hr").onclick=()=>{chat.dataset.hrId=chat.dataset.hrId==="demo-hr"?"another-hr":"demo-hr";document.querySelector("#mock-note").textContent="当前 HR："+chat.dataset.hrId;};
