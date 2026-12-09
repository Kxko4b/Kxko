(() => {
const tokenKey="kxko.phoneControl.token";
const pairing=document.getElementById("pairing"),dashboard=document.getElementById("dashboard"),tokenInput=document.getElementById("token"),pairError=document.getElementById("pair-error"),connection=document.getElementById("connection"),toast=document.getElementById("toast");
let token=localStorage.getItem(tokenKey)||"",refreshTimer=null;
function notify(message){toast.textContent=message;toast.classList.add("show");window.setTimeout(()=>toast.classList.remove("show"),2200)}
async function api(path,options={}) {
 const response=await fetch(path,{...options,headers:{"Authorization":"Bearer "+token,"Content-Type":"application/json",...(options.headers||{})},cache:"no-store"});
 const data=await response.json().catch(()=>({}));if(!response.ok)throw new Error(data.error||("HTTP "+response.status));return data;
}
async function connect(candidate){
 token=candidate.trim();const data=await api("/api/status");localStorage.setItem(tokenKey,token);pairing.hidden=true;dashboard.hidden=false;pairError.textContent="";
 connection.textContent="Connected";connection.className="pill online";renderStatus(data.status||{});
 await refresh();
 if(refreshTimer)window.clearInterval(refreshTimer);refreshTimer=window.setInterval(refresh,5000);
}
function renderStatus(status){
 const running=status.agent_running;document.getElementById("agent-state").textContent=running===true?"Running":running===false?"Stopped":"Status unavailable";
 const details=[];if(status.mode)details.push(status.mode+" mode");if(status.agent_pid)details.push("PID "+status.agent_pid);if(status.message)details.push(status.message);
 document.getElementById("agent-detail").textContent=details.join(" · ")||"The Kxko sync manager has not published detailed status yet.";
}
function renderActivity(items){
 const list=document.getElementById("activity-list");list.replaceChildren();
 if(!Array.isArray(items)||!items.length){const empty=document.createElement("p");empty.className="muted";empty.textContent="No activity recorded yet. Events will appear when Kxko's status or latest action changes.";list.append(empty);return;}
 for(const item of items.slice(0,30)){
  const row=document.createElement("article");row.className="activity-item";
  const top=document.createElement("div");top.className="activity-top";
  const state=document.createElement("span");state.className="activity-state";state.textContent=String(item.state||"unknown");
  const time=document.createElement("time");time.className="muted";time.textContent=item.time?new Date(item.time).toLocaleString(): "Recent";
  top.append(state,time);
  const summary=document.createElement("p");summary.textContent=String(item.summary||"Status changed");
  row.append(top,summary);if(item.mode){const mode=document.createElement("span");mode.className="muted";mode.textContent=item.mode+" mode";row.append(mode);}list.append(row);
 }
}
async function refresh(){try{const [data,activity]=await Promise.all([api("/api/status"),api("/api/activity")]);renderStatus(data.status||{});renderActivity(activity.items||[]);connection.textContent="Connected";connection.className="pill online";}catch(error){connection.textContent="Reconnecting";connection.className="pill offline";}}
document.getElementById("pair-form").addEventListener("submit",async event=>{event.preventDefault();pairError.textContent="";try{await connect(tokenInput.value);}catch(error){pairError.textContent=error.message;}});
document.querySelectorAll("[data-action]").forEach(button=>button.addEventListener("click",async()=>{
 button.disabled=true;try{const data=await api("/api/action",{method:"POST",body:JSON.stringify({action:button.dataset.action})});notify(data.message||"Command sent.");window.setTimeout(refresh,700);}catch(error){notify(error.message);}finally{button.disabled=false;}
}));
document.getElementById("disconnect").addEventListener("click",()=>{localStorage.removeItem(tokenKey);if(refreshTimer)window.clearInterval(refreshTimer);token="";dashboard.hidden=true;pairing.hidden=false;tokenInput.value="";connection.textContent="Offline";connection.className="pill offline";});
if(token)connect(token).catch(()=>{localStorage.removeItem(tokenKey);token="";pairing.hidden=false;dashboard.hidden=true;});
})();