"use strict";
// Installs and restart decisions belong to the controller. Only echo the
// short-lived confirmation token and the version that was shown to the user.
const localUpdate=(()=>{
  const stages=b=>[b?.online?"download":"pack","verify","install"];
  const stepKey=b=>b.stage+b.version+(b.cancelling?"-cancel":"");
  const send=(action,data={})=>post("maintenance",{action,...data});
  const building=()=>stages(s?.release?.build).includes(s?.release?.build?.stage);
  const visible=()=>modal.open?$("localUpdate")?.dataset.screen:"";
  const status=()=>{
    const b=s.release.build;
    if(b.cancelling)return t("Cancelling download…");
    return {
      pack:t("Packaging local update"),download:t("Downloading GCX {version}",b),
      verify:b.online?t("Verifying the installer"):t("Verifying local update"),install:t("Backing up and installing")
    }[b.stage];
  };
  let expanded=false, offered="", opened="", finishShown=false, restoreOpen=false, previousRows=[];
  let lastCurrent="", external="", continuing="";

  function holdOpen(){
    const screen=visible();
    if(screen==="waiting")send("cancelRestart");
    return ["waiting","saving","checking"].includes(screen);
  }
  function panel(screen,title,caption,body,actions,cancel=null){
    if(modal.open)closeModal(false);
    const node=el("section");
    node.id="localUpdate";
    node.dataset.screen=screen;
    node.append(...body);
    show(title,[node],actions,cancel);
    $("modalTitle").append(el("small","",caption));
    node.tabIndex=-1;
    node.focus({preventScroll:true});
  }
  function note(message,style=""){
    const n=el("div","local-note "+style);
    n.append(icon(style==="busy"?"loader-circle":style?"circle-alert":"shield-check",style==="busy"?"spin":""),el("span","",message));
    return n;
  }
  function localConfirm(data){
    panel("source",t("Prepare a local update?"),"GCX "+s.release.version,[
      info(t("GCX will run release/publish.py from this folder. Continue only if you trust its changes.")),
      info(data.source,"local-source"),
      info(t("You can keep working while the update runs. GCX will ask before restarting."),"small")
    ],[btn(t("Cancel"),"secondary",()=>closeModal()),btn(t("Start update"),"primary",()=>{
      closeModal(false);
      send("confirmPublish",{token:data.token});
    })]);
  }
  function progress(){
    const build=s.release.build;
    const current=stages(build).indexOf(build.stage);
    if(current<0)return;
    opened=build.id;
    if(build.online)onlineProgress(build,current);
    else localProgress(build,current);
    $("localUpdate").dataset.stage=stepKey(build);
  }
  function localProgress(build,current){
    const track=el("div","local-stages");
    track.setAttribute("role","status");
    const labels=[
      current>0?t("Packaged"):t("Packaging"),
      current>1?t("Verified"):current===1?t("Verifying"):t("Verify"),
      t("Back up and install")
    ];
    labels.forEach((label,i)=>{
      const node=el("div",i<current?"complete":i===current?"current":"");
      const text=el("span","",label);
      if(i<=current)text.prepend(i<current?icon("check"):icon("loader-circle","spin"));
      node.append(text);
      track.append(node);
    });
    const detail=info([
      t("Collecting local files and building the Windows installer."),
      t("Checking the runtime, file manifest and installation package."),
      t("Backing up existing data and installing the new version in a separate folder.")
    ][current],"local-source");
    const toggle=btn("","local-details",()=>{expanded=!expanded;display()});
    function display(){
      detail.hidden=!expanded;
      toggle.textContent=expanded?t("Hide details"):t("View details");
      toggle.setAttribute("aria-expanded",String(expanded));
    }
    display();
    const hint=[t("Packaging local changes."),t("Checking installation files."),t("Installing the verified update.")][current];
    const caption="GCX "+s.release.version+(build.version?" → "+build.version:"");
    panel("progress",t("Preparing local update"),caption,[
      track,info(hint+" "+t("Keep working. GCX will let you know when the update is ready.")),detail
    ],[toggle,btn(t("Run in background"),"primary",()=>closeModal())]);
  }
  function onlineProgress(b,current){
    const steps=el("div","online-steps");
    const labels=[t("Download update"),t("Verify installer"),t("Back up and install")];
    labels.forEach((label,i)=>{
      const row=el("div","online-step"+(i===current?" current":i<current?" complete":""));
      if(i<current)row.append(icon("circle-check"));
      else if(i===current)row.append(icon("loader-circle","spin"));
      else row.append(el("span","online-pending"));
      row.append(el("span","",i===current?status():label));
      if(i===0&&current===0){
        const amount=el("span","online-amount"),bar=el("progress");
        amount.id="downloadAmount";
        bar.id="downloadMeter";
        bar.setAttribute("aria-label",t("Download progress"));
        bar.max=b.size;
        row.append(amount,bar);
      }
      steps.append(row);
    });
    const actions=[];
    if(current===0){
      const cancel=btn(t("Cancel download"),"local-details",()=>{
        cancel.disabled=true;
        send("cancelDownload",{id:b.id});
      });
      cancel.disabled=!!b.cancelling;
      actions.push(cancel);
    }
    actions.push(btn(t("Run in background"),"primary",()=>closeModal()));
    panel("progress",t("Updating GCX"),"GCX "+s.release.version+" → "+b.version,[
      steps,info(t("Keep working. GCX will let you know when the update is ready."),"small")
    ],actions);
    meter(b);
  }
  function downloadAmount(b){
    const mib=value=>(value/1048576).toFixed(1);
    return mib(b.received)+" / "+mib(b.size)+" MiB · "+Math.floor(100*b.received/b.size)+"%";
  }
  function meter(b){
    const bar=$("downloadMeter");
    if(!bar||bar.getAttribute("value")===String(b.received))return;
    bar.value=b.received;
    $("downloadAmount").textContent=downloadAmount(b);
  }
  function onlineFailed(b){
    panel("failed",t("Update unsuccessful"),"GCX "+s.release.version+" → "+b.version,[
      note(t(b.message),"error"),info(t("Your current window and tasks are still running."),"small")
    ],[btn(t("Back to work"),"secondary",()=>closeModal()),b.recheck?
      btn(t("Check for updates"),"primary",updates.recheck):
      btn(t("Try again"),"primary",()=>updates.install(b.version),"refresh-cw")]);
  }
  function ready(version){
    const n=s.projects.filter(p=>p.restartActive??((p.active&&!p.paused)||p.chatPending)).length;
    const body=[info(t("Restart GCX to use the new version. Choose Restart later to keep working."))];
    if(n)body.push(note(n===1?t("One project is running. GCX will ask again before restarting."):
      t("{n} projects are running. GCX will ask again before restarting.",{n}),"warning"));
    const online=s.release.build?.online&&s.release.build.version===version;
    panel("ready",t("GCX {version} is ready",{version}),online?
      t("Installed · Current version {version}",s.release):t("Local update · Current version {version}",s.release),body,[
      btn(t("Restart later"),"secondary",()=>closeModal()),
      btn(t("Restart and update"),"primary",()=>restart(version),"refresh-cw")
    ]);
  }
  function restart(version,token){
    if(saving||unsentDrafts()){
      panel("draft",t("Save your drafts first"),t("GCX {version} is ready",{version}),[
        info(t("Send your drafts or copy them somewhere safe and clear the inputs. Then restart from Settings → Version & updates."))
      ],[btn(t("Back to work"),"primary",()=>closeModal())]);
      return;
    }
    panel("checking",t("Preparing to restart"),"GCX "+s.release.version+" → "+version,
      [note(t("Checking running projects…"),"busy")],[]);
    send(token?"confirmRestart":"restart",{version,token});
  }
  function projects(items,restore=false){
    const list=el("div","local-projects");
    for(const p of items){
      const row=el("div","local-project"), label=el("div");
      const name=s.projects.find(item=>item.path===p.path)?.name||p.name;
      const paused=restore&&s.release.restored.projects.some(item=>item.path===p.path);
      const phase=p.chat?t("Waiting for a reply"):p.phase==="done"?t("Queued"):t(phases[p.phase]||"");
      const detail=restore?(paused?t("Paused · Logs saved"):t("Resumed")):
        [p.goal,phase].filter(Boolean).join(" · ");
      label.append(el("strong","",name),el("small","",detail));
      row.title=p.path+"\n"+detail;
      row.append(icon("folder"),label);
      if(paused){
        const resume=btn(t("Continue"),"secondary",()=>{
          resume.disabled=true;
          continuing=p.path;
          send("continueProject",{project:p.path});
        });
        row.append(resume);
      }else if(restore)row.append(icon("check","local-ok"));
      list.append(row);
    }
    return list;
  }
  function confirmPause(data){
    const n=data.projects.length;
    panel("pause",n===1?t("Pause one project and restart?"):t("Pause {n} projects and restart?",{n}),
      t("Your tasks have not been paused yet"),[
        info(t("GCX will wait for the current step to finish, pause subsequent steps and queued tasks, then restart into {version}.",data)),
        projects(data.projects),
        note(t("All GCX task logs, conversations and queues will be kept. Resume projects individually after restart."))
      ],[btn(t("Not now"),"secondary",()=>closeModal()),
        btn(t("Pause and restart"),"primary",()=>restart(data.version,data.token),"pause")]);
  }
  function preparing(data){
    const waiting=data.stage==="waiting";
    const text=waiting?t("Waiting for the current requests to finish. No new steps will start."):
      t("Saving task progress and verifying the backup. GCX will restart automatically.");
    panel(data.stage,t("Preparing to restart"),"GCX "+s.release.version+" → "+data.version,
      [note(text,"busy")],waiting?[btn(t("Keep this window open"),"secondary",()=>send("cancelRestart"))]:[]);
  }
  function finished(data){
    if(!finishShown)previousRows=data.projects;
    finishShown=true;
    restoreOpen=true;
    const done=()=>{
      restoreOpen=false;
      send("dismissRestore");
    };
    const body=[info(previousRows.length?t("Your work is saved. Choose which projects to continue."):
      t("Projects, conversations and task logs have been kept."))];
    if(previousRows.length)body.push(projects(previousRows,true));
    if(data.missing)body.push(note(t("{n} projects could not be reopened. Check their folders and other GCX windows.",{n:data.missing}),"warning"));
    panel("finished",t("Updated to GCX {version}",s.release),t("Update complete"),body,[
      btn(t("Done"),"primary",()=>closeModal())
    ],done);
    $("localUpdate").dataset.remaining=String(data.projects.length);
  }
  function failed(message){
    if(restoreOpen)send("dismissRestore");
    restoreOpen=false;
    panel("failed",t("GCX stayed open"),t("Update and restart"),[
      note(t(message),"error"),info(t("Check task status before trying again. Paused projects can be resumed manually."),"small")
    ],[btn(t("Got it"),"primary",()=>closeModal())]);
  }
  function receive(data){
    if(data.event==="local")localConfirm(data);
    if(data.event==="pause")confirmPause(data);
    if(data.event==="started"){opened="";expanded=false}
    if(data.event==="cancelled")closeModal(false);
    if(data.event==="failed")failed(data.message);
  }
  function sync(){
    const r=s?.release;
    if(!r||r.source)return;
    // A bound developer may also run the one-click script outside this window.
    if(r.current&&r.current!==lastCurrent){
      external=r.local&&lastCurrent===r.version&&!building()&&r.build?.stage!=="ready"?r.current:"";
      lastCurrent=r.current;
    }
    if(r.restart){
      if(visible()!==r.restart.stage)preparing(r.restart);
      return;
    }
    if(r.restored&&(!finishShown||restoreOpen)){
      if(continuing===s.path&&!r.restored.projects.some(item=>item.path===continuing)){
        continuing="";
        if(chatMode)selectTask(s.job,false);
      }
      if(visible()!=="finished"||Number($("localUpdate").dataset.remaining)!==r.restored.projects.length)finished(r.restored);
      return;
    }
    if(external&&external===r.current&&(!modal.open||$("settings-updates")?.matches(":not([hidden])"))){
      external="";
      ready(r.current);
      return;
    }
    const b=r.build;
    if(!b)return;
    if(building()){
      const visibleProgress=visible()==="progress";
      if(opened!==b.id||(visibleProgress&&$("localUpdate").dataset.stage!==stepKey(b)))progress();
      else if(b.stage==="download"){
        if(visibleProgress)meter(b);
        const amount=$("backgroundDownload");
        if(amount&&amount.textContent!==downloadAmount(b))amount.textContent=downloadAmount(b);
      }
      return;
    }
    if(offered===b.id)return;
    if(modal.open&&visible()!=="progress"&&!$("settings-updates")?.matches(":not([hidden])"))return;
    offered=b.id;
    if(b.stage==="cancelled"){
      if(visible()==="progress")closeModal(false);
      toast(t("Download cancelled."));
    }else if(b.stage==="failed"){
      if(b.online)onlineFailed(b);
      else failed(b.message);
    }else if(b.stage==="ready"&&r.current===b.version)ready(b.version);
    else if(b.online)onlineFailed({...b,recheck:true,message:"The release changed. Check for updates again."});
    else{
      if(visible()==="progress")closeModal(false);
      toast(t("No local changes. GCX is up to date."));
    }
  }
  // A finished background build must not dismiss another task's dialog.
  document.getElementById("modal").addEventListener("close",()=>{
    const r=s?.release;
    if(!modal.open&&r&&!r.restart&&(external||(r.build&&!building()&&offered!==r.build.id)))sync();
  });
  return {receive,sync,holdOpen,building,progress,status,restart,downloadAmount};
})();
