(() => {
  "use strict";
  const profile = document.getElementById("profile");
  if (!profile) return;
  function node(tag,text) { const element=document.createElement(tag);if(text)element.textContent=text;return element; }
  const banner=node("aside");
  banner.id="retention-banner";
  const count=node("span");
  count.setAttribute("role","status");
  const link=node("a","提醒与回收站");
  link.href="/workspace/retention";
  const rememberProfile=()=>{
    if(!profile.value)return;
    sessionStorage.setItem("careeragent-active-profile",profile.value);
    sessionStorage.setItem("careeragent-retention-profile",profile.value);
  };
  link.addEventListener("click",rememberProfile);
  for(const navLink of document.querySelectorAll('.ca-nav a'))navLink.addEventListener("click",rememberProfile);
  if(location.pathname==="/workspace/retention")link.hidden=true;
  banner.append(count,link);
  const top=document.querySelector("body > header");
  if(top)top.after(banner);else document.body.prepend(banner);
  const popup=node("dialog");
  popup.id="retention-popup";popup.setAttribute("aria-labelledby","retention-popup-title");
  const title=node("h2","工作台提醒");title.id="retention-popup-title";
  const body=node("p"), error=node("p");
  error.setAttribute("role","status");
  const days=node("input");
  days.type="number";days.min="1";days.max="3650";days.value="7";days.style.width="5rem";
  const daysLabel=node("label","延后天数 ");
  daysLabel.append(days);
  const later=node("button","稍后提醒"),keep=node("button","保留任务"),close=node("button","关闭");
  for(const button of [later,keep,close])button.type="button";
  popup.append(title,body,daysLabel,later,keep,close,error);
  document.body.append(popup);
  let active=null,polling=false,quietUntil=0;
  async function api(path,values){
    const response=await fetch("/workspace/api/retention/"+path,{method:"POST",cache:"no-store",signal:AbortSignal.timeout(8000),
      headers:{"content-type":"application/json","x-careeragent-workspace":"local-workbench"},body:JSON.stringify(values)});
    const data=await response.json();
    if(!response.ok)throw Error(data.detail||"提醒暂时不可用。");
    return data;
  }
  async function control(action){
    if(!active||active.owner!==profile.value) return;
    const day=Number(days.value);
    if(action==="snooze"&&(!Number.isInteger(day)||day<1||day>3650)){error.textContent="请输入 1 至 3650 天。";return;}
    const {owner,id}=active;
    keep.disabled=later.disabled=true;
    try{
      await api("reminder",{profile_id:owner,reminder_id:id,action,days:action==="snooze"?day:null,
        operation_id:crypto.randomUUID().replaceAll("-","")});
      popup.close();refresh(false);
    }catch(problem){error.textContent=problem.message;}
    finally{keep.disabled=later.disabled=false;}
  }
  close.addEventListener("click",()=>popup.close());
  keep.addEventListener("click",()=>control("keep"));
  later.addEventListener("click",()=>control("snooze"));
  popup.addEventListener("close",()=>{active=null;});
  async function refresh(allowPopup=true){
    if(polling||document.hidden||!profile.value)return;
    polling=true;
    const owner=profile.value,canShow=allowPopup!==false&&Date.now()>=quietUntil&&!document.querySelector("dialog[open]");
    try{
      const data=await api("poll",{profile_id:owner,claim_popup:canShow});
      if(owner!==profile.value)return;
      count.textContent=data.count?"有 "+data.count+" 条待处理提醒":"";
      if(data.popup&&!document.hidden&&!document.querySelector("dialog[open]")){
        quietUntil=Date.now()+30000;
        active={owner,id:data.popup.id};
        body.textContent=(data.popup.kind==="study"?"学习任务已到计划时间：":"任务长期未更新：")+data.popup.title;
        days.value=String(data.repeat_days);error.textContent="";popup.showModal();
      }
      if(location.pathname==="/workspace/retention")document.dispatchEvent(new CustomEvent("retention-reminders",{detail:data}));
    }catch{
      count.textContent="提醒状态暂不可用";
    }finally{polling=false;}
  }
  profile.addEventListener("change",()=>{if(popup.open)popup.close();count.textContent="";setTimeout(refresh,500);});
  document.addEventListener("visibilitychange",refresh);
  document.addEventListener("retention-refresh",refresh);
  setTimeout(refresh,700);
  setInterval(refresh,25000);
})();
