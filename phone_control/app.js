(() => {
const tokenKey="kxko.phoneControl.token";
const pairing=document.getElementById("pairing"),dashboard=document.getElementById("dashboard"),tokenInput=document.getElementById("token"),pairError=document.getElementById("pair-error"),connection=document.getElementById("connection"),toast=document.getElementById("toast");
let token=localStorage.getItem(tokenKey)||"",refreshTimer=null,mediaTimer=null,lastMedia=null;
function notify(message){toast.textContent=message;toast.classList.add("show");window.setTimeout(()=>toast.classList.remove("show"),2200)}
async function api(path,options={}) {
 const response=await fetch(path,{...options,headers:{"Authorization":"Bearer "+token,"Content-Type":"application/json",...(options.headers||{})},cache:"no-store"});
 const data=await response.json().catch(()=>({}));if(!response.ok)throw new Error(data.error||("HTTP "+response.status));return data;
}
async function connect(candidate){
 token=candidate.trim();const data=await api("/api/status");localStorage.setItem(tokenKey,token);pairing.hidden=true;dashboard.hidden=false;pairError.textContent="";
 connection.textContent="Connected";connection.className="pill online";renderStatus(data.status||{});
 await refresh();
 if(refreshTimer)window.clearInterval(refreshTimer);refreshTimer=window.setInterval(refresh,1000);if(mediaTimer)window.clearInterval(mediaTimer);mediaTimer=window.setInterval(paintTimeline,1000);
}
function renderStatus(status){
 const running=status.agent_running;document.getElementById("agent-state").textContent=running===true?"Running":running===false?"Stopped":"Status unavailable";
 const details=[];if(status.mode)details.push(status.mode+" mode");if(status.agent_pid)details.push("PID "+status.agent_pid);if(status.message)details.push(status.message);
 document.getElementById("agent-detail").textContent=details.join(" · ")||"The Kxko sync manager has not published detailed status yet.";
}
function formatTime(seconds){if(!Number.isFinite(seconds)||seconds<0)return "0:00";const whole=Math.floor(seconds);return Math.floor(whole/60)+":"+String(whole%60).padStart(2,"0");}
function paintTimeline(){
 const progress=document.getElementById("media-progress");if(!lastMedia||!lastMedia.available){progress.style.width="0%";return;}
 let position=Number(lastMedia.position_seconds)||0;if(lastMedia.is_playing)position+=(Date.now()-lastMedia.receivedAt)/1000;
 const duration=Number(lastMedia.duration_seconds)||0;if(duration>0)position=Math.min(position,duration);
 document.getElementById("media-position").textContent=formatTime(position);
 document.getElementById("media-duration").textContent=formatTime(duration);
 progress.style.width=(duration>0?Math.min(100,position/duration*100):0)+"%";
}
function renderMedia(media){
 const title=document.getElementById("media-title"),artist=document.getElementById("media-artist"),album=document.getElementById("media-album"),message=document.getElementById("media-message");
 if(!media||!media.available){lastMedia=null;title.textContent="Nothing playing";artist.textContent="";album.textContent="";message.textContent=media?.message||"Amazon Music session not available.";paintTimeline();return;}
 lastMedia={...media,receivedAt:Date.now()};title.textContent=media.title||"Unknown track";artist.textContent=media.artist||"Unknown artist";album.textContent=media.album||"";
 message.textContent=media.is_playing?"Playing":(media.playback||"Not playing");paintTimeline();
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

function renderDiscord(items){
 const list=document.getElementById("discord-list");list.replaceChildren();
 if(!Array.isArray(items)||!items.length){const empty=document.createElement("p");empty.className="muted";empty.textContent="No Discord notifications captured yet. Make sure the Windows companion is running and permission is allowed.";list.append(empty);return;}
 for(const item of items.slice(0,40)){const row=document.createElement("article");row.className="activity-item";const top=document.createElement("div");top.className="activity-top";const title=document.createElement("strong");title.textContent=String(item.title||"Discord notification");const time=document.createElement("time");time.className="muted";time.textContent=item.created_at?new Date(item.created_at).toLocaleString():"Recent";top.append(title,time);row.append(top);if(item.body){const body=document.createElement("p");body.textContent=String(item.body);row.append(body);}list.append(row);}
}
async function refresh(){try{const [data,activity,media,repeat,discord]=await Promise.all([api("/api/status"),api("/api/activity"),api("/api/media"),api("/api/repeat"),api("/api/discord/notifications")]);renderStatus(data.status||{});renderActivity(activity.items||[]);renderMedia(media.media||{});const state=repeat.repeat||{};document.getElementById("repeat-status").textContent=state.message||"Repeat-five is idle.";renderDiscord(discord.items||[]);const lastSync=discord.last_sync?Date.parse(discord.last_sync):0;const bridgeOnline=Number.isFinite(lastSync)&&Date.now()-lastSync<10000;document.getElementById("discord-state").textContent=bridgeOnline?"Windows bridge connected": "Waiting for Windows bridge";connection.textContent="Connected";connection.className="pill online";}catch(error){connection.textContent="Reconnecting";connection.className="pill offline";}}
document.getElementById("pair-form").addEventListener("submit",async event=>{event.preventDefault();pairError.textContent="";try{await connect(tokenInput.value);}catch(error){pairError.textContent=error.message;}});
document.querySelectorAll("[data-action]").forEach(button=>button.addEventListener("click",async()=>{
 button.disabled=true;try{const data=await api("/api/action",{method:"POST",body:JSON.stringify({action:button.dataset.action})});notify(data.message||"Command sent.");window.setTimeout(refresh,700);}catch(error){notify(error.message);}finally{button.disabled=false;}
}));
document.getElementById("disconnect").addEventListener("click",()=>{localStorage.removeItem(tokenKey);if(refreshTimer)window.clearInterval(refreshTimer);if(mediaTimer)window.clearInterval(mediaTimer);token="";dashboard.hidden=true;pairing.hidden=false;tokenInput.value="";connection.textContent="Offline";connection.className="pill offline";});
if(token)connect(token).catch(()=>{localStorage.removeItem(tokenKey);token="";pairing.hidden=false;dashboard.hidden=true;});
})();