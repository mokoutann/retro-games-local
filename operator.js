"use strict";
const $=id=>document.getElementById(id);
const fmt=new Intl.NumberFormat("zh-CN");
const names=fetch("/SoloActivityNames.json").then(r=>r.json()).catch(()=>({}));
let target,revision=0;
function choices(node,rows){
  const key=JSON.stringify(rows);if(node.dataset.key===key)return;
  const prev=node.value;node.replaceChildren(...rows.map(([v,n])=>new Option(n,v)));
  if(rows.some(([v])=>v===prev))node.value=prev;node.dataset.key=key;
}
const bossNames={lvl_36_to_40_outpost_bosses:"基地 · 36–40 级",lvl_41_to_50_outpost_bosses:"基地 · 41–50 级",lvl_45_world_bosses:"世界地图 · 45–50 级",rndenc_AncientRuins:"古代遗迹 · 第一组",rndenc_AncientRuins2:"古代遗迹 · 第二组",rndenc_AncientRuins3:"古代遗迹 · 第三组"};
async function refresh(){
  const rev=++revision,id=$("player").value;
  const res=await fetch("/local/roster"+(id?"?player="+encodeURIComponent(id):""));if(!res.ok)throw Error("获取玩家失败");
  const view=await res.json(),n=await names;if(rev!==revision)return;
  target=view.selected;const s=target.state;
  choices($("player"),view.players.map(p=>[p.id,p.name+(p.home?"（房主）":"")+" · "+p.id]));$("player").value=target.id;
  $("balance").textContent="等级 "+s.player.level+"　能量球 "+fmt.format(s.wallet.nanopods)+"　金币 "+fmt.format(s.wallet.money)+"　部队 "+s.units;
  $("publish").href="/local/?publishFor="+target.id;
  choices($("field"),[["nano","能量球"],["gold","金币"],...s.resources.map(k=>[k,(s.labels[k]||k)+" · "+(target.inventory[k]||0)])]);
  choices($("unit"),Object.entries(s.unitNames).map(([k,v])=>[k,(n[k]||v)+" · "+(target.army[k]||0)]));
  choices($("table"),target.bossTables.map(k=>[k,bossNames[k]||k]));
  const history=$("history");
  history.replaceChildren(...target.history.slice().reverse().map(x=>{
    const row=document.createElement("div");row.className="line";
    row.textContent=new Date(x.stamp).toLocaleString()+" · "+x.message;
    return row;
  }));
  if(!history.childElementCount)history.textContent="暂无记录";
}
async function perform(data){
  const payload={player:target.id,...data},key="op:"+JSON.stringify(payload);
  const requestId=sessionStorage.getItem(key)||crypto.randomUUID();sessionStorage.setItem(key,requestId);
  try{const r=await fetch("/local/admin",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({...payload,requestId})});
    const b=await r.json();sessionStorage.removeItem(key);if(!r.ok)throw Error(b.error);$("notice").textContent=b.receipt.message;await refresh();
  }catch(e){$("notice").textContent=e.message;}
}
$("player").onchange=()=>refresh().catch(e=>$("notice").textContent=e.message);
for(const [id,fields] of Object.entries({wallet:()=>({action:"adjust",field:$("field").value}),army:()=>({action:"unit",unit:$("unit").value}),boss:()=>({action:"boss",table:$("table").value})})){
  $(id).onsubmit=async e=>{e.preventDefault();if(!target||target.id!==$("player").value)return;const f=e.currentTarget,b=f.querySelector("button");b.disabled=true;
    try{await perform({...fields(),...(f.elements.delta?{delta:Number(f.elements.delta.value)}:{})});}finally{b.disabled=false;}};
}
function load(){refresh().catch(e=>$("notice").textContent=e.message);}load();setInterval(load,8000);
