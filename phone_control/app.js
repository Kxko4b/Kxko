(() => {
const tokenKey="kxko.phoneControl.token";
const $=id=>document.getElementById(id);
let token=localStorage.getItem(tokenKey)||"",timers=[],media=null,lyricKey="",lines=[],currentLine=-1,busy=false;
const painted={};
function el(tag,className,text){const node=document.createElement(tag);if(className)node.className=className;if(text!==undefined)node.textContent=String(text);return node}
function notify(message){const toast=$("toast");toast.textContent=message;toast.classList.add("show");setTimeout(()=>toast.classList.remove("show"),2200)}
async function api(path,options={}){const response=await fetch(path,{...options,headers:{"Authorization":"Bearer "+token,"Content-Type":"application/json"},cache:"no-store"});const data=await response.json().catch(()=>({}));if(!response.ok){const error=new Error(data.message||data.error||("HTTP "+response.status));error.status=response.status;throw error}return data}
const full=$("fullscreen");full.textContent="⛶";
full.addEventListener("click",async()=>{try{if(document.fullscreenElement)await document.exitFullscreen();else await document.documentElement.requestFullscreen()}catch{notify("Use Add to Home screen for fullscreen mode.")}});
function setOnline(online){const pill=$("connection");pill.textContent=online?"Connected":"Reconnecting";pill.className="pill "+(online?"online":"offline")}
function renderStatus(status){$("agent-state").textContent=status.agent_running===true?"Running":status.agent_running===false?"Stopped":"Unavailable";$("agent-detail").textContent=[status.mode,status.message].filter(Boolean).join(" · ")||"No extra status yet."}
const formatTime=s=>Math.floor(s/60)+":"+String(Math.floor(s%60)).padStart(2,"0");
function position(){if(!media)return 0;let p=media.base+(media.is_playing?(performance.now()-media.anchor)/1000:0);const d=Number(media.duration_seconds)||0;return d?Math.min(p,d):p}
function paint(){const p=position(),d=Number(media?.duration_seconds)||0;$("media-position").textContent=formatTime(p);$("media-duration").textContent=d?formatTime(d):"—";$("media-progress").style.width=(d?p/d*100:0)+"%";
let index=-1;while(index+1<lines.length&&lines[index+1].time<=p+0.3)index++;
if(index!==currentLine){const box=$("lyrics");box.children[currentLine]?.classList.remove("current");currentLine=index;const line=box.children[index];if(line){line.classList.add("current");box.scrollTo({top:line.offsetTop-box.offsetTop-box.clientHeight/2+line.clientHeight/2,behavior:"smooth"})}}}
function showLyrics(texts){currentLine=-1;const box=$("lyrics");box.replaceChildren(...texts.map(text=>el("p","",text||"♪")));box.scrollTop=0}
async function loadLyrics(title,artist){const key=title+"|"+artist;if(key===lyricKey)return;lyricKey=key;lines=[];if(!title){showLyrics(["Lyrics appear here."]);return}showLyrics(["Searching lyrics…"]);
try{const query=new URLSearchParams({track_name:title,artist_name:artist});let response=await fetch("https://lrclib.net/api/get?"+query),found=response.ok?await response.json():null;
if(!found){response=await fetch("https://lrclib.net/api/search?"+query);if(!response.ok)throw new Error();const results=await response.json();found=results.find(r=>r.syncedLyrics)||results[0]}
if(key!==lyricKey)return;
if(found?.syncedLyrics){lines=found.syncedLyrics.split("\n").map(row=>{const m=row.match(/^\[(\d+):(\d+(?:\.\d+)?)\]\s*(.*)$/);return m&&{time:Number(m[1])*60+Number(m[2]),text:m[3]}}).filter(Boolean);showLyrics(lines.map(l=>l.text))}
else showLyrics([found?.plainLyrics||(found?.instrumental?"Instrumental":"No lyrics found for this song.")])}
catch{if(key===lyricKey){showLyrics(["Lyrics could not be loaded."]);setTimeout(()=>{if(key===lyricKey)lyricKey=""},15000)}}}
function renderMedia(next){const art=$("media-artwork"),ok=!!next?.available;
$("media-title").textContent=ok?next.title||"Unknown track":"Nothing playing";$("media-artist").textContent=ok?next.artist||"":"";$("media-album").textContent=ok?next.album||"":"";
$("media-message").textContent=ok?(next.is_playing?"Playing":next.playback||"Paused"):next?.message||"Unavailable";$("play-button").textContent=ok&&next.is_playing?"⏸":"▶";
if(ok&&next.artwork_data_uri){if(art.src!==next.artwork_data_uri)art.src=next.artwork_data_uri;art.hidden=false}else{art.removeAttribute("src");art.hidden=true}
if(!ok){media=null;loadLyrics("","");paint();return}
const key=[next.title,next.artist,next.updated_at,next.is_playing].join("|");
// Re-sync only when Windows reports something new, so seeking backwards works.
if(media&&media.key===key&&next.updated_at)media={...next,key,base:media.base,anchor:media.anchor};
else media={...next,key,base:Number(next.position_seconds)||0,anchor:performance.now()};
loadLyrics(next.title||"",next.artist||"");paint()}
// Redraw a list only when its data changed, so opened details stay open.
function changed(name,value){const json=JSON.stringify(value);if(painted[name]===json)return false;painted[name]=json;return true}
function clock(value){const t=Date.parse(value||"");return Number.isFinite(t)?new Date(t).toLocaleTimeString([],{hour:"2-digit",minute:"2-digit"}):"Recent"}
function renderList(id,rows,empty){$(id).replaceChildren(...(rows.length?rows:[el("p","muted",empty)]))}
function row(label,time,body,details){const item=el("article","activity-item"),top=el("div","activity-top");top.append(el("span","activity-state",label),el("time","",clock(time)));item.append(top);if(body)item.append(el("p","",body));if(details){const box=el("details","activity-details");box.append(el("summary","","Show command / arguments"),el("pre","",JSON.stringify(details,null,2)));item.append(box)}return item}
async function refresh(){if(busy)return;busy=true;const get=path=>api(path).catch(()=>null);
try{const [status,activity,music,repeat,discord]=await Promise.all(["/api/status","/api/activity","/api/media","/api/repeat","/api/discord/notifications"].map(get));
setOnline(!!status);if(status)renderStatus(status.status||{});
if(activity&&changed("activity",activity.items))renderList("activity-list",(activity.items||[]).slice(0,12).map(i=>row(String(i.tool_name||"Tool").replaceAll("_"," "),i.time,i.summary,i.details)),"Waiting for Kxko tool activity…");
if(music)renderMedia(music.media);else $("media-message").textContent="Media unavailable";
if(repeat)$("repeat-status").textContent=repeat.repeat?.message||"Repeat-five idle.";
if(discord){if(changed("discord",discord.items))renderList("discord-list",(discord.items||[]).slice(0,3).map(i=>row(i.title||"Discord",i.created_at,i.body)),"No notifications yet");$("discord-state").textContent=Date.now()-Date.parse(discord.last_sync||0)<10000?"Live":"Waiting"}}
finally{busy=false}}
async function connect(candidate){token=candidate.trim();const data=await api("/api/status");localStorage.setItem(tokenKey,token);$("pairing").hidden=true;$("dashboard").hidden=false;$("pair-error").textContent="";setOnline(true);renderStatus(data.status||{});timers.forEach(clearInterval);timers=[setInterval(refresh,1500),setInterval(paint,250)];await refresh()}
$("pair-form").addEventListener("submit",async event=>{event.preventDefault();$("pair-error").textContent="";try{await connect($("token").value)}catch(error){$("pair-error").textContent=error.message}});
document.querySelectorAll("[data-action]").forEach(button=>button.addEventListener("click",async()=>{button.disabled=true;try{const data=await api("/api/action",{method:"POST",body:JSON.stringify({action:button.dataset.action})});notify(data.message||"Command sent");setTimeout(refresh,700)}catch(error){notify(error.message)}finally{button.disabled=false}}));
// Forget the token only if the PC rejects it, not when the Wi-Fi drops.
function start(){connect(token).catch(error=>{if(error.status===401){localStorage.removeItem(tokenKey);token="";return}$("pair-error").textContent="PC not reachable. Retrying…";setTimeout(start,3000)})}
if(token)start();
})();
