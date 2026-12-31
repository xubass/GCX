"use strict";
// Reuse GCX's modal, focus handling and existing mode switch. A check never
// installs a component or submits a message to either provider.
const onboarding=(()=>{
  let welcome=false, dismissed=false, last="", timer=0, watching="", until=0;
  const visible=()=>modal.open && !!$("setupList");
  const linked=()=>chatMode?s.chatLinked:s.linked;

  function request(action,component=""){
    clearTimeout(timer);
    if(action==="login"||action==="install"){
      watching=component;
      until=Date.now()+5*60*1000;
    }
    post("setup",{action,component});
  }
  function finish(choice){
    clearTimeout(timer);
    watching="";
    if(!welcome)return;
    dismissed=true;
    localStorage.setItem("gcxSetupV1",choice);
    if(choice==="chat"&&!chatMode)selectTask(lastChat(),true);
    post("setup",{action:choice==="later"?"later":"enter"});
  }
  function leave(choice){
    closeModal(false);
    finish(choice);
    entry.focus({preventScroll:true});
  }
  function open(first){
    if(modal.open)closeModal();
    welcome=first;
    last="";
    const panel=el("section","setup-panel"),list=el("div","setup-list");
    list.id="setupList";
    const top=el("div","setup-top"),summary=el("div","setup-summary");
    summary.id="setupSummary";
    summary.setAttribute("role","status");
    const refresh=btn(t("Check again"),"setup-refresh",()=>request("check"),"refresh-cw");
    refresh.id="setupRefresh";
    top.append(summary,refresh);
    const note=el("div","setup-note");
    note.id="setupNote";
    if(first)panel.append(el("p","setup-intro",t("Gemini handles chat and planning. Add Codex and the task adapters to work on projects.")));
    panel.append(top,list,note);
    show(first?t("Welcome to GCX"):t("Environment check"),[panel],[],()=>finish("later"));
    panel.tabIndex=-1;
    panel.focus({preventScroll:true});
    if(!first)request("check");
    draw(first?s.setup:{action:"check",items:{},errors:{}});
  }
  function problem(code){
    switch(code){
      case "source": case "signature":return t("Could not verify the installer. Nothing was run.");
      case "download":return t("Download failed. Check the network and retry.");
      case "incomplete":return t("Finish setup in the installer, then check again.");
      case "install":return t("Installation failed or was cancelled. Check your network and permissions.");
      case "open":return t("Could not open sign-in. Open the app yourself and check again.");
      default:return t("Could not check this component. Try again.");
    }
  }
  function draw(data){
    const {items,errors,action,component}=data;
    const busy=!!action;
    const gemini=linked()?"connected":items.gemini;
    const canChat=["available","connected"].includes(gemini);
    const canWork=canChat&&items.codex==="ready"&&items.bridge==="ready";
    const missing=Object.keys(items).filter(k=>items[k]==="missing");
    const count=1+Number(canChat)+Number(items.codex==="ready")+Number(items.bridge==="ready");
    const focus=document.activeElement?.dataset.setup;
    const list=$("setupList"),foot=$("modalFoot");
    const refresh=$("setupRefresh");
    refresh.disabled=busy;
    refresh.querySelector("svg").classList.toggle("spin",action==="check");
    $("setupSummary").textContent=!items.gemini?t("Checking…"):
      canWork?t("All components ready"):t("{n} of 4 ready",{n:count});
    function button(label,cls,key,fn,glyph){
      const b=btn(label,cls,fn,glyph);
      b.dataset.setup=key;
      b.disabled=busy;
      return b;
    }
    function row(key,title,glyph,detail,ok,login){
      const r=el("div","setup-row"),text=el("div","setup-text");
      r.dataset.component=key;
      const active=component===key;
      const error=errors[key];
      const absent=items[key]==="missing";
      let state=ok?"ready":"attention";
      if(absent)detail=key==="bridge"?"cx · oil-delegate · "+t("Not installed"):t("Not installed");
      if(!items[key]&&key!=="runtime")detail=t("Checking…");
      if(error){detail=problem(error);state="failed"}
      if(active){
        detail=action==="install"?t("Installing…"):t("Opening sign-in…");
        state="busy";
      }
      r.dataset.state=state;
      text.append(el("strong","",title),el("span","",detail));
      const badge=el("span","setup-icon");
      badge.append(icon(glyph));
      r.append(badge,text);
      if(active)r.append(icon("loader-circle","spin"));
      else if(ok)r.append(icon("circle-check"));
      else if(absent)r.append(button(t("Install"),"secondary",key,()=>request("install",key)));
      else if(login&&items[key])r.append(button(login,"secondary",key,()=>request("login",key)));
      else if(items[key])r.append(icon("circle-alert"));
      return r;
    }
    const geminiText=gemini==="connected"?t("Connected"):gemini==="available"?t("Chat window detected"):
      gemini==="login"?t("Sign in with Google in Gemini Desktop."):
      gemini==="closed"?t("Installed. Open Gemini to check sign-in."):t("Keep one Gemini chat window open and sign in.");
    const codexText=items.codex==="ready"?t("Signed in · Work mode"):
      items.codex==="login"?t("Sign in to Codex to run project tasks."):t("Could not check Codex sign-in. Check the CLI and try again.");
    list.replaceChildren(
      row("runtime",t("GCX runtime"),"monitor","WebView2 · Python · Pillow",true),
      row("gemini",t("Gemini Desktop"),"sparkles",geminiText,canChat,t("Open Gemini")),
      row("codex","Codex CLI","terminal",codexText,items.codex==="ready",items.codex==="login"?t("Sign in"):""),
      row("bridge",t("Task adapters"),"workflow",items.bridge==="unknown"?
        t("Check the existing cx and oil-delegate scripts. GCX will keep your files."):
        "cx · oil-delegate",items.bridge==="ready")
    );
    const note=$("setupNote");
    note.textContent=errors[""]?problem(errors[""]):action==="install"?t("Follow any installer prompts. GCX will check again automatically."):
      missing.length?t("GCX installs only missing items from Google, the OpenAI CLI package and this GCX installer. Existing adapters are kept."):
      canWork?t("Environment checks never send a message. Work mode may send one connection test when connecting to Gemini."):
      t("Sign in through each app. GCX checks again when you return. Chat only needs Gemini.");
    const exit=btn(welcome?t("Set up later"):t("Close"),"setup-exit",()=>leave("later"));
    foot.replaceChildren(exit);
    if(welcome&&canChat)foot.append(button(t("Use Chat only"),"secondary","chat",()=>leave("chat"),"message-square"));
    if(missing.length>1)foot.append(button(t("Install missing components"),"primary","all",()=>request("install","all"),"download"));
    else if(welcome&&canWork)foot.append(button(t("Start using GCX"),"primary","enter",()=>leave("enter"),"arrow-right"));
    else if(!welcome&&canChat&&!linked()&&!s.busy&&!s.chatPending&&(chatMode||canWork))
      foot.append(button(t("Connect Gemini"),"primary","connect",services,"link-2"));
    if(focus)modal.querySelector('[data-setup="'+focus+'"]')?.focus({preventScroll:true});
    clearTimeout(timer);
    if(!busy&&watching&&Date.now()<until&&!Object.keys(errors).length&&
        ((!canChat&&watching!=="codex")||(items.codex==="login"&&watching==="codex"))){
      timer=setTimeout(()=>{if(visible())request("check")},5000);
    }
  }
  function sync(){
    const data=s.setup;
    if(!data)return;
    if(data.phase==="done"&&!localStorage.getItem("gcxSetupV1"))localStorage.setItem("gcxSetupV1","ready");
    if(data.phase==="welcome"&&!dismissed&&!modal.open&&!s.active&&!entry.value)open(true);
    if(!visible())return;
    const key=JSON.stringify([data,linked(),s.busy,s.chatPending]);
    if(key===last)return;
    last=key;
    draw(data);
  }
  window.addEventListener("focus",()=>{
    if(visible()&&!s.setup?.action)request("check");
  });
  return {sync,open};
})();
