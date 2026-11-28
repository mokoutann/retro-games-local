"use strict";
const $=id=>document.getElementById(id);
let token=sessionStorage.getItem("bn.player")||"",state;
async function post(path,data={}){
  const r=await fetch("/v1/"+path,{method:"POST",headers:{"Content-Type":"application/json",...(token?{Authorization:"Bearer "+token}:{})},body:JSON.stringify(data)});
  const b=await r.json();if(!r.ok||b.error)throw Error(b.error||"请求失败");return b;
}
function row(text,button,action){
  const n=document.createElement("div");n.className="line";n.textContent=text;
  if(button){const b=document.createElement("button");b.className="alt";b.textContent=button;b.onclick=()=>send(action);n.append(b);}return n;
}
function feed(id,items){
  const n=$(id);const last=items.at(-1)?.id||0;if(n.dataset.last===String(last))return;n.dataset.last=String(last);
  n.replaceChildren(...items.map(m=>row(m.username+" · "+m.message)));n.scrollTop=n.scrollHeight;
}
async function refresh(){
  $("loginBox").hidden=!!token;$("lobby").hidden=$("logout").hidden=!token;if(!token)return;
  state=await post("state");const me=state.me,group=state.guild.playerGuild.guildInfo[0];
  $("identity").textContent=me.name+"　等级 "+me.level+"　能量球 "+me.nano;
  feed("world",state.world.messages);feed("guild",state.chat.messages);
  $("guildChat").hidden=$("leave").hidden=!group;$("create").hidden=!!group;
  $("membership").replaceChildren(row(group?group.name+" ["+group.tag+"] · "+group.memberCount+" 人":"尚未加入公会"));
  if(group){
    const roles = { Leader: "会长", ViceLeader: "副会长", Officer: "干事" };
    for(const m of group.members)$("membership").append(row(m.username+(roles[m.role]?" · "+roles[m.role]:"")));
    if(group.members.some(m=>m.playerId===me.id&&roles[m.role]))for(const req of group.joinRequests)
      $("membership").append(row(req.username+" 申请加入","批准",{action:"acceptRequestToJoinGuild",playerId:req.playerId}));
  }
  $("guilds").replaceChildren(...state.guilds.map(g=>row(g.name+" ["+g.tag+"]",!group?(g.isOpen?"加入":"申请"):null,{action:"tryJoinGuild",guildId:g.guildId})));
  $("players").replaceChildren(...state.players.filter(p=>p.id!==me.id).map(p=>row(p.name,"邀请对战",{action:"invitePlayerToPvP",otherPlayer:p.id})));
  $("results").replaceChildren(...state.results.map(r=>row((r.youWon?"胜":"负")+" · "+r.opponent.playerName)));
  if(state.currentMatch)$("results").prepend(row("进行中 · "+state.currentMatch.opponent,"认输并退出",{action:"forfeit",match:state.currentMatch.id}));
}
async function send(data){
  try{await post("action",data);$("notice").textContent="操作已完成";await refresh();return true;}catch(e){$("notice").textContent=e.message;return false;}
}
$("login").onsubmit=async e=>{e.preventDefault();const f=e.currentTarget;try{const b=await post("auth",{...Object.fromEntries(new FormData(f)),action:e.submitter?.value||"login"});token=b.token;sessionStorage.setItem("bn.player",token);f.reset();$("notice").textContent="";await refresh();}catch(err){$("notice").textContent=err.message;}};
$("logout").onclick=async()=>{try{await post("logout");}finally{sessionStorage.removeItem("bn.player");token="";await refresh();}};
$("create").onsubmit=e=>{e.preventDefault();const f=e.currentTarget;send({action:"createGuild",name:f.elements.name.value,tag:f.elements.tag.value,startOpen:f.elements.access.value==="open"});};
$("leave").onclick=()=>send({action:"leaveGuild"});
for(const f of document.querySelectorAll("[data-chat]"))f.onsubmit=async e=>{e.preventDefault();const field=f.elements.message;if(await send({action:"chat",room:f.dataset.chat,message:field.value}))field.value="";};
function poll(){refresh().catch(e=>{$("notice").textContent=e.message;if(token&&e.message.includes("登录")){token="";sessionStorage.removeItem("bn.player");refresh();}});}poll();setInterval(poll,4000);
