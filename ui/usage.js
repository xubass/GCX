"use strict";

// The two accounts are independent. Only compare windows of the same account.
function setupUsage(){
  const panel=$("usagePanel"), button=$("usageButton"), refresh=$("refreshUsage");
  let previous="", manualUntil=0;

  function period(row){
    if(row.minutes===10080)return t("Weekly");
    if(row.minutes%60===0 && row.minutes>0)return t("{n} hours",{n:row.minutes/60});
    if(row.minutes>0)return t("{n} minutes",{n:row.minutes});
    return row.period==="secondary"?t("Secondary limit"):t("Primary limit");
  }
  function clock(seconds, secondsVisible=false){
    const date=new Date(seconds*1000);
    const opts={hour:"2-digit",minute:"2-digit",hourCycle:"h23"};
    if(secondsVisible)opts.second="2-digit";
    if(date.toDateString()!==new Date().toDateString()){
      opts.month="short";opts.day="numeric";
    }
    return date.toLocaleString(language,opts);
  }
  function level(row){
    return row.remaining===0?"empty":row.remaining<=20?"low":"normal";
  }
  function windowRow(row){
    const block=el("div","usage-window"), caption=el("div","usage-caption");
    block.dataset.level=level(row);
    const reset=row.resetAt?t("Resets {time}",{time:clock(row.resetAt)}):row.resetLabel||"";
    caption.append(el("span","",period(row)),el("small","",reset),el("b","",row.remaining+"%"));
    const meter=el("progress");
    meter.max=100;
    meter.value=row.remaining;
    meter.setAttribute("aria-label",period(row));
    block.append(caption,meter);
    return block;
  }
  function hint(id,data,expired){
    if(expired)return t("Reset time passed. Refresh for the new limit.");
    if(data.status==="ok")return data.limited?t("Standard usage is restricted."):"";
    if(!data.status)return data.loading?t("Checking quota…"):t("Refresh to check quota.");
    if(id==="codex")return data.status==="missing"?t("Codex CLI was not found."):t("Check your Codex CLI sign-in and connection.");
    if(data.status==="offline")return t("Open Gemini Desktop to check your limits.");
    if(data.status==="closed"&&data.reason==="return-link")return t("GCX could not verify the link back to this chat. Expand the Gemini sidebar and try again.");
    if(data.status==="closed"&&data.reason==="settings-menu")return t("GCX could not identify Usage limits in Gemini settings. Close any other menu and try again.");
    if(data.status==="closed")return t("Gemini limit panel was not available.");
    if(data.status==="busy")return t("Another GCX operation is using Gemini.");
    if(data.status==="foreground")return t("Switch back to GCX so Gemini can be checked in the background.");
    if(data.status==="generating")return t("Gemini is still replying. Quota check paused.");
    if(data.status==="draft")return t("Gemini has an unsent draft or attachment. Quota check paused.");
    if(data.status==="temporary")return t("Quota checks are paused in temporary chat.");
    if(data.status==="deferred")return t("Waiting for Gemini to finish loading.");
    if(data.status==="restore")return t("GCX could not return to the original Gemini conversation. Check the Gemini window.");
    return t("Gemini did not expose a readable quota.");
  }
  function draw(){
    if(!s)return;
    const now=Date.now(), busy=Object.values(s.usage||{}).some(d=>d.loading);
    refresh.disabled=busy || now<manualUntil;
    refresh.classList.toggle("checking",busy);
    const key=JSON.stringify([s.usage,language,prefs.autoUsage,Math.floor(now/10000)]);
    if(key===previous)return;
    previous=key;
    const summary=$("usageSummary"), detail=$("usageDetails"), labels=[t("Remaining quota")];
    summary.replaceChildren();
    detail.replaceChildren();
    let warning=false;
    for(const [id,name] of [["gemini","Gemini"],["codex","Codex"]]){
      const data=s.usage?.[id]||{}, rows=data.windows||[];
      const windows=rows.filter(row=>!row.resetAt||row.resetAt*1000>now);
      const expired=windows.length!==rows.length;
      const cached=data.status!=="ok" || expired || now-data.updatedAt*1000>125000;
      const least=windows.reduce((a,b)=>!a||b.remaining<a.remaining?b:a,null);
      const item=el("span","usage-item",name);
      const value=least?least.remaining+"%":data.loading&&!data.status?"…":"—";
      const pct=el("b","",value);
      if(least){
        item.dataset.level=cached?"cached":level(least);
        if(cached)item.append(icon("clock"));
        if(!cached && least.remaining<=20)warning=true;
      }
      item.append(pct);
      summary.append(item);
      labels.push(name+" · "+(least?period(least)+" "+value+(cached?" · "+t("Last reading"):""):hint(id,data,expired)));

      const card=el("section","usage-account"), heading=el("div","usage-head");
      heading.append(el("strong","",name));
      if(data.updatedAt)heading.append(el("small","",t("Read at {time}",{time:clock(data.updatedAt,true)})));
      card.classList.toggle("cached",cached);
      card.append(heading,...windows.map(windowRow));
      const note=hint(id,data,expired);
      if(note)card.append(el("p","",note));
      detail.append(card);
    }
    button.title=labels.join("\n");
    button.setAttribute("aria-label",labels.join(" · "));
    button.classList.toggle("warning",warning);
    $("usageNote").textContent=prefs.autoUsage?t("Gemini every 15s · Codex every minute"):t("Automatic refresh is off.");
  }
  refresh.onclick=()=>{
    manualUntil=Date.now()+3000;
    refresh.disabled=true;
    post("refreshUsage");
    setTimeout(draw,3050);
  };
  panel.addEventListener("beforetoggle",e=>{if(e.newState==="open")draw()});
  setInterval(draw,10000);
  return draw;
}
