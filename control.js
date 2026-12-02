"use strict";
const $ = id => document.getElementById(id);
let state;
let publishFor=new URLSearchParams(location.search).get("publishFor") || "all";
let refreshSequence=0;
const activityNames=fetch("/SoloActivityNames.json").then(r=>r.ok?r.json():{}).catch(()=>({}));
const fmt = n => Number(n).toLocaleString("zh-CN");
const date = n => new Date(n).toLocaleString("zh-CN", {hour12:false});
function el(tag, text, cls) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (cls) node.className = cls;
  return node;
}
function choices(select, rows) {
  const key = JSON.stringify(rows);
  if (select.dataset.key === key) return;
  const previous = select.value;
  select.replaceChildren(...rows.map(([value, label]) => new Option(label, value)));
  if (rows.some(row => row[0] === previous)) select.value = previous;
  select.dataset.key = key;
}
function renderTemplates() {
  const f = $("publish").elements;
  const items = {vault:["secretVault1"],minigvg:state.guildCompetitions,boss:state.bosses,invasion:state.invasionTables,infected:state.invasions,tag:state.stockTags,multiplier:Object.keys(state.offers)}[f.kind.value];
  const rewards=$("publish").querySelector(":scope > fieldset");
  rewards.hidden=rewards.disabled=["tag","multiplier","minigvg","vault"].includes(f.kind.value);
  choices(f.template, items.map(k => [k, f.kind.value==="multiplier"?Object.entries(state.offers[k].effects).map(([n,x])=>n.toUpperCase()+" × "+x/100).join(" / "):state.labels[k]||k]));
  $("rankChoice").hidden=f.rankConfig.disabled=!["infected","invasion"].includes(f.kind.value);
  choices(f.rankConfig,[["","按入侵阵营匹配"],...state.invasionCompetitions.map(k=>[k,"第 "+k.replace("invasionEvent","")+" 期"])]);
  const selected=f.kind.value+"/"+f.template.value;
  if ($("tierEditor").dataset.selected===selected)return;
  $("tierEditor").dataset.selected=selected;
  f.name.value=f.template.selectedOptions[0]?.textContent||"";
  const isBoss=f.kind.value==="boss";
  $("bossArt").hidden=f.background.disabled=!isBoss;
  $("bossRewards").hidden=!isBoss;
  $("tierEditor").replaceChildren();
  if(!isBoss)return;
  const backgrounds=state.bossBackgrounds;
  const defaultKey=state.bossDefaultBackgrounds[f.template.value];
  choices(f.background,[["","随模板 · "+backgrounds[defaultKey].name],...Object.entries(backgrounds).map(([k,v])=>[k,v.name])]);
  f.background.value="";
  previewBackground();
  for(const [i,tier] of state.bossTiers[f.template.value].entries()){
    const box=el("fieldset"), reward=tier.rewards, amount=reward.amount||{};
    box.append(el("legend","第 "+(i+1)+" 阶段"));
    const row=el("div",undefined,"pair");box.append(row);
    const fields=new Map();
    function input(key,label,value,original=value){
      const field=el("label",label), n=el("input");
      n.type="number";n.min=key==="points"?"1":"0";n.max="100000000";n.required=true;
      n.value=value;n.dataset.original=original;n.dataset.tier=i;n.dataset.reward=key;
      fields.set(key,n);
      field.append(n);row.append(field);
      if(key.includes(":")){
        const remove=el("button","移除");remove.type="button";remove.className="subtle";
        remove.onclick=()=>{n.value=0;field.hidden=true;};field.append(remove);
      }
    }
    input("points","本阶段所需积分",tier.points);
    for(const [id,n] of Object.entries(amount.resources||{}))input("resource:"+id,state.labels[id]||id,n);
    for(const [id,n] of Object.entries(reward.units||{}))input("unit:"+id,state.unitNames[id]||id,n);
    input("money","金币",amount.money||0);input("currency","能量球",amount.currency||0);input("xp","经验",reward.XP||0);
    const kind=el("select"), pick=el("select"), add=el("button","添加奖励");
    choices(kind,[["unit","单位"],["resource","资源"]]);
    kind.setAttribute("aria-label","添加奖励类型");pick.setAttribute("aria-label","奖励项目");
    function options(){
      const list=kind.value==="unit"?Object.entries(state.unitNames):state.resources.map(k=>[k,state.labels[k]||k]);
      choices(pick,list.slice().sort((a,b)=>a[1].localeCompare(b[1],"zh-CN")));
    }
    options();kind.onchange=options;add.type="button";add.className="subtle";
    add.onclick=()=>{
      const key=kind.value+":"+pick.value;
      if(!fields.has(key))input(key,pick.selectedOptions[0].textContent,1,0);
      const n=fields.get(key);n.parentElement.hidden=false;
      if(Number(n.value)===0)n.value=1;
      n.focus();
    };
    box.append(kind,pick,add);
    $("tierEditor").append(box);
  }
}
function previewBackground(){
  const f=$("publish").elements;
  const key=f.background.value || state.bossDefaultBackgrounds[f.template.value];
  $("bossPreview").src="/"+encodeURIComponent(state.bossBackgrounds[key].file);
}
function renderListingTemplate(){
  const f=$("listing").elements,kind=f.kind.value, presets=state.shopTemplates[kind];
  choices(f.shopTemplate,Object.entries(presets).map(([k,v])=>[k,v.name]));
  const key=kind+"/"+f.shopTemplate.value;
  if($("listing").dataset.preset===key)return;
  $("listing").dataset.preset=key;
  const preset=presets[f.shopTemplate.value];
  const values={name:preset.name,money:0,currency:0,xp:0,price:0,original:0,limit:1,minLevel:1,maxLevel:""};
  for(const [name,fallback] of Object.entries(values))f[name].value=preset[name]??fallback;
  $("originalPrice").hidden=kind!=="sale";
  const editor=$("bundleRewards");
  editor.replaceChildren();
  for(const [field,label,initial,options,maximum] of [
    ["resources","资源",preset.resources || (preset.resource?{[preset.resource]:preset.quantity}:{}),state.resources.map(k=>[k,state.labels[k]||k]),10000000],
    ["units","单位",preset.units || (preset.unit?{[preset.unit]:preset.unitCount||1}:{}),Object.entries(state.unitNames),1000]
  ]){
    const section=el("fieldset"),rows=el("div"),picker=el("select"),add=el("button","添加"+label);
    section.append(el("legend",label),rows,picker,add);editor.append(section);
    picker.setAttribute("aria-label","选择"+label);add.type="button";
    choices(picker,options.sort((a,b)=>a[1].localeCompare(b[1],"zh-CN")));
    const names=new Map(options),inputs=new Map();
    function append(key,quantity){
      if(inputs.has(key)){inputs.get(key).focus();return;}
      const row=el("div",undefined,"row"),caption=el("label",names.get(key)||key),input=el("input"),remove=el("button","移除");
      input.type="number";input.required=true;input.min=1;input.max=maximum;input.value=quantity;
      input.dataset.bundle=field;input.dataset.key=key;remove.type="button";remove.className="subtle";
      remove.onclick=()=>{row.remove();inputs.delete(key);};
      caption.append(input);row.append(caption,remove);rows.append(row);inputs.set(key,input);
    }
    for(const [key,quantity] of Object.entries(initial))append(key,quantity);
    add.onclick=()=>append(picker.value,1);
  }
}
function price(cost, empty="免费") {
  return [cost.currency && fmt(cost.currency)+" 纳米舱", cost.money && fmt(cost.money)+" 金币",
    ...Object.entries(cost.resources || {}).filter(([,v])=>v).map(([k,v])=>fmt(v)+" "+(state.labels[k]||k))].filter(Boolean).join(" + ") || empty;
}
function boostInfo() {
  const item=state.offers[$("boost").elements.offer.value];
  $("boostCost").textContent=item ? price(item.cost)+" · "+item.seconds/60+" 分钟" : "";
}
function render() {
  const a=state.account,locked=a.registered&&!a.signedIn;
  $("accountInfo").textContent=a.signedIn?"已登录 · "+a.name:a.gameLogin?"双击「开始游戏」，用注册时的账号在原版游戏中登录。登录后即可使用本机指挥部。":a.registered?"登录后可以继续原来的战役。":"绑定当前游客存档后，等级、基地和部队会随本机账号保留。";
  $("credentials").hidden=a.signedIn||a.gameLogin;
  $("signOut").hidden=!a.signedIn;
  $("signIn").textContent=a.registered?"登录":"绑定当前存档";
  $("credentials").elements.password.autocomplete=a.registered?"current-password":"new-password";
  document.querySelectorAll("nav [data-tab]").forEach(b=>b.disabled=locked&&b.dataset.tab!=="account");
  if(locked){
    $("stats").replaceChildren();
    document.querySelector('[data-tab="account"]').click();
    return;
  }
  $("stats").replaceChildren(...[["等级",state.player.level],["金币",fmt(state.wallet.money)],["纳米舱",fmt(state.wallet.nanopods)],["部队",fmt(state.units)]].map(([k,v])=>{
    const span=el("span",k+" "); span.append(el("strong",String(v))); return span;
  }));
  const players=state.publishTargets || [];
  choices($("audience"),players.length ?
    [["all","全服玩家"],...players.map(p=>[p.id,p.name+(p.home?"（房主）":"")])] : [["all","本机存档"]]);
  $("audience").value=publishFor;
  const calendar=state.calendar || state;
  const audience=state.calendarAudience;
  const globalCalendar=audience==="all";
  renderTemplates();
  choices($("publish").elements.resource,[["","无"],...state.resources.map(k=>[k,state.labels[k]||k])]);
  renderListingTemplate();
  const labels={gift:"礼包",unit:"限时单位",sale:"促销"};
  function listingCard(v,admin){
    const box=el("div",undefined,"item");
    const global=admin&&globalCalendar;
    const status=v.closed||v.end<=state.localTime?"已结束":v.start>state.localTime?"已排期":global?"进行中":v.eligible===false?"等级不符":v.available?"进行中":"已售罄";
    const quota=v.limit===0?"不限购":"每个存档限领 "+v.limit+" 次";
    const eligibility=v.maxLevel>=1000?v.minLevel+" 级起":v.minLevel+"–"+v.maxLevel+" 级";
    box.append(el("div",(admin?(v.publicationId?"全服 · ":"个人 · "):"")+status+" · "+labels[v.kind],"tag"),el("h3",v.name),el("small",v.contents),
      el("small",date(v.start)+" — "+date(v.end)),
      el("p",(v.kind==="sale"?"原价 "+v.original+" → ":"")+(v.price?v.price+" 能量球":"免费")+" · "+quota+(global?"":" · 已领 "+v.bought+" 次")));
    if((v.minLevel||1)>1 || (v.maxLevel||1000)<1000)box.append(el("small",eligibility));
    if(admin ? !v.closed&&v.end>state.localTime : v.available){
      const b=el("button",admin?"结束商品活动":v.price?"购买":"领取",admin?"subtle":"");
      b.onclick=async()=>{b.disabled=true;try{await (admin?closeEvent(v,audience):send({action:"buyListing",id:v.id}));}catch(e){notice(e.message);}finally{b.disabled=false;}};
      box.append(b);
    }
    return box;
  }
  $("listingDates").replaceChildren(...calendar.listings.map(v=>listingCard(v,true)));
  const available=state.listings.filter(v=>v.active&&v.eligible!==false);
  $("storeListings").replaceChildren(...(available.length?available.map(v=>listingCard(v,false)):[el("p","暂无限时商品。","hint")]));
  choices($("gold").elements.offer,Object.entries(state.gold).map(([k,v])=>[k,price(v.cost)+" → "+fmt(v.rewards.amount.money)+" 金币"]));
  choices($("boost").elements.offer,Object.entries(state.offers).map(([k,v])=>[k,Object.entries(v.effects).map(([n,x])=>n.toUpperCase()+" ×"+x/100).join(" / ")+" · "+v.seconds/60+" 分钟 · "+price(v.cost)]));
  boostInfo();
  $("activeBoost").replaceChildren(...state.boosts.map(v=>el("p",Object.entries(v.multipliers).map(([k,n])=>k.toUpperCase()+" ×"+n/100).join(" / ")+" · 至 "+date(v.expiresAt),"tag")));
  const list=calendar.events.map(e=>{
    const box=el("div",undefined,"item"), when=e.active?"进行中":(!e.closed&&e.start>state.localTime?"已排期":"已结束");
    box.append(el("div",(e.publicationId?"全服 · ":"个人 · ")+when+" · "+({vault:"秘密金库",minigvg:"异步公会战",boss:"Boss Strike",infected:"感染者入侵",invasion:"入侵遭遇",tag:"原版限时内容",multiplier:"战斗奖励加成"}[e.kind]),"tag"),el("h3",e.name),
      el("small",date(e.start)+" — "+date(e.end)));
    if(e.kind==="tag")box.append(el("small",(state.labels[e.template]||e.template)+" · "+e.template));
    else if(e.kind==="vault")box.append(el("small","10 级起按等级开放奖池"));
    else if(e.kind==="minigvg")box.append(el("small","跨公会异步对战计分，活动结束后可在游戏内领奖"));
    else if(e.kind==="multiplier")box.append(el("small",Object.entries(state.offers[e.template].effects).map(([k,n])=>k.toUpperCase()+" × "+n/100).join(" / ")));
    else {
      if(!globalCalendar)box.append(el("small","胜利 "+e.wins+" 场 · 积分 "+e.points));
      box.append(el("small","胜利追加 "+price(e.rewards.amount,"无额外物资")+" · "+fmt(e.rewards.XP)+" XP"));
    }
    if (e.target) box.append(el("small","T"+e.stage+" · 累计达到 "+fmt(e.target)+" 积分"));
    for (const tier of (!audience||players.some(p=>p.id===audience&&p.home))?e.claimable||[]:[]) {
      const b=el("button","领取第 "+(tier+1)+" 阶段奖励");
      b.onclick=()=>send({action:"claim",id:e.id,tier}).catch(err=>notice(err.message));
      box.append(b);
    }
    if (when!=="已结束") {const b=el("button","结束活动","subtle"); b.onclick=()=>closeEvent(e,audience).catch(e=>notice(e.message)); box.append(b);}
    return box;
  });
  $("calendar").replaceChildren(...(list.length||calendar.listings.length?list:[el("p","目前没有已发布的活动。","hint")]));
  const feed=$("messages"), last=state.messages.at(-1)?.id || 0;
  if (feed.dataset.last!==String(last)) {
    feed.replaceChildren(...state.messages.map(m=>{const v=el("div",undefined,"message");v.append(el("small",m.username+" · "+date(m.timestamp)),el("p",m.message));return v;}));
    if (!last) feed.append(el("p","本机聊天记录为空。","hint"));
    feed.dataset.last=String(last);feed.scrollTop=feed.scrollHeight;
  }
}
async function refresh() {
  const sequence=++refreshSequence;
  const res=await fetch("/local/state?publishFor="+encodeURIComponent(publishFor),{cache:"no-store"});
  if(!res.ok)throw Error(res.status===404?"所选玩家不存在":"本机服务暂不可用");
  const updated=await res.json();
  if(sequence!==refreshSequence)return;
  state=updated;
  const names=await activityNames;
  state.labels={...state.labels,...names};
  if(state.unitNames)for(const k of Object.keys(state.unitNames))state.unitNames[k]=names[k]||state.unitNames[k];
  render(); $("status").textContent="●  本机服务在线";
}
let noticeTimer;
function notice(t) {clearTimeout(noticeTimer);$("notice").textContent=t;noticeTimer=setTimeout(()=>$("notice").textContent="",6000);}
function closeEvent(row,audience){
  if(!audience)return send({action:"close",id:row.id});
  return send({action:"close",id:row.id,player:audience},true);
}
async function send(payload,admin=false) {
  if(payload.action==="publish"&&state.publishTargets){
    payload={action:"publish",player:publishFor,event:payload};
    admin=true;
  }
  const key="bn.pending."+JSON.stringify(payload);
  const requestId=sessionStorage.getItem(key) || crypto.randomUUID();
  sessionStorage.setItem(key,requestId);
  const res=await fetch(admin?"/local/admin":"/local/action",{method:"POST",headers:{"Content-Type":"application/json"},
    body:JSON.stringify({...payload,requestId})});
  const body=await res.json();
  if (!res.ok) {sessionStorage.removeItem(key); throw Error(body.error || "操作失败");}
  sessionStorage.removeItem(key);
  await refresh();notice("已保存到本机");
}
document.querySelectorAll("[data-tab]").forEach(b=>b.onclick=()=>{
  document.querySelectorAll(".tab").forEach(s=>s.hidden=s.id!==b.dataset.tab);
  document.querySelectorAll("[data-tab]").forEach(n=>n.setAttribute("aria-selected",n===b));
});
$("publish").elements.kind.onchange=renderTemplates;
$("publish").elements.template.onchange=renderTemplates;
$("publish").elements.background.onchange=previewBackground;
$("listing").elements.kind.onchange=renderListingTemplate;
$("listing").elements.shopTemplate.onchange=renderListingTemplate;
async function accountAction(action,fields={}){
  const res=await fetch("/local/account",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({action,...fields})});
  const body=await res.json();if(!res.ok)throw Error(body.error);
  $("credentials").reset();await refresh();notice(action==="logout"?"已退出":"已登录本机存档");
}
$("credentials").onsubmit=async e=>{
  e.preventDefault();const f=e.currentTarget;
  try{await accountAction(state.account.registered?"login":"register",{name:f.elements.name.value,password:f.elements.password.value});}catch(e){notice(e.message);}
};
$("signOut").onclick=()=>accountAction("logout").catch(e=>notice(e.message));
if(location.hash==="#account")document.querySelector('[data-tab="account"]').click();
$("boost").elements.offer.onchange=boostInfo;
for (const [id,action] of Object.entries({publish:"publish",listing:"publish",pods:"nanopods",gold:"gold",boost:"boost",chat:"chat"})) {
  $(id).onsubmit=async e=>{
    e.preventDefault();
    const form=e.currentTarget, button=e.submitter || form.querySelector('button[type="submit"],button:not([type])');
    if(form.dataset.submitting)return;
    const values=Object.fromEntries(new FormData(form));
    for (const input of form.querySelectorAll("input[type=number][name]")) values[input.name]=Number(input.value);
    if(id==="listing"){
      values.resources={};values.units={};values.unit="";values.resource="";
      values.maxLevel=Number(form.elements.maxLevel.value)||1000;
      for(const input of $("bundleRewards").querySelectorAll("[data-bundle]")){
        values[input.dataset.bundle][input.dataset.key]=Number(input.value);
      }
    }
    if(id==="publish"&&values.kind==="boss"){
      const overrides={};
      for(const n of $("tierEditor").querySelectorAll("input[data-tier]")){
        if(Number(n.value)!==Number(n.dataset.original))(overrides[n.dataset.tier]??={})[n.dataset.reward]=Number(n.value);
      }
      if(Object.keys(overrides).length)values.tierOverrides=overrides;
    }
    if (id==="publish"||id==="listing") {if (values.start) values.start=new Date(values.start).getTime(); else delete values.start;}
    form.dataset.submitting="1";button.disabled=true;
    try {await send({action,...values}); if(id==="chat")form.reset();}
    catch(error){notice(error.message);} finally{button.disabled=false;delete form.dataset.submitting;}
  };
}
$("audience").onchange=async()=>{
  const next=$("audience").value, old=publishFor;
  publishFor=next;
  const events=$("events");events.inert=true;
  try{
    await refresh();
    const url=new URL(location.href);
    if(next==="all")url.searchParams.delete("publishFor");else url.searchParams.set("publishFor",next);
    history.replaceState(null,"",url);
  }catch(error){publishFor=old;$("audience").value=old;notice(error.message);}
  finally{events.inert=false;}
};
function poll(){return refresh().catch(()=>{$("status").textContent="本机服务离线";});}
poll();setInterval(poll,5000);
