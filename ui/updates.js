"use strict";
// The controller owns the network and installer URLs. Release text is always plain text.
const updates=(()=>{
  const hour=3600000;
  let started=false, checking=false, manualPane=null, latest=null, lastRelease="", dismissed="";
  let checkTimer, promptTimer, composing=false, localBusy=false;
  const staged=()=>s?.release?.current && s.release.current!==s.release.version;
  const automatic=()=>s?.release && !s.release.source && prefs.autoUpdates && !staged()&&!localUpdate.building();
  const available=()=>!staged() && !localUpdate.building() && latest?.status==="available";
  const skipped=()=>localStorage.getItem("gcxSkippedUpdate")===latest.version;
  const delayRemaining=()=>localStorage.getItem("gcxLaterUpdate")===latest.version?
    Math.min(24*hour,Number(localStorage.getItem("gcxLaterUntil"))-Date.now()):0;

  function schedule(delay){
    clearTimeout(checkTimer);
    if(automatic())checkTimer=setTimeout(()=>check(false),delay);
  }
  function check(manual){
    if(checking||staged()||localUpdate.building()||(!manual&&!automatic()))return;
    if(!manual&&modal.open&&$("updateNotes"))return schedule(60000);
    clearTimeout(checkTimer);
    clearTimeout(promptTimer);
    checking=true;
    manualPane=manual?$("settings-updates"):null;
    refresh();
    post("checkUpdate",{manual});
  }
  function result(data){
    const pane=manualPane;
    checking=false;
    manualPane=null;
    latest=data;
    if(data.checked)localStorage.setItem("gcxUpdateChecked",String(data.checked));
    // Every launch checks online. Only a successful live check starts the 12-hour interval.
    schedule(data.checked&&!data.cached?12*hour:hour);
    refresh();
    if(!available())return;
    if(pane){
      if(pane.isConnected && !pane.hidden && modal.open)open(true);
    }else offer();
  }
  function offer(){
    clearTimeout(promptTimer);
    if(!automatic()||!prefs.updatePrompts||!available()||checking||skipped()||dismissed===latest.version)return;
    const delay=delayRemaining();
    if(delay>0){
      promptTimer=setTimeout(offer,delay);
      return;
    }
    if(document.hidden||!document.hasFocus()||modal.open||document.querySelector(":popover-open")||
       saving||composing||entry.value||collaboration.hasDraft(s.path)||s.busy||s.active||s.backgroundActive||
       s.chatPending||s.setup?.action||["checking","connecting","welcome"].includes(s.setup?.phase)||
       s.projects.some(p=>p.active||p.chatPending||p.queueCount)){
      promptTimer=setTimeout(offer,3000);
      return;
    }
    open(false);
  }
  function preference(key){
    if(key==="autoUpdates")schedule(4000);
    if(key==="updatePrompts"&&prefs.updatePrompts)offer();
    else clearTimeout(promptTimer);
    refresh();
  }
  function sync(){
    if(!s.release)return;
    if(!started){
      started=true;
      entry.addEventListener("compositionstart",()=>composing=true);
      entry.addEventListener("compositionend",()=>composing=false);
      schedule(4000);
    }
    // Let the progress dialog update its meter in place. Keep Settings focus.
    const key=JSON.stringify(s.release,(key,value)=>key==="received"?undefined:value);
    if(key===lastRelease)return;
    lastRelease=key;
    if(staged()){
      clearTimeout(checkTimer);
      clearTimeout(promptTimer);
      if(modal.open&&$("updateNotes")){
        closeModal(false);
        toast(t("Version {version} is ready",{version:s.release.current}));
      }
    }else if(localBusy&&!localUpdate.building())schedule(s.release.build?.online?hour:4000);
    localBusy=localUpdate.building()||!!staged();
    $("installActions")?.replaceChildren(...installationRows());
    refresh();
  }

  function controls(){
    const button=btn(t("Check for updates"),"primary",()=>check(true),"refresh-cw");
    button.id="checkUpdate";
    const version=pair("GCX "+s.release.version," ","monitor",button);
    version.querySelector("span").id="updateStatus";
    version.querySelector("span").setAttribute("role","status");
    const more=btn(t("View update"),"secondary",()=>open(true));
    const item=pair("","",null,more);
    item.id="availableUpdate";
    status(version,item);
    return [version,item];
  }
  function status(version,item){
    const button=version.querySelector("#checkUpdate");
    button.disabled=checking||!!staged()||localUpdate.building();
    button.setAttribute("aria-busy",String(checking));
    const checked=Number(localStorage.getItem("gcxUpdateChecked"))*1000;
    const time=checked?new Date(checked).toLocaleString(language,{dateStyle:"short",timeStyle:"short"}):"";
    const messages={
      current:t("You're up to date."), offline:t("Could not reach GitHub. Check your network and try again."),
      limited:t("GitHub is limiting requests. Please try again later."),
      invalid:t("No valid Windows release found. Please try again later.")
    };
    const edition=s.release.source?t("Windows · Source checkout"):t("Windows · Local installation");
    const hint=staged()?edition:checking?t("Checking GitHub…"):latest?.cached?
      t("Offline. Showing the last known update."):messages[latest?.status]||edition;
    version.querySelector("#updateStatus").textContent=hint+(time&&!checking?" · "+t("Last checked {time}",{time}):"");
    item.hidden=!available()||checking;
    if(!item.hidden){
      const label=item.querySelector("div");
      label.textContent=t("GCX {version} is available",latest);
      if(skipped())label.append(el("span","",t("Skipped. You can still view this update.")));
      else if(delayRemaining()>0){
        const until=new Date(Number(localStorage.getItem("gcxLaterUntil")));
        label.append(el("span","",t("Reminders paused until {time}.",{
          time:until.toLocaleString(language,{dateStyle:"short",timeStyle:"short"})
        })));
      }else if(dismissed===latest.version)label.append(el("span","",t("Dismissed until the next launch.")));
    }
  }
  function refresh(){
    const dot=staged()||available()&&!skipped();
    const link=document.querySelector('[data-do="settings"]');
    link.classList.toggle("update-dot",dot);
    if(dot)link.setAttribute("aria-label",t("Settings")+" · "+(staged()?t("Version {version} is ready",{version:s.release.current}):t("GCX {version} is available",latest)));
    else link.removeAttribute("aria-label");
    const button=$("checkUpdate");
    if(button)status(button.closest(".row"),$("availableUpdate"));
    const prompts=$("setting-hint-updatePrompts")?.closest("label").querySelector("input");
    if(prompts)prompts.disabled=!prefs.autoUpdates;
  }

  function remember(version,skip){
    clearTimeout(promptTimer);
    dismissed="";
    if(skip)localStorage.setItem("gcxSkippedUpdate",version);
    else{
      localStorage.setItem("gcxLaterUpdate",version);
      localStorage.setItem("gcxLaterUntil",String(Date.now()+24*hour));
      if(automatic()&&prefs.updatePrompts)promptTimer=setTimeout(offer,24*hour);
    }
    refresh();
  }
  function closeForSession(version){
    // Only the explicit Remind me later button may snooze across restarts.
    clearTimeout(promptTimer);
    dismissed=version;
    refresh();
  }
  function open(fromSettings){
    if(!available())return;
    const {version,notes,size,downloadUrl}=latest;
    const source=s.release.source;
    clearTimeout(promptTimer);
    const panel=el("section");
    panel.id="updateNotes";
    const head=el("div","update-head"),list=el("ul");
    head.append(el("strong","",t("What's new")));
    list.id="updateItems";
    const labels={new:t("New"),fixed:t("Fixed"),improved:t("Improved"),change:t("Update")};
    for(const {kind,text} of notes){
      const line=el("li");
      line.append(el("strong","update-"+kind,labels[kind]),el("span","",text));
      list.append(line);
    }
    if(notes.length>3){
      const toggle=btn("","update-toggle",()=>expand(toggle.getAttribute("aria-expanded")!=="true"));
      toggle.setAttribute("aria-controls",list.id);
      function expand(all){
        toggle.setAttribute("aria-expanded",String(all));
        toggle.replaceChildren(all?t("Show less"):t("Show all {n} changes",{n:notes.length}),icon("chevron-down"));
        Array.from(list.children).forEach((row,i)=>row.hidden=!all&&i>=3);
      }
      expand(false);
      head.append(toggle);
    }
    panel.append(head,notes.length?list:info(t("No release notes were provided.")));
    const hint=el("div","update-hint");
    hint.append(icon("shield-check"),el("span","",source?
      t("In-app updates are available in the Windows installation. Your source files stay unchanged."):
      t("GCX will download, verify and install the update in the background. You choose when to restart.")));
    panel.append(hint);
    function dismiss(skip){
      closeModal(false);
      if(!skip&&skipped())localStorage.removeItem("gcxSkippedUpdate");
      remember(version,skip);
      if(fromSettings){
        settings();
        $("settings-tab-updates").click();
        $("checkUpdate").focus();
      }else toast(skip?t("Skipped this version."):t("Reminder postponed for 24 hours."));
    }
    const primary=source?btn(t("Copy download link"),"primary",async()=>{
      try{
        await navigator.clipboard.writeText(downloadUrl);
        primary.textContent=t("Copied");
      }catch{
        hint.textContent=downloadUrl;
        hint.classList.add("update-url");
      }
    },"copy"):btn(t("Update now"),"primary",()=>{
      primary.disabled=true;
      install(version);
    },"download");
    show(t("GCX {version} is available",{version}),[panel],[
      btn(t("Skip this version"),"update-skip",()=>dismiss(true)),
      btn(t("Remind me later"),"secondary",()=>dismiss(false)),primary
    ],()=>closeForSession(version));
    const caption=el("small","",t("Current version {version} · Windows x64",s.release));
    if(size)caption.append(el("span","update-size"," · "+(size/1048576).toFixed(1)+" MiB"));
    $("modalTitle").append(caption);
    panel.tabIndex=-1;
    panel.focus({preventScroll:true});
  }
  function install(version){
    closeModal(false);
    if(!available()||latest.version!==version||checking)return recheck();
    if(skipped())localStorage.removeItem("gcxSkippedUpdate");
    closeForSession(version);
    post("maintenance",{action:"online",version});
  }
  function recheck(){
    settings();
    $("settings-tab-updates").click();
    check(true);
  }
  return {sync,controls,preference,result,install,recheck,refresh};
})();
