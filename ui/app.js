"use strict";
// Native bridge. Responses are rendered as DOM text, never as HTML.
const bridge = window.chrome?.webview;
const $ = id => document.getElementById(id);
const entry = $("entry"), modal = $("modal");
const el = (tag, cls, text) => {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text != null) n.textContent = text;
  return n;
};
function icon(name, style="") {
  if (!Object.hasOwn(glyphs,name)) throw Error("Unknown icon "+name);
  const svg = document.createElementNS("http://www.w3.org/2000/svg","svg");
  svg.setAttribute("viewBox","0 0 24 24");
  svg.setAttribute("fill","none");
  svg.setAttribute("stroke","currentColor");
  svg.setAttribute("aria-hidden","true");
  if (style) svg.setAttribute("class",style);
  svg.innerHTML = glyphs[name];
  return svg;
}
for (const tag of document.querySelectorAll("[data-icon]")) tag.replaceWith(icon(tag.dataset.icon));
function btn(text, cls, fn, glyph) {
  const node=el("button",cls,text);
  if (glyph) node.prepend(icon(glyph));
  node.onclick=fn;
  return node;
}
function smallIcon(name, hint, cb) {
  const b=btn("","icon",cb,name);
  b.title=hint;
  b.setAttribute("aria-label",hint);
  return b;
}
function setButton(node, name, caption) {
  node.replaceChildren(icon(name), document.createTextNode(caption));
}
const outputStyle=localStorage.getItem("gcxOutputStyle");
const maxProjects=32;
const validProjectCount=value=>/^[1-9]\d?$/.test(value)&&Number(value)<=maxProjects;
const savedLimit=localStorage.getItem("parallelLimit");
const lastManual=savedLimit==="auto"?localStorage.getItem("parallelManualLimit"):savedLimit;
const manualLimit=validProjectCount(lastManual)?Number(lastManual):3;
const prefs = {
  collapsed: localStorage.getItem("collapsed")==="1",
  byName: localStorage.getItem("byName")==="true",
  showTasks: localStorage.getItem("showTasks")!=="false",
  autoConnect: localStorage.getItem("gcxAutoConnect")!=="0",
  autoUsage: localStorage.getItem("gcxAutoUsage")!=="0",
  autoUpdates: localStorage.getItem("gcxAutoUpdates")!=="0",
  updatePrompts: localStorage.getItem("gcxUpdatePrompts")!=="0",
  enter: localStorage.getItem("sendWithEnter")!=="0",
  limit: savedLimit==="auto"?"auto":manualLimit,
  manualLimit,
  output: ["card","chat","timeline"].includes(outputStyle)?outputStyle:"card",
  prompts: localStorage.getItem("showPrompts")!=="0"
};
$("feed").dataset.output=prefs.output;
let s=null, selected="", groups=[], folded=localStorage.getItem("projectsFolded")==="1", saving=false, dialogCancel=null;
let draftAccess="ask", draftJob=null;
const taskDrafts=new Map(), replyDrafts=new Map();
const modelChoices=new Map(), executionChoices=new Map();
const chatViews=new Map(), chatDrafts=new Map();
let chatMode=false, workText="", workSelection="";
const isChat=job=>!!job?.startsWith("chat-");
const chatKey=job=>JSON.stringify([s.path,job]);
let toastTimer, lastFeed="", lastProjects="";
function post(cmd, extra={}) {
  bridge?.postMessage({cmd, path:s?.path, job:s?.job, phase:s?.phase, ...extra});
}
function toast(msg) {
  const node=$("toast");
  clearTimeout(toastTimer);
  node.textContent=msg; node.hidden=false;
  toastTimer=setTimeout(()=>node.hidden=true,3500);
}
function closeModal(cancel=true) {
  if(cancel && localUpdate.holdOpen())return;
  const f=dialogCancel;
  dialogCancel=null;
  modal.close();
  if(modal.dataset.image){
    $("modalBody").replaceChildren();
    modal.querySelector(".image-download")?.remove();
    if(modal.contains($("toast")))document.body.append($("toast"));
    delete modal.dataset.image;
  }
  if (modal.dataset.preview || modal.dataset.progress) {
    $("modalBody").replaceChildren();
    delete modal.dataset.preview;
    delete modal.dataset.progress;
  }
  if(cancel && f) f();
}
function show(title,content,actions=[],cancel=null) {
  if(modal.open) closeModal();
  $("modalTitle").textContent=title;
  $("modalBody").replaceChildren(...content);
  $("modalFoot").replaceChildren(...actions);
  $("modalBody").scrollTop=0;
  dialogCancel=cancel;
  modal.showModal();
}
modal.addEventListener("cancel",e=>{e.preventDefault();closeModal()});
modal.addEventListener("click",e=>{
  if(e.target===modal) {
    const r=modal.getBoundingClientRect();
    if(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom) closeModal();
  }
});
function confirmBox(title,content,choice,then,destructive=false,cancel=null) {
  show(title,content,[btn(destructive?t("Keep task"):t("Cancel"),"secondary",()=>closeModal()),
    btn(choice,destructive?"danger":"primary",()=>{closeModal(false);then()})],cancel);
}
function info(text, cls="") { return el("p", cls, text) }
function detail(text) { return el("div","detail",text) }
function option(glyph, title, subtitle, action, chosen=false) {
  const row=btn("","choice",action,glyph);
  const text=el("span","truncate",title);
  if(subtitle) text.append(el("small","",subtitle));
  row.append(text);
  if(chosen) row.append(icon("check"));
  row.title=subtitle||title;
  return row;
}
function pair(title, subtitle, glyph, control=null) {
  const node=el("div","row"), label=el("div","",title);
  if(subtitle) label.append(el("span","",subtitle));
  if(glyph) node.append(icon(glyph));
  node.append(label);
  if(control)node.append(control);
  return node;
}
function warn(message) {
  saving=false;
  show(t("Check this before continuing"),[info(message,"copy-text")],[btn(t("Got it"),"primary",()=>closeModal())]);
  updateComposer();
}
function toggleSidebar() {
  prefs.collapsed=!prefs.collapsed;
  localStorage.setItem("collapsed",prefs.collapsed?"1":"0");
  document.body.classList.toggle("collapsed",prefs.collapsed);
  resize();
}
const splitter=$("railResize"), minRail=182;
let railWidth=Number(localStorage.getItem("sidebarWidth"))||0, railDrag=null;
function maxRail(){return Math.max(minRail,innerWidth-440)}
function fitRail(width=railWidth){
  const root=document.documentElement;
  if(width)root.style.setProperty("--sideWidth",Math.round(Math.max(minRail,Math.min(maxRail(),width)))+"px");
  else root.style.removeProperty("--sideWidth");
  splitter.setAttribute("aria-valuemin",minRail);
  splitter.setAttribute("aria-valuemax",maxRail());
  splitter.setAttribute("aria-valuenow",parseInt(getComputedStyle(root).getPropertyValue("--sideWidth"),10));
  resize();
}
function saveRail(width){
  railWidth=width?Math.max(minRail,Math.min(maxRail(),width)):0;
  if(railWidth)localStorage.setItem("sidebarWidth",String(railWidth));
  else localStorage.removeItem("sidebarWidth");
  fitRail();
}
splitter.addEventListener("pointerdown",e=>{
  if(e.button!==0||!e.isPrimary||railDrag)return;
  railDrag={id:e.pointerId,x:e.clientX,width:$("rail").offsetWidth};
  splitter.setPointerCapture(e.pointerId);
  document.body.classList.add("resizing");
});
splitter.addEventListener("pointermove",e=>{
  if(railDrag?.id===e.pointerId)fitRail(Math.max(minRail,railDrag.width+e.clientX-railDrag.x));
});
splitter.addEventListener("pointerup",e=>{
  if(railDrag?.id!==e.pointerId)return;
  if(railDrag.width!==$("rail").offsetWidth)saveRail($("rail").offsetWidth);
});
splitter.addEventListener("lostpointercapture",e=>{
  if(railDrag?.id!==e.pointerId)return;
  railDrag=null;
  document.body.classList.remove("resizing");
  fitRail();
});
splitter.addEventListener("dblclick",()=>saveRail(0));
splitter.addEventListener("keydown",e=>{
  const step=e.shiftKey?32:8;
  const width=$("rail").offsetWidth;
  const values={ArrowLeft:width-step,ArrowRight:width+step,Home:minRail,End:maxRail(),Enter:0};
  if(!Object.hasOwn(values,e.key))return;
  e.preventDefault();
  saveRail(values[e.key]);
});
let browseForTask = false;
function canSwitch(){
  return !saving && !s.importing && (!s.busy||connecting());
}
function browseFolder(forTask=false) {
  if(!canSwitch())return warn(t("Wait for the current request to finish, then choose a project."));
  browseForTask=forTask;
  post("browse",{language});
}

// The composer only shows its bound folder. The sidebar retains project history.
const composerProject=$("composerProject");
function positionProjectMenu() {
  const anchor=$("projectChoice").getBoundingClientRect();
  composerProject.style.setProperty("--menu-left",anchor.left+"px");
  composerProject.style.bottom=(innerHeight-anchor.top+6)+"px";
}
composerProject.addEventListener("beforetoggle",e=>{
  if(e.newState==="open")positionProjectMenu();
});
$("currentFolder").onclick=()=>{
  composerProject.hidePopover();
  entry.focus({preventScroll:true});
};
$("chooseFolder").onclick=()=>{
  composerProject.hidePopover();
  browseFolder();
};

function useCurrentProject(forTask) {
  if(chatMode){
    if(forTask)newChat();
    else entry.focus();
    return;
  }
  if(s.active) {
    selectTask(s.job);
    entry.focus();
    toast(replyMode(s)?t("Your input is needed"):t("Use Add to queue for a separate task."));
    return;
  }
  const start=()=>{
    if(s.active) return useCurrentProject(forTask);
    if(forTask) {entry.value="";draftAccess="ask";collaboration.clear(s.path)}
    selectTask("");
    setExpanded(false);
    entry.focus();
    toast(t("Selected {name}. Enter your task below.",{name:s.name}));
  };
  if(forTask && (entry.value.trim()||collaboration.hasDraft(s.path))) {
    confirmBox(t("Start a new task?"),[info(t("Your unsent draft will be cleared."))],t("New task"),start);
  } else start();
}

function requestProject(target,forTask=false,job="") {
  if(modal.open) closeModal();
  if(target===s.path&&!job) return useCurrentProject(forTask);
  if(!canSwitch())return warn(t("Wait for the current request to finish, then choose a project."));
  nextProject={target,forTask,job};
  post("project",{target,thread:job||undefined,mode:job?(isChat(job)?"chat":"work"):forTask?(chatMode?"chat":"work"):undefined});
}

function projectPicker(forTask=false) {
  const list=el("section","project-list");
  list.append(info(forTask?t("Choose where Codex should work. You can enter your task next."):
    t("Choose a recent project or open a folder on this computer."),"picker-note"));
  const current=option("folder-open",s.name,s.path,()=>requestProject(s.path,forTask));
  current.classList.add("current-project");
  current.append(el("span","current-tag",s.active?t("Current task"):t("Current project")),icon("arrow-right"));
  list.append(current);
  if(s.active)list.append(info(t("This task keeps running when you switch projects."),"small"));
  const others=s.projects.filter(p=>!p.current);
  if(others.length) {
    list.append(el("div","subheading",t("Recent projects")));
    for(const p of others) list.append(option("folder",p.name,p.path,()=>requestProject(p.path,forTask)));
  }
  const open=btn(t("Open project folder"),"primary",()=>browseFolder(forTask),"folder-plus");
  show(forTask?t("New task"):t("Select project"),[list],[open]);
  current.focus({preventScroll:true});
}

function newTask() {
  if(saving)return;
  if(chatMode)return newChat();
  projectPicker(true);
}

function newChat(){
  const start=()=>{
    if(!selected)entry.value="";
    selectTask("",true);
    setExpanded(false);
    entry.focus();
  };
  if(!selected&&entry.value.trim())
    confirmBox(t("Start a new chat?"),[info(t("Your unsent draft will be cleared."))],t("New chat"),start);
  else if(!saving)start();
}

function confirmLink(data) {
  const items=[
    pair(t("Project"),s.path,"folder"),
    pair(t("Gemini Desktop"),data.blank?t("New chat"):data.title,"sparkles"),
    info(data.blank?t("GCX will select Task mode and send a short connection check."):t("Use a dedicated chat for this project.")),
    info(t("Gemini receives your tasks and short reports. The permission you choose in GCX controls project edits."),"small")
  ];
  confirmBox(t("Connect Gemini?"),items,t("Confirm connection"),()=>post("bind",{token:data.token}),false,()=>post("discard"));
}

function connectionLabel() {
  if(chatMode){
    if(s.busy==="connectChat")return t("Connecting…");
    return s.chatLinked?t("Connected"):t("Not connected");
  }
  if(s.recovering)return s.recoveryReason==="busy"?t("Waiting for Gemini"):t("Reconnecting…");
  if(s.watchReason)return t("Auto-checking");
  if(s.busy==="inspect") return t("Checking…");
  if(s.busy==="bind"||connecting()) return t("Connecting…");
  if(s.error) return t("Check connection");
  return s.linked?t("Connected"):t("Not connected");
}

function connecting() {
  return s.recovering || s.busy==="reconnect" || s.busy==="autoConnect";
}

function connectionIssue() {
  switch(s.watchReason){
    case "attachments":return t("Gemini has unsent attachments. Remove any leftover images from the original chat. GCX will check again automatically.");
    case "draft":return s.canSubmitReport?t("Use Submit report to check the saved receipt. GCX will leave any different draft untouched."):
      t("Save your Gemini draft and clear the input. GCX will check again automatically.");
    case "home":return t("GCX is reopening the saved task from the empty Gemini chat.");
    case "usage":return t("GCX will return to the saved task when the Gemini usage page is in the background.");
    case "chat":return t("GCX leaves other chats untouched. Return to the original task or leave an empty Gemini chat in the background.");
    case "changed":return t("The last message changed. GCX is waiting for the original turn and has not sent anything.");
    case "busy":return t("Gemini is busy. GCX will reconnect automatically.");
    case "connection":return t("GCX will check for the original Gemini task in the background.");
    default:return statusText(s.error);
  }
}

function recoveryMessage() {
  if(s.recoveryReason==="reply" || s.phase==="waiting" || s.rechecking)
    return t("Reconnecting to read the original reply. GCX won’t resend your request.");
  if(s.waitingDesktop&&s.waitingForProject)return desktopWait(s);
  if(s.recoveryReason==="busy")return t("Gemini is busy. GCX will reconnect automatically.");
  return t("Your task is saved. GCX is reconnecting automatically.");
}

function needsOriginalChat() {
  return s.canRecheck || s.canSubmitReport || (s.active && s.phase!=="queued");
}

function startConnection() {
  if(s.busy || s.linked || needsOriginalChat()) return;
  $("serviceAction").disabled=true;
  $("manualAction").disabled=true;
  post("autoConnect");
}

function services() {
  if(chatMode){
    const panel=el("section");
    panel.id="chatServicePane";
    const action=btn("","primary",()=>{
      closeModal();
      if(!s.chatLinked)post("connectChat",{thread:selected});
    });
    action.id="chatConnectAction";
    show(t("Gemini connection"),[panel],[action]);
    refreshServices();
    return;
  }
  const panel=el("section");
  panel.id="servicePane";
  const manual=btn("","secondary",()=>{
    if(s.busy) return;
    if(s.watchReason) {closeModal();post("stopConnect");}
    else if(s.linked) {closeModal();post("disconnect");}
    else post("inspect");
  });
  manual.id="manualAction";
  const action=btn("","primary",()=>{
    if(connecting()) {closeModal(false);post("stopConnect");return}
    if(s.busy) return;
    if(s.linked) closeModal();
    else if(s.savedChat) post("reconnect");
    else if(needsOriginalChat()) post("inspect");
    else startConnection();
  });
  action.id="serviceAction";
  show(t("Gemini connection"),[panel],[manual,action]);
  refreshServices();
}

function connectProgress(panel) {
  const steps=[
    ["open",t("Open Gemini Desktop")],
    ["new",t("Select Task mode")],
    ["send",t("Send one test message")],
    ["wait",t("Verify the reply code")]
  ];
  const index=steps.findIndex(([step])=>step===s.connectStep);
  const progress=el("div","connect-progress");
  progress.setAttribute("role","status");
  for(const [i,[,label]] of steps.entries()){
    const row=el("div",i===index?"running":i<index?"complete":"waiting",label);
    row.prepend(i===index?icon("loader-circle","spin"):i<index?icon("circle-check"):icon("clock"));
    progress.append(row);
  }
  panel.append(progress,info(t("The test uses a random code. It does not include your files or draft."),"small"));
}

function modelName(model) {
  return [model.name,model.effort].filter(Boolean).join(" · ");
}
function modelDescription(model) {
  return model.effort?t("{model} · Reasoning effort {effort}",{model:model.name,effort:model.effort}):model.name;
}
function codexPreference(){
  return s.codexDefault?t("CLI default · {model}",{model:modelDescription(s.codexDefault)}):t("CLI default unavailable");
}
function geminiStatus(){
  const status=el("span","service-state",connectionLabel());
  status.prepend(el("span",$("connectionDot").className));
  return status;
}
function refreshServices() {
  if(modal.open&&$("settingsConnection")){
    $("settingsConnection").querySelector(".service-state").replaceWith(geminiStatus());
    return;
  }
  if(modal.open&&$("chatServicePane")){
    const action=$("chatConnectAction");
    action.textContent=s.chatLinked?t("Got it"):t("Connect Gemini");
    action.disabled=!s.chatLinked&&(!!s.busy||!!s.chatPending);
    $("chatServicePane").replaceChildren(
      pair(t("Chat directly with Gemini"),s.chatLinked&&s.chatLiveModel?chatModelName(s.chatLiveModel):t("Gemini Desktop"),"sparkles",geminiStatus()),
      info(t("Only your message goes to Gemini. Codex stays off."),"small"));
    if(!s.chatLinked)$("chatServicePane").append(info(t("Open a regular chat in Gemini Desktop without sending a test message."),"small"));
    return;
  }
  const panel=$("servicePane");
  if(!modal.open||!panel)return;
  const key=JSON.stringify([language,s.path,s.busy,s.connectStep,s.verified,s.linked,s.savedChat,s.chat,s.error,s.installed,s.session,s.active,s.phase,s.model,s.taskMode,s.codexDefault,s.codexModel,
    s.recovering,s.recoveryAttempt,s.recoveryReason,s.watchReason,s.waitingForProject,s.canRecheck]);
  if(panel.dataset.state===key)return;
  panel.dataset.state=key;
  const expanded=panel.querySelector("details")?.open;
  const switchButton=btn(t("Switch"),"secondary",()=>projectPicker());
  switchButton.disabled=!canSwitch();
  const project=pair(s.name,s.path,"folder-open",switchButton);
  project.classList.add("service-project");
  const caption=s.linked||s.savedChat?(s.chat||t("New chat")):t("Plans the steps and reviews the results.");
  const gemini=pair(s.taskMode?t("Gemini Desktop · Task mode"):t("Gemini Desktop"),caption,"sparkles",geminiStatus());
  panel.replaceChildren(project,gemini);
  const action=$("serviceAction"),manual=$("manualAction");
  const checking=connecting();
  const resume=needsOriginalChat();
  manual.hidden=checking||(!s.linked && resume && !s.watchReason);
  manual.disabled=!!s.busy;
  manual.textContent=s.watchReason?t("Stop checking"):s.linked?t("Disconnect"):t("Use current task");
  action.className=checking?"secondary":"primary";
  action.disabled=checking?s.connectStep==="stopping":!!s.busy;
  if(checking) {
    action.textContent=s.connectStep==="stopping"?t("Stopping"):t("Cancel connection");
    if(s.recovering){
      panel.append(info(recoveryMessage()));
      if(s.recoveryAttempt>0)panel.append(info(t("Reconnection attempt {n}",{n:s.recoveryAttempt}),"small"));
    }else if(s.busy==="reconnect")panel.append(info(t("Checking the saved thread. A legacy chat needs a new task and one test message.")));
    else connectProgress(panel);
    return;
  }
  if(s.busy)action.replaceChildren(icon("loader-circle","spin"),s.busy==="import"?t("Please wait…"):connectionLabel());
  else if(s.linked)action.textContent=t("Done");
  else if(s.savedChat)setButton(action,"link-2",t("Reconnect"));
  else setButton(action,resume?"link-2":"sparkles",resume?t("Check current chat"):t("Create and connect"));
  if(s.error||s.watchReason)panel.append(info(connectionIssue(),"service-error"));
  if(!s.linked) {
    const note=el("div","connect-guide");
    if(s.watchReason){
      note.append(info(t("GCX checks every 5 seconds while idle. It won’t send or clear your draft.")));
    }else if(s.savedChat){
      note.append(info(t("GCX will check this project’s saved chat before continuing.")));
      if(!resume)note.append(btn(t("Create and connect"),"secondary",()=>confirmBox(t("Create and connect"),
        [info(t("GCX starts a Gemini task and sends one test message. It connects only when the reply code matches."))],
        t("Create and connect"),()=>post("autoConnect"))));
    }else if(resume){
      note.append(info(t("Reopen this project’s original Gemini chat. You can minimize Gemini after connecting.")));
    }else{
      note.append(info(t("GCX starts a Gemini task and sends one test message. It connects only when the reply code matches.")));
      if(s.chat)note.append(info(t("Previous chat: {name}",{name:s.chat}),"small"));
      if(s.phase==="queued")note.append(info(t("Your queued task will start after connection."),"small"));
    }
    panel.append(note);
  } else if(s.verified&&!s.error) {
    const success=el("div","test-passed",t("Connection test passed. The reply code matched."));
    success.prepend(icon("circle-check"));
    panel.append(success);
  }
  if(s.linked&&!s.error)panel.append(info(t("You can minimize Gemini. Leave this chat open and follow the task in GCX."),"small"));
  const codexStatus=el("span","service-state",s.installed?t("Detected"):t("Setup required"));
  codexStatus.prepend(el("span","dot "+(s.installed?"online":"warn")));
  const executor=pair("Codex CLI",s.installed?codexPreference():
    t("Check Codex CLI, /cx and oil-delegate."),"terminal",codexStatus);
  if(s.codexModel)executor.querySelector("div").append(el("span","",
    t("Session model · {model}",{model:modelDescription(s.codexModel)})));
  panel.append(executor);
  const usage=el("div","usage");
  usage.append(el("strong","",t("How to send a task")),info(t("In GCX, type your request directly. In Gemini, start with gcx and a space.")),
    el("code","",t("gcx Review this project without changing files")),
    info(t("Normal Gemini messages stay in the chat."),"small"));
  panel.append(usage);
  const extras=el("details","service-details");
  extras.open=!!expanded;
  extras.append(el("summary","",t("Antigravity and session details")),
    pair("Antigravity",t("Optional. Send /gcx followed by your task from the same project."),"workflow"),
    pair("Codex CLI",t("GCX delegates steps through /cx and oil-delegate using the selected task permissions."),"terminal"));
  if(s.session) extras.append(pair(t("Last Codex session"),s.session,"message-square"));
  panel.append(extras);
}

function accessOptions() {
  return {
    read: {icon:"book-open",title:t("Read only"),description:t("Inspect the project and suggest changes without editing files.")},
    ask: {icon:"shield-check",title:t("Ask before edits"),description:t("Review every edit request before Codex can write to the workspace.")},
    task: {icon:"lock-open",title:t("Allow project edits for this task"),short:t("Allow task edits"),
      description:t("Codex can edit project files across all steps of this task without asking again.")}
  };
}
function replyMode(view) {
  return !!view?.active && (view.phase==="question" || view.phase==="held");
}
function replyTurn(view) {
  return replyMode(view)?JSON.stringify([view.job,view.phase,view.tag,view.step]):"";
}
function switchWorkDraft(data) {
  const before=replyTurn(s), after=replyTurn(data);
  const text=chatMode?workText:entry.value;
  if(s?.path===data.path&&before===after){
    if(s.job!==data.job&&!text.trim()){draftAccess="ask";draftJob=null}
    return;
  }
  // Only the next task owns an edit permission. A reply belongs to one turn,
  // even if the turn ends elsewhere while the user is editing or in Chat.
  if(s&&text.trim()){
    if(before)replyDrafts.set(s.path,{turn:before,text});
    else taskDrafts.set(s.path,{text,access:draftAccess,job:draftJob});
  }
  const reply=replyDrafts.get(data.path);
  replyDrafts.delete(data.path);
  const task=after?null:taskDrafts.get(data.path);
  if(task)taskDrafts.delete(data.path);
  const restored=reply?.turn===after?reply.text:task?.text||"";
  draftAccess=task?.access||"ask";
  draftJob=task?.job??null;
  if(chatMode)workText=restored;
  else entry.value=restored;
  if(task&&s?.path===data.path&&!chatMode)toast(t("Unsent draft restored"));
}
function queueMode() {
  return !replyMode(s) && (s.active || !!s.queue?.length);
}
function working() {
  return !chatMode && s?.active && selected===s.job && !replyMode(s);
}
function canSteer() {
  return working() && !s.cancel_after && !s.rechecking && s.canSteer!==false;
}
function currentAccess() {
  return replyMode(s) ? (s.permission||"ask") : draftAccess;
}
function nextModel() {
  return modelChoices.get(s.path)||s.preferredModel||"Neon";
}
const executionDefaults={model:"auto",effort:"auto",strategy:"standard"};
function nextExecution(){
  const choice=replyMode(s)?s.execution:executionChoices.get(s.path)||s.preferredExecution;
  const next={...executionDefaults,...choice};
  if(!replyMode(s)&&next.strategy==="fast")next.strategy="standard";
  return next;
}
function effortLabels(){
  return {auto:t("Automatic"),low:t("Low"),medium:t("Medium"),high:t("High"),xhigh:t("Extra high"),max:t("Maximum")};
}
function strategyOptions(){
  return {
    standard:[t("Standard"),t("Gemini recommends an approach and asks about choices that affect the result."),"settings-2"],
    deep:[t("Deep"),t("Gemini compares approaches. Choose, combine or revise them before Codex makes changes."),"workflow"]
  };
}
function strategyName(choice){
  return choice.strategy==="fast"?t("Fast (legacy)"):strategyOptions()[choice.strategy||"standard"][0];
}
function executionName(choice){
  const model=choice.model==="auto"?"Codex":choice.model;
  return model+" · "+(choice.effort==="auto"?"Auto":effortLabels()[choice.effort]);
}
function saveExecution(path,choice){
  closeModal();
  if(saving||s.path!==path||replyMode(s))return;
  executionChoices.set(path,choice);
  updateComposer();
  entry.focus({preventScroll:true});
}
function strategies(){
  const path=s.path,choice=nextExecution();
  const list=el("section","permission-list");
  list.setAttribute("role","menu");
  list.setAttribute("aria-label",t("Collaboration mode"));
  for(const [key,[name,description,glyph]] of Object.entries(strategyOptions())){
    const active=key===choice.strategy;
    const row=option(glyph,name,description,()=>saveExecution(path,{...choice,strategy:key}),active);
    row.dataset.strategy=key;
    row.setAttribute("role","menuitemradio");
    row.setAttribute("aria-checked",String(active));
    list.append(row);
  }
  list.onkeydown=moveChoice;
  const notes=[info(t("Gemini plans and reviews. Codex investigates and implements the agreed changes."),"small")];
  if(s.active)notes.push(info(t("Changes apply to your next task."),"small"));
  show(t("Collaboration mode"),[list,...notes]);
  list.querySelector("[aria-checked=true]").focus({preventScroll:true});
}
function chatModelName(model){
  return !model?t("Client default"):model==="Auto"?t("Automatic"):model;
}
// The same compact control selects a Gemini model or a supported Codex effort.
let openPicker=null;
function positionPicker(){
  if(!openPicker)return;
  const {anchor,panel}=openPicker;
  const rect=anchor.getBoundingClientRect();
  if(!rect.width||anchor.disabled){
    panel.hidePopover();
    return;
  }
  const above=rect.top-18,below=innerHeight-rect.bottom-18;
  const up=above>=120||above>=below;
  panel.style.right=Math.max(10,Math.min(innerWidth-rect.right,innerWidth-266))+"px";
  panel.style.bottom=up?(innerHeight-rect.top+8)+"px":"auto";
  panel.style.top=up?"auto":(rect.bottom+8)+"px";
  panel.style.maxHeight=Math.max(0,up?above:below)+"px";
}
function prettyModel(name){
  return name.replace(/^gpt-([\d.]+)-([a-z])([a-z]+)$/i,(_,version,initial,rest)=>
    "GPT-"+version+" "+initial.toUpperCase()+rest);
}
function modelControls(panel){
  const codex=panel.id==="codexModels",chat=panel.id==="chatModels";
  const title=panel.getAttribute("aria-label"),path=s.path;
  const catalog=s.codexModels||{},choice=nextExecution(),efforts=effortLabels();
  const cli=s.codexDefault?.name;
  const models=codex?[
    ["auto",t("CLI default"),cli||""],
    ...Object.keys(catalog).map(name=>[name,prettyModel(name),""])
  ]:[
    ...(chat?[
      ["",t("Client default"),t("Keep the model selected in Gemini Desktop.")],
      ["Auto",t("Automatic"),t("Gemini adapts to your request.")]
    ]:[]),
    ["Helium","Helium",t("Everyday help")],
    ["Neon","Neon",chat?t("Deeper analysis"):t("Deeper analysis · Default")],
    ["Carbon","Carbon",t("Code and complex work · Requires access")]
  ];
  const defaultKey=codex?"auto":chat?"":"Neon";
  let model=codex?choice.model:chat?s.chatModel||"":nextModel();
  if(!models.some(([key])=>key===model))model=defaultKey;
  const compact=el("div","model-compact"),detail=el("div","model-detail");
  const summary=btn("","model-summary",()=>listModels());
  const value=el("strong","truncate"),caption=el("span","model-caption");
  const name=el("span","truncate");
  caption.append(name,icon("chevron-right"));
  summary.append(value,caption);
  summary.setAttribute("aria-haspopup","menu");
  const quick=smallIcon("zap",codex?t("Use the lowest available effort"):t("Switch to Helium"),
    ()=>commit(codex?steps[1]:"Helium"));
  const reset=smallIcon("rotate-ccw",codex?t("Reset reasoning to automatic"):t("Restore default model"),
    ()=>commit(codex?"auto":defaultKey));
  const track=el("div","model-track"),slider=el("input","model-slider");
  slider.type="range";
  slider.autofocus=true;
  slider.setAttribute("aria-label",codex?t("Reasoning effort"):title);
  track.setAttribute("aria-hidden","true");
  const scale=el("div","model-scale");
  scale.append(track,slider);
  compact.append(quick,summary,reset,scale);
  detail.hidden=true;
  panel.replaceChildren(compact,detail);
  let steps;
  function setSteps(){
    const available=catalog[model==="auto"?cli:model];
    steps=codex?Object.keys(efforts).filter(k=>k==="auto"||!available||available.includes(k)):
      models.map(([key])=>key);
    if(codex&&!steps.includes(choice.effort))choice.effort="auto";
    slider.max=String(steps.length-1);
    slider.disabled=quick.disabled=steps.length<2;
    track.replaceChildren(...steps.map(()=>el("i")));
    slider.value=String(steps.indexOf(codex?choice.effort:model));
    preview();
  }
  function preview(){
    const index=slider.valueAsNumber,key=steps[index];
    const [,label,description]=models.find(([id])=>id===(codex?model:key));
    const subtitle=codex?(model==="auto"&&cli?prettyModel(cli):label):
      !key?(s.chatLiveModel?"Gemini · "+chatModelName(s.chatLiveModel):"Gemini"):key==="Auto"?"Gemini":label;
    value.textContent=codex?efforts[key]:key==="Carbon"?t("Code and complex work"):
      key==="Neon"?t("Deeper analysis"):key==="Helium"?description:label;
    name.textContent=subtitle;
    const text=[value.textContent,subtitle].join(" · ");
    summary.setAttribute("aria-label",t("Choose model")+" · "+text);
    summary.title=codex&&model==="auto"?t("CLI default")+" · "+subtitle:title+" · "+subtitle;
    slider.setAttribute("aria-valuetext",text);
    slider.title=codex?(key==="auto"?t("Auto uses Gemini’s suggestion in Standard and extra high effort in Deep."):
      t("Manual reasoning effort overrides the strategy for this task.")):description;
    track.style.setProperty("--fraction",index/Math.max(1,steps.length-1));
  }
  function save(){
    if(!panel.matches(":popover-open")||s.path!==path||saving||chat!==chatMode||(!chat&&replyMode(s)))return;
    if(codex)executionChoices.set(path,{...choice,model});
    else if(chat){
      if(model!==(s.chatModel||"")){
        s.chatModel=model;
        post("setChatModel",{chatModel:model});
      }
    }else modelChoices.set(path,model);
    updateComposer();
  }
  function commit(key){
    if(!steps.includes(key))return;
    if(codex)choice.effort=key;
    else model=key;
    slider.value=String(steps.indexOf(key));
    preview();
    save();
  }
  function finish(){
    panel.hidePopover();
    entry.focus({preventScroll:true});
  }
  function returnToSlider(){
    detail.hidden=true;
    compact.hidden=false;
    (slider.disabled?summary:slider).focus({preventScroll:true});
  }
  function listModels(){
    const back=btn(title,"model-back",returnToSlider,"chevron-left");
    back.title=t("Back to slider");
    const list=el("section","model-list");
    list.setAttribute("role","menu");
    list.setAttribute("aria-label",title);
    for(const [key,label,hint] of models){
      const row=option("",label,hint,()=>{
        model=key;
        if(codex)setSteps();
        save();
        if(codex)returnToSlider();
        else finish();
      },key===model);
      row.dataset.model=key;
      row.title=hint||key;
      row.setAttribute("role","menuitemradio");
      row.setAttribute("aria-checked",String(key===model));
      list.append(row);
    }
    list.onkeydown=moveChoice;
    detail.replaceChildren(back,list);
    if(!chat&&s.active)detail.append(info(t("Changes apply to your next task."),"small"));
    compact.hidden=true;
    detail.hidden=false;
    list.querySelector("[aria-checked=true]").focus();
  }
  slider.oninput=preview;
  slider.onchange=()=>commit(steps[slider.valueAsNumber]);
  slider.onkeydown=e=>{
    if(e.key==="Enter"){e.preventDefault();finish()}
  };
  setSteps();
}
for(const id of ["chatProvider","modelChoice","codexChoice"]){
  const anchor=$(id),panel=anchor.popoverTargetElement;
  panel.addEventListener("beforetoggle",e=>{
    const opening=e.newState==="open";
    if(opening&&(!s||anchor.disabled||anchor.hidden)){e.preventDefault();return}
    anchor.setAttribute("aria-expanded",String(opening));
    if(opening){
      openPicker={anchor,panel};
      modelControls(panel);
      positionPicker();
    }else if(openPicker?.panel===panel)openPicker=null;
  });
  panel.addEventListener("toggle",e=>{
    if(e.newState==="closed")panel.replaceChildren();
  });
}
window.addEventListener("resize",positionPicker);
function moveChoice(e){
  if(!["ArrowUp","ArrowDown","Home","End"].includes(e.key))return;
  e.preventDefault();
  const rows=Array.from(e.currentTarget.children), i=rows.indexOf(document.activeElement);
  const next=e.key==="Home"?0:e.key==="End"?rows.length-1:(i+(e.key==="ArrowUp"?-1:1)+rows.length)%rows.length;
  rows[next].focus();
}
function updateAccess() {
  const selector=$("modelChoice"),name=replyMode(s)?s.model||"Neon":nextModel();
  $("modelLabel").textContent=name;
  const nextOnly=working()?" · "+t("Changes apply to your next task."):"";
  selector.title=t("Gemini task model")+" · "+name+nextOnly;
  selector.setAttribute("aria-label",selector.title);
  selector.disabled=saving||replyMode(s);
  const choice=nextExecution();
  $("codexLabel").textContent=executionName(choice);
  $("strategyLabel").textContent=strategyName(choice);
  for(const [id,label] of [["codexChoice",t("Codex execution model")],["strategyChoice",t("Collaboration mode")]]){
    const control=$(id);
    control.disabled=saving||replyMode(s);
    control.title=label+" · "+control.textContent+(s.active&&!replyMode(s)?" · "+t("Changes apply to your next task."):"");
    control.setAttribute("aria-label",control.title);
  }
  const button=$("rights"), key=currentAccess(), item=accessOptions()[key];
  if(button.dataset.access!==key)button.firstElementChild.replaceWith(icon(item.icon));
  button.dataset.access=key;
  $("accessLabel").textContent=item.short||item.title;
  button.title=t("Task permissions")+" · "+item.title+nextOnly;
  button.setAttribute("aria-label",button.title);
  button.disabled=saving||!!s.busy&&!connecting();
}
function permissions() {
  const options=accessOptions(), key=currentAccess();
  if(replyMode(s)){
    const item=options[key];
    show(t("Task permissions"),[pair(item.title,item.description,item.icon),
      info(t("Permissions apply to this task. Choose a new mode before sending your next task."),"small")]);
    return;
  }
  const list=el("section","permission-list");
  list.setAttribute("role","menu");
  list.setAttribute("aria-label",t("Task permissions"));
  const {path,job}=s;
  for(const [value,item] of Object.entries(options)){
    const row=option(item.icon,item.title,item.description,()=>{
      closeModal();
      if(replyMode(s)||s.path!==path||s.job!==job||saving)return;
      draftAccess=value;
      updateComposer();
      entry.focus({preventScroll:true});
    },key===value);
    row.dataset.access=value;
    row.setAttribute("role","menuitemradio");
    row.setAttribute("aria-checked",String(key===value));
    list.append(row);
  }
  list.onkeydown=moveChoice;
  show(t("Task permissions"),[list,
    info(t("Applies only to your next GCX task. Later tasks ask before edits by default."),"small")]);
  list.querySelector("[aria-checked=true]").focus({preventScroll:true});
}
function help() {
  show(t("How to use GCX"),[
    pair(t("Chat"),t("GCX opens a regular conversation in Gemini Desktop when you send a message.")+" "+t("Only your message goes to Gemini. Codex stays off."),"message-square"),
    pair(t("Work"),t("Gemini plans, Codex executes, Gemini reviews"),"workflow"),
    pair(t("Select a project"),t("Check the current folder in the composer. Switch to recent projects in the sidebar."),"folder-open"),
    pair(t("Parallel tasks"),t("Run up to {limit} projects at once. Tasks in the same project run in order.",{limit:s.concurrency||3}),"workflow"),
    pair(t("Connect Gemini"),t("A new project or legacy chat needs one test message. Saved tasks reconnect without a test."),"link-2"),
    pair(t("Describe a task"),t("Send your request below, or type gcx followed by your task in the linked Gemini chat."),"square-pen"),
    pair(t("Add instruction"),t("While working, send instructions for the current task. Use Add to queue for a separate task."),"corner-down-left"),
    pair(t("Task permissions"),t("Choose read only, ask before edits, or allow project edits for one task beside Send."),"shield-check"),
    info(t("Without a connection, submitted tasks wait locally until you connect."),"small")
  ], [btn(t("Got it"),"primary",()=>closeModal())]);
}
const applyTemplate = bindTemplate(document.body);
const drawUsage = setupUsage();
const drawTurnHistory = setupTurnHistory();
const chatRail = setupChatRail();


function buildGroups() {
  const byJob=new Map();
  for(const event of s.events) {
    if(!event.job)continue;
    if (!byJob.has(event.job)) byJob.set(event.job,{job:event.job,events:[],title:""});
    const g=byJob.get(event.job);
    g.events.push(event);g.at=event.at;g.latest=event.id;
    if(!g.title && event.role==="user" && !["Reply","Reviewed summary","Task instruction"].includes(event.kind)) g.title=event.text;
  }
  groups=Array.from(byJob.values()).sort((a,b)=>b.latest-a.latest);
  for (const group of groups) {
    if(group.job===s.job && s.goal) group.title=s.goal;
    const chat=chatRail.find(group.job);
    if(chat)group.title=chatRail.title(chat);
    // A page can start in the middle of a task. Never use report text as its title.
    group.title=(group.title||t("Task")).replace(/\s+/g," ").trim();
  }
}

function saveChatView(){
  chatViews.set(s.path,selected);
  if(entry.value.trim())chatDrafts.set(chatKey(selected),entry.value);
  else chatDrafts.delete(chatKey(selected));
}
function lastChat(){
  const saved=chatViews.get(s.path);
  if(saved===""||groups.some(g=>g.job===saved))return saved;
  return s.chatPending||groups.find(g=>isChat(g.job))?.job||"";
}
function changeView(chat,job,fromSnapshot=false){
  const modeChanged=chatMode!==chat;
  const mode=chat?"chat":"work";
  const sync=(s.inputMode||"work")!==mode;
  if(!modeChanged&&selected===job&&!sync)return;
  if(chatMode)saveChatView();
  else if(chat){
    workText=entry.value;
    workSelection=selected;
  }
  if(chat){
    entry.value=chatDrafts.get(chatKey(job))||"";
    chatDrafts.delete(chatKey(job));
  }else if(chatMode){
    entry.value=workText;
    workText="";
  }
  chatMode=chat;
  selected=job;
  if(sync||(modeChanged&&!fromSnapshot)){
    s.inputMode=mode;
    post("setMode",{mode});
  }
  lastFeed="";lastProjects="";
}
function selectTask(job,chat=isChat(job)) {
  if(saving)return;
  changeView(chat,job);
  render();
}
$("chatMode").onclick=()=>{
  if(!chatMode)selectTask(lastChat(),true);
  entry.focus();
};
$("workMode").onclick=()=>{
  if(chatMode)selectTask(workSelection,false);
  entry.focus();
};

function searchTasks() {
  if(chatMode)return chatRail.search();
  const q=el("input");q.id="query";q.placeholder=t("Search in {name}",{name:s.name});q.autocomplete="off";
  const list=el("div");list.id="results";
  function filter(){
    const value=q.value.trim().toLowerCase();
    const tasks=groups.filter(g=>!isChat(g.job));
    const items=tasks.filter(g=>!value || g.events.some(e=>eventText(e).toLowerCase().includes(value)));
    list.replaceChildren(...items.map(g=>option("message-square",g.title, new Date(g.at).toLocaleString(language),
      ()=>{closeModal();selectTask(g.job)},g.job===selected)));
    if(!items.length)list.append(info(tasks.length?t("No matching tasks."):t("No tasks in this project yet."),"empty-label"));
  }
  q.oninput=filter;
  q.onkeydown=e=>{if(e.key==="Enter"&&!e.isComposing)list.querySelector("button")?.click()};
  show(t("Search tasks"),[q,list]);
  filter();q.focus();
}
function desktopWait(p) {
  if(!p.waitingDesktop)return "";
  if(p.waitingForProject){
    const owner=s.projects.find(item=>item.folderName===p.waitingForProject);
    const name=owner?.name||p.waitingForProject;
    const project=name.length>30?name.slice(0,29)+"…":name;
    return t("Waiting for Gemini to finish its turn in {project}.",{project});
  }
  return p.connection==="Waiting for Gemini to finish the previous task."
    ?t("Waiting for Gemini to finish the previous task."):t("Waiting for Gemini to finish the current turn.");
}
function projectStatus(p) {
  const warn=p.paused||(!p.recovering&&(p.attention||["error","approve","question","held","visual"].includes(p.phase)));
  const waiting=!warn&&desktopWait(p);
  const label=p.paused?t("Paused"):p.recovering?t("Reconnecting…"):p.attention?t("Check connection"):
    waiting?t("Waiting for Gemini"):p.connecting?t("Connecting…"):
    p.queued?t("Queued"):p.active&&!p.linked?t("Not connected"):
    p.phase==="running"?"Codex":["sending","waiting","report"].includes(p.phase)?"Gemini":
    p.phase==="run"?t("Queued"):p.phase==="approve"?t("Review required"):
    ["question","held"].includes(p.phase)?t("Reply needed"):t(phases[p.phase]||"");
  const detail=waiting||(p.recovering||warn?label:p.queued?t("Waiting for a free slot"):
    p.executing?t(phases[p.phase]||label):label);
  return {label,detail,warn,color:warn?"warn":p.executing?"online":""};
}
function parallel(){
  const panel=el("section","project-list");
  panel.id="parallelPane";
  show(t("Parallel tasks"),[panel],[btn(t("New task"),"primary",newTask,"square-pen")]);
  refreshParallel();
}
function refreshParallel(){
  const panel=$("parallelPane");
  if(!modal.open||!panel)return;
  const key=JSON.stringify([s.projects,s.inUse,s.codexRunning,s.concurrency,!!s.autoConcurrency,language]);
  if(panel.dataset.state===key)return;
  const focus=document.activeElement?.dataset.project;
  panel.dataset.state=key;
  const rows=s.projects.filter(p=>p.active||p.connecting||p.recovering||p.attention||p.phase==="error");
  panel.replaceChildren(pair(t("Active projects"),t("Codex is working in {count} projects.",{count:s.codexRunning||0}),
    "workflow",el("strong","",(s.inUse||0)+" / "+(s.concurrency||3))),
    info(t(s.autoConcurrency?"Automatic limit of {limit} projects. Tasks in the same project run in order.":
      "Run up to {limit} projects at once. Tasks in the same project run in order.",{limit:s.concurrency||3}),"small"));
  if(!rows.length)panel.append(info(t("No active tasks."),"empty-label"));
  for(const p of rows){
    const status=projectStatus(p);
    const detail=status.detail+(p.codexModel?" · "+modelName(p.codexModel):"");
    const row=option("folder",p.name,detail+(p.queueCount?t(" · {count} queued",{count:p.queueCount}):""),
      ()=>{closeModal();if(p.current)selectTask(s.job);else requestProject(p.path)});
    row.title=p.path;
    row.dataset.project=p.path;
    if(p.active)appendTaskTime(row,p.taskSince);
    row.append(el("span","dot "+status.color),icon("chevron-right"));
    panel.append(row);
    if(focus===p.path)row.focus({preventScroll:true});
  }
}
// Sidebar preferences are local display choices. Filesystem paths always remain
// the original native values for navigation, locking and task dispatch.
const projectPref=(path,key)=>"project."+key+"."+path;
const projectAlias=p=>localStorage.getItem(projectPref(p.path,"name"))||p.folderName;
const pinTime=p=>Number(localStorage.getItem(projectPref(p.path,"pin"))||0);
const expandedProjects=new Set();
let nextProject=null;

function showProject(p,job=""){
  if(!p.current)return requestProject(p.path,false,job);
  if(job||!chatMode)selectTask(job||s.job||groups.find(g=>!isChat(g.job))?.job||"");
  if(!entry.disabled)entry.focus({preventScroll:true});
}
function projectRows(p){
  return (p.current?groups:(s.threads?.[p.path]?.items||[])).filter(g=>!isChat(g.job));
}
function deleteThread(p,g){
  const request={path:s.path,target:p.path,thread:g.job,latest:g.latest};
  const remove=btn(t("Delete conversation"),"danger",()=>{
    closeModal(false);
    post("deleteThread",request);
  });
  show(t("Delete this conversation?"),[
    pair(p.name,p.path,"folder"),
    detail(g.title||t("Task")),
    info(t("This permanently deletes the conversation from GCX. Project files and the original Gemini and Codex conversations are kept."),"small")
  ],[btn(t("Cancel"),"secondary",()=>closeModal()),remove]);
}
function projectCount(p){
  return s.threads?.[p.path]?.count??(p.current?groups.length:0);
}
function chatCountLabel(count){
  return count===1?t("1 chat"):t("{n} chats",{n:count});
}
function projectHistoryLabel(p,count){
  const tasks=s.threads?.[p.path]?.workCount;
  if(tasks==null||!tasks)return chatCountLabel(count);
  const label=tasks===1?t("1 task"):t("{n} tasks",{n:tasks});
  return count===tasks?label:label+" · "+chatCountLabel(count-tasks);
}
function savedChatDrafts(path){
  return [...chatDrafts.keys()].filter(key=>{
    const [project,job]=JSON.parse(key);
    return project===path&&job;
  });
}
function clearProjectHistory(p,count,newest){
  projectMenu.hidePopover();
  // Use the revision displayed in the menu, even if a newer state arrives
  // before the user confirms. The store checks it inside the write transaction.
  const request={path:s.path,target:p.path,count,latestJob:newest.job,latest:newest.latest};
  const cancel=btn(t("Cancel"),"secondary",()=>closeModal());
  const remove=btn(t("Clear history"),"danger",()=>{
    closeModal(false);
    post("clearProjectHistory",request);
  });
  const content=[
    pair(p.name+" · "+projectHistoryLabel(p,count),p.path,"folder"),
    info(t("GCX will delete all chats and work tasks in this project, including local images and file records. This cannot be undone."),"history-warning")
  ];
  if(savedChatDrafts(p.path).length)
    content.push(info(t("Other chats in this project have unsent drafts. Clearing history will delete those drafts too.")));
  content.push(info(t("Project memory, project files and the original conversations in Gemini and Codex will be kept."),"small"));
  show(t("Clear this project's chat history?"),content,[cancel,remove]);
  cancel.focus({preventScroll:true});
}
function alignRailMenu(menu,anchor){
  const r=anchor.getBoundingClientRect();
  menu.style.left=Math.max(8,Math.min(r.right+4,innerWidth-menu.offsetWidth-10))+"px";
  menu.style.top=Math.max(8,Math.min(r.top,innerHeight-menu.offsetHeight-10))+"px";
}
function refreshRail(){
  lastProjects="";
  drawProjects();
}
$("toggleProjects").onclick=()=>{
  folded=!folded;
  localStorage.setItem("projectsFolded",folded?"1":"0");
  refreshRail();
};
const optionsMenu=$("projectOptions"), projectMenu=$("projectDetails");
optionsMenu.addEventListener("beforetoggle",e=>{
  if(e.newState!=="open")return;
  function setting(label,checked,key,value){
    const row=btn(label,"menu-option",()=>{
      prefs[key]=value;
      localStorage.setItem(key,String(value));
      optionsMenu.hidePopover();
      refreshRail();
    });
    row.setAttribute("aria-pressed",String(checked));
    if(checked)row.append(icon("check"));
    return row;
  }
  optionsMenu.replaceChildren(el("div","menu-label",t("Sort projects")),
    setting(t("Recent activity"),!prefs.byName,"byName",false),
    setting(t("Project name"),prefs.byName,"byName",true),el("hr"),
    setting(t("Show tasks under projects"),prefs.showTasks,"showTasks",!prefs.showTasks));
  requestAnimationFrame(()=>alignRailMenu(optionsMenu,$("toggleProjects").parentElement));
});
function editProject(p){
  projectMenu.hidePopover();
  const name=el("input");
  name.id="projectAlias";
  name.maxLength=80;
  name.value=p.name;
  name.placeholder=p.folderName;
  const label=el("label","caption",t("Project name"));
  label.htmlFor=name.id;
  const save=btn(t("Save"),"primary",()=>{
    const alias=name.value.trim();
    const key=projectPref(p.path,"name");
    if(!alias||alias===p.folderName)localStorage.removeItem(key);
    else localStorage.setItem(key,alias);
    for(const project of s.projects)project.name=projectAlias(project);
    s.name=s.projects.find(item=>item.current).name;
    closeModal();
    render();
  });
  name.onkeydown=e=>{if(e.key==="Enter"&&!e.isComposing)save.click()};
  show(t("Edit project"),[label,name,pair(t("Project folder"),p.path,"folder"),
    info(t("This name only appears in GCX. Leave it empty to use the folder name."),"small")],
    [btn(t("Cancel"),"secondary",()=>closeModal()),save]);
  name.focus();name.select();
}
function openProjectFolder(p){
  if(projectMenu.matches(":popover-open"))projectMenu.hidePopover();
  post("openProjectFolder",{target:p.path});
}
function projectFolderButton(p,glyph){
  const folder=smallIcon(glyph,t("Open {path} in File Explorer",{path:p.path}),()=>openProjectFolder(p));
  folder.classList.add("project-folder");
  return folder;
}
function projectDetails(p,line){
  const pinned=!!pinTime(p);
  const pin=smallIcon("pin",pinned?t("Unpin project"):t("Pin project"),()=>{
    const key=projectPref(p.path,"pin");
    if(pinned)localStorage.removeItem(key);
    else localStorage.setItem(key,String(Date.now()));
    projectMenu.hidePopover();
    refreshRail();
    if(!pinned)$("projects").scrollTop=0;
  });
  pin.setAttribute("aria-pressed",String(pinned));
  const heading=el("div","menu-heading");
  heading.append(projectFolderButton(p,"folder"),el("strong","truncate",p.name),pin);
  heading.title=p.name;
  const count=projectCount(p);
  const chats=el("div","menu-count");
  chats.append(icon("message-square"),document.createTextNode(projectHistoryLabel(p,count)));
  const history=s.threads?.[p.path];
  const newest=history?.newest||history?.items[0]||projectRows(p)[0];
  const busy=p.active||p.chatPending||p.queueCount||(p.current&&(s.active||s.chatPending||s.queue?.length));
  const clear=btn(t("Clear chat history"),"menu-clear-history",()=>clearProjectHistory(p,count,newest),"trash");
  clear.setAttribute("aria-haspopup","dialog");
  clear.disabled=!count||!newest||!!busy;
  if(busy)clear.title=t("Finish or stop active chats and tasks and empty the queue before clearing history.");
  const folderRow=el("div","menu-folder-row");
  const path=btn("","menu-path",()=>openProjectFolder(p),"folder");
  const label=el("span","",p.path);
  path.append(label,icon("arrow-up-right"));
  path.title=t("Open {path} in File Explorer",{path:p.path});
  path.setAttribute("aria-label",path.title);
  const copy=smallIcon("copy",t("Copy folder path"),async()=>{
    try{await navigator.clipboard.writeText(p.path);toast(t("Copied"));projectMenu.hidePopover()}
    catch{const range=document.createRange();range.selectNodeContents(label);
      const selection=window.getSelection();selection.removeAllRanges();selection.addRange(range);toast(t("Select the text and press Ctrl+C."))}
  });
  folderRow.append(path,copy);
  projectMenu.replaceChildren(heading,chats,el("hr"),folderRow,el("hr"),
    btn(t("Edit project"),"menu-edit",()=>editProject(p),"settings"),clear);
  projectMenu.showPopover();
  alignRailMenu(projectMenu,line);
  pin.focus({preventScroll:true});
}
function drawProjects() {
  $("slotCount").textContent=(s.inUse||0)+" / "+(s.concurrency||3);
  $("parallel").classList.toggle("in-use",!!s.inUse);
  $("slotCount").title=s.autoConcurrency?t("Automatic"):"";
  if(modal.open)refreshAutoLimit();
  refreshParallel();
  const key=JSON.stringify([language,s.projects,s.threads,s.historyBefore,selected,folded,s.active,s.paused,s.linked,s.phase,s.queueReady,groups.map(g=>[g.job,g.latest,g.title])]);
  if(lastProjects===key)return;
  lastProjects=key;
  const rail=$("projects"), y=rail.scrollTop;
  $("toggleProjects").setAttribute("aria-expanded",String(!folded));
  rail.hidden=folded;
  rail.replaceChildren();
  if(folded)return;
  const latest=p=>s.threads?.[p.path]?.items[0]?.latest||0;
  const projects=[...s.projects].sort((a,b)=>pinTime(b)-pinTime(a)||
    (prefs.byName?a.name.localeCompare(b.name,language):latest(b)-latest(a)));
  for(const p of projects) {
    const line=el("div","project-line");
    const rows=projectRows(p),count=s.threads?.[p.path]?.workCount??projectCount(p);
    const b=btn("","project",()=>showProject(p));
    b.append(el("span","truncate",p.name));
    b.title=p.path;
    if(p.current)b.setAttribute("aria-current","true");
    if(pinTime(p))b.append(icon("pin","pinned"));
    if(p.active||p.attention||p.connecting||p.recovering||p.phase==="error"){
      const status=projectStatus(p);
      const badge=el("span","project-state");
      badge.append(el("span","dot "+status.color));
      b.append(badge);
      b.title+=" · "+status.detail;
      b.setAttribute("aria-label",p.name+" · "+status.detail);
    }
    const more=smallIcon("ellipsis",t("Project details"),()=>projectDetails(p,line));
    more.setAttribute("aria-controls","projectDetails");
    const create=smallIcon("square-pen",chatMode?t("New chat in {name}",{name:p.name}):t("New task in {name}",{name:p.name}),()=>requestProject(p.path,true));
    const actions=el("div","project-actions");
    actions.append(more,create);
    line.append(projectFolderButton(p,"folder-open"),b,actions);
    rail.append(line);
    if(!prefs.showTasks)continue;
    const readKey=projectPref(p.path,"seen");
    const last=latest(p);
    if(p.current&&last&&selected===rows[0]?.job)localStorage.setItem(readKey,String(last));
    const unread=last>Number(localStorage.getItem(readKey)||0)&&!p.current&&p.phase==="done";
    const expanded=p.current&&expandedProjects.has(p.path);
    const visible=expanded?rows:rows.slice(0,3);
    if(p.current&&!expanded&&selected&&!visible.some(g=>g.job===selected)){
      const chosen=rows.find(g=>g.job===selected);
      if(chosen)visible.push(chosen);
    }
    for(const g of visible){
      const active=p.current&&g.job===selected;
      const row=btn("","task"+(active?" selected":""),()=>showProject(p,g.job));
      const title=g.title||t("Task");
      row.append(el("span","truncate",title));
      row.title=title;
      if(active)row.setAttribute("aria-current","page");
      if(g===rows[0]&&unread){
        const dot=el("span","dot unread");
        dot.title=t("New result");
        row.append(dot);
      }
      const locked=p.current?g.job===s.job&&(s.active||s.queueReady):
        p.active&&(p.workJob?g.job===p.workJob:g===rows[0]);
      const remove=smallIcon("trash",locked?t("Finish or stop this task before deleting the conversation."):
        t("Delete {name}",{name:title}),()=>deleteThread(p,g));
      remove.disabled=!!locked;
      remove.classList.add("delete-thread");
      remove.setAttribute("aria-haspopup","dialog");
      const item=el("div","task-line");
      item.append(row,remove);
      rail.append(item);
    }
    if(p.current&&s.historyBefore&&count&&(expanded||count<=3)){
      const before=s.historyBefore;
      rail.append(btn(t("Load earlier history"),"more-tasks load-history",()=>{
        expandedProjects.add(p.path);
        post("loadOlder",{path:p.path,before});
      }));
    }
    if(count>3){
      const expand=btn(expanded?t("Show less"):t("Show more"),"more-tasks",()=>{
        if(expanded)expandedProjects.delete(p.path);
        else expandedProjects.add(p.path);
        if(p.current)refreshRail();
        else showProject(p);
      });
      rail.append(expand);
    }
  }
  rail.scrollTop=y;
}
const phases = {
  queued:"Queued",sending:"Sending",waiting:"Gemini is planning",approve:"Review required",
  run:"Waiting for Codex",running:"Codex is working",report:"Ready to report",
  question:"Your input is needed",held:"Review the report",visual:"Submit report",done:"Completed",cancelled:"Cancelled",error:"Needs attention"
};
function phaseLabel(){
  if(s.cancel_after)return t("Stopping");
  if(s.paused)return t("Paused");
  if(s.recovering)return connectionLabel();
  if(s.phase==="question"&&s.proposal)return t("Review proposal");
  if(s.active && desktopWait(s))return t("Waiting for Gemini");
  if(s.waitingSlot)return s.nested?t("Waiting for a related project"):t("Waiting for a free slot");
  if(s.phase==="running" && s.outputRevision)return t("Waiting for the Codex report");
  if(s.phase==="waiting"){
    if(s.rechecking)return t("Checking the original reply");
    if(s.confirming)return t("Checking delivery in Gemini");
    if(["codex","manual"].includes(s.payloadSource))return t("Gemini is reviewing the result");
    if(s.payloadSource==="user")return t("Gemini is reading your reply");
  }
  if(s.phase==="sending" && ["codex","manual"].includes(s.payloadSource))return t("Sending the result to Gemini");
  return t(phases[s.phase]||"");
}
function eventText(ev) {
  return ev.role==="system"||ev.role==="issue" ? statusText(ev.text) : ev.text;
}
function drawFeed(group) {
  const finished=!!group && (group.job!==s.job || s.phase==="done");
  const approving=group?.job===s.job && s.phase==="approve";
  const pending=group&&isChat(group.job)&&s.chatPending===group.job;
  const rereading=(pending||(s.recovering&&s.canRecheck&&group?.job===s.job))&&group?.events.at(-1)?.role==="issue";
  const key=JSON.stringify([language,s.path,group?.job,group?.events[0]?.id,group?.events.at(-1)?.id,finished,approving,rereading,
    group?.job===s.job?s.pendingInstructionIds:null,
    group&&isChat(group.job)?group.events.at(-1)?.text?.length:null,
    group?.job===s.job && s.phase==="running"?[s.step,s.outputRevision,s.expectedFile]:null,
    group?.events.findLast(e=>e.codexModel)?.codexModel]);
  const scroller=$("thread"),feed=$("feed");
  const preview=pending?s.chatPreview||"":"";
  if(lastFeed===key&&!pending&&!feed.querySelector(".chat-preview,.chat-progress"))return;
  const follow=!lastFeed || scroller.scrollHeight-scroller.scrollTop-scroller.clientHeight<90;
  if(lastFeed===key){
    replies.updateChatActivity(feed,pending?s:null);
    replies.updatePreview(feed,preview);
    if(follow)requestAnimationFrame(()=>scroller.scrollTop=scroller.scrollHeight);
    return;
  }
  const opened=new Set(Array.from(feed.querySelectorAll("details[open]"),node=>node.dataset.event));
  lastFeed=key;
  feed.replaceChildren();
  if(!group){
    replies.requestFiles(null);
    return drawTurnHistory();
  }
  let visible=group;
  if(rereading){
    const end=group.events.findLastIndex(ev=>ev.role!=="issue");
    visible={...group,events:group.events.slice(0,end+1)};
  }
  replies.render(feed,visible,finished,opened,approving);
  const chat=chatRail.find(group.job);
  if(chat&&group.events[0].id>chat.first){
    const earlier=btn(t("Load earlier messages"),"secondary earlier-messages",()=>{
      earlier.disabled=true;
      post("loadChatHistory",{thread:group.job});
    });
    feed.prepend(earlier);
  }
  if(pending)replies.updateChatActivity(feed,s,opened);
  if(preview)replies.updatePreview(feed,preview);
  replies.requestFiles(group);
  replies.requestImages(group);
  if(follow)requestAnimationFrame(()=>scroller.scrollTop=scroller.scrollHeight);
  drawTurnHistory();
}
function resize() {
  entry.style.height="auto";
  entry.style.height=Math.max(52,entry.scrollHeight)+"px";
  if(composerProject.matches(":popover-open"))positionProjectMenu();
  positionPicker();
}
function send(intent="") {
  if(chatMode&&s?.chatPending)return;
  if(!s||saving||entry.disabled||$("composer").hidden||modal.open)return;
  const confirmPlan=intent==="confirmPlan";
  if(confirmPlan){
    if(chatMode||!s.proposal||s.phase!=="question"||s.paused||selected!==s.job)return;
  }else{
    if(!entry.value.trim()||(intent&&!working()))return;
    if(working() ? intent!=="queue"&&!canSteer() : $("send").disabled)return;
  }
  if(entry.value.length>2800)return warn(t("Shorten the message to 2,800 characters."));
  if(working()&&intent!=="queue"&&draftJob!==null&&draftJob!==s.job){
    const {path,job}=s, text=entry.value;
    return confirmBox(t("Add this draft to the new task?"),[
      info(t("The previous task ended while you were writing. Check the current task before sending.")),
      detail(s.goal||$("pageTitle").textContent)
    ],t("Add instruction"),()=>{
      if(s.path!==path||s.job!==job||entry.value!==text||!canSteer())
        return warn(t("This task changed. Check its current state before continuing."));
      draftJob=job;
      send("steer");
    });
  }
  saving=true;
  if(chatMode)post("chatSubmit",{thread:selected,text:entry.value,chatModel:s.chatModel||""});
  else if(replyMode(s))post("reply",{text:entry.value.trim()?entry.value:t("Proceed with the recommended approach."),
    tag:s.tag??null,step:s.step??null,...(confirmPlan?{confirmPlan:true}:{})});
  else if(working()&&intent!=="queue")post("steer",{text:entry.value});
  else post(queueMode()?"queue":"submit",{text:entry.value,permission:draftAccess,model:nextModel(),
    execution:nextExecution(),...collaboration.submission()});
  updateComposer();
}
function elapsed(start) {
  const seconds=Math.max(0,Math.floor((Date.now()-start)/1000));
  const pad=n=>String(n).padStart(2,"0");
  const m=Math.floor(seconds/60);
  return (m>=60?Math.floor(m/60)+":"+pad(m%60):m)+":"+pad(seconds%60);
}
function updateTime(clock){
  if(clock.classList.contains("chat-elapsed")){
    const seconds=Math.max(0,Math.floor((Date.now()-Number(clock.dataset.start))/1000));
    clock.textContent=t("{s}s",{s:seconds});
    return;
  }
  clock.textContent=elapsed(Number(clock.dataset.start));
  if(clock.dataset.phase){
    const time=elapsed(Number(clock.dataset.phase));
    clock.parentNode.title=t("Current stage · {time}",{time});
    const step=clock.closest("#actionBar")?.querySelector(".step-time");
    if(step)step.textContent=time;
  }
}
// Share one clock across the current task and visible parallel tasks.
let clockTimer;
function tickClocks(){
  const clocks=document.querySelectorAll("#actionBar .task-time time,dialog[open] .task-time time,.chat-elapsed");
  if(!clocks.length){
    clearInterval(clockTimer);
    clockTimer=null;
  }else clocks.forEach(updateTime);
}
function appendTaskTime(parent,since,phaseSince){
  const start=Date.parse(since);
  if(!Number.isFinite(start))return;
  const wrap=el("div","task-time"), clock=el("time");
  wrap.setAttribute("aria-live","off");
  clock.dataset.start=start;
  if(Number.isFinite(Date.parse(phaseSince)))clock.dataset.phase=Date.parse(phaseSince);
  wrap.append(icon("clock"),t("Elapsed"),clock);
  parent.append(wrap);
  startClock(clock);
}
function startClock(clock){
  updateTime(clock);
  if(!clockTimer)clockTimer=setInterval(tickClocks,1000);
}
function showTaskProgress(){
  const bar=$("actionBar");
  if(bar.hidden){
    actionRow(phaseLabel(),null,null,"message-square");
    bar.classList.add("progress");
  }
  const status=bar.querySelector("span");
  if(s.phase==="running"){
    if(s.step && s.phaseSince && bar.classList.contains("progress") && !s.cancel_after)
      status.append(el("small","step-time"));
    const requested=s.requestedCodex;
    const label=s.codexModel?modelName(s.codexModel):requested?
      t("{model} (requested)",{model:[requested.model||s.codexDefault?.name||"Codex",requested.effort].filter(Boolean).join(" · ")}):
      s.codexDefault?t("{model} (default)",{model:modelName(s.codexDefault)}):t("Model unconfirmed");
    const model=el("small","run-model",label);
    model.title=s.codexModel?t("Session model · {model}",{model:modelDescription(s.codexModel)}):codexPreference();
    status.append(model);
  }else if(["waiting","sending"].includes(s.phase)&&s.model&&bar.classList.contains("progress")){
    status.append(el("small","run-model",s.model));
  }
  appendTaskTime(bar,s.taskSince||s.phaseSince,s.phaseSince);
}
function actionRow(message, label, action, name, spin=false) {
  const bar=$("actionBar");bar.hidden=false;
  bar.classList.toggle("progress",spin&&!label);
  bar.replaceChildren(icon(name,spin?"spin":""),el("span","",message));
  if(label)bar.append(btn(label,"primary",action));
}
function displayQueue(hidden) {
  const list=$("upNext"), items=s.queue||[];
  list.hidden=hidden||!items.length;
  if(list.hidden)return;
  const key=JSON.stringify([language,s.path,items]);
  if(list.dataset.key===key)return;
  list.dataset.key=key;
  list.replaceChildren(...items.map((item,index)=>{
    const row=el("div","pending");
    const access=accessOptions()[item.permission]||accessOptions().ask;
    row.dataset.access=item.permission;
    const choice=item.execution||executionDefaults;
    row.title=[item.model||"Neon",executionName(choice),strategyName(choice),access.title,item.text].join(" · ");
    row.append(el("span","position",t("Queued {n}",{n:index+1})),icon(access.icon),
      el("span","truncate",item.text),smallIcon("x",t("Remove from queue"),()=>post("unqueue",{id:item.id})));
    return row;
  }));
}
function review() {
  const {tag,job,phase,request,path}=s;
  confirmBox(t("Allow this edit?"),[
    pair(t("Project"),path,"folder"),detail(request),
    info(t("Codex can change files in this workspace for this step only. The next edit needs a new approval."),"small")
  ],t("Allow this step"),()=>post("approve",{tag,job,phase,path}));
}
function askCancel(){
  if(chatMode||!s.active||selected!==s.job||s.cancel_after)return;
  const {job,path}=s;
  confirmBox(t("Cancel this task?"),[
    info(t("The current request will finish. Later steps will stop, and existing edits will be kept."))
  ],t("Cancel task"),()=>{
    if(s.path!==path||s.job!==job||!s.active||s.cancel_after)return;
    post("cancel",{job,path});
  },true);
}
function updateWorkControls(hasText){
  const live=!chatMode&&s.active&&selected===s.job;
  // When a question needs an answer, keep the regular submit arrow and
  // provide a separate stop button next to it.
  $("cancel").hidden=!live||!replyMode(s)||!!s.cancel_after;
  $("cancel").disabled=saving;
  $("workSend").hidden=!working();
  if(!working())return;
  // Keep Stop available without displacing the draft or duplicating the arrow.
  $("stopDraft").hidden=!hasText||!!s.cancel_after;
  $("stopDraft").disabled=saving;
  const queue=$("queueTask");
  queue.disabled=saving||!hasText;
  queue.title=t("Your next task will run after this one finishes.");
  const pending=s.pendingInstructions||0;
  const hint=s.cancel_after?t("Stopping…"):
    !canSteer()?t("Use Add to queue for a separate task."):
    hasText?t("{key} to send an instruction",{key:prefs.enter?"Enter":"Ctrl + Enter"}):
    pending?t("{n} pending · Applies at the next step",{n:pending}):
    s.paused?t("Instructions apply when you resume."):
    t("Instructions apply at the next step.");
  if($("workHint").textContent!==hint)$("workHint").textContent=hint;
}
function updateChatComposer(){
  displayQueue(true);
  const provider=$("chatProvider"),model=chatModelName(s.chatModel||s.chatLiveModel);
  $("chatModelLabel").textContent=model;
  provider.disabled=saving||s.busy==="connectChat";
  provider.title=[t("Gemini chat model"),model,!s.chatModel&&s.chatLiveModel?t("Client default"):""].filter(Boolean).join(" · ");
  provider.setAttribute("aria-label",provider.title);
  $("composer").hidden=entry.disabled=false;
  entry.readOnly=saving;
  const pending=!!s.chatPending&&s.chatPending===selected;
  entry.placeholder=pending?t("Type your next message…"):t("Message Gemini…");
  $("prompts").hidden=true;
  const send=$("send");
  if(pending){
    send.dataset.do="stopChat";
    send.disabled=!!s.chatStopping;
    const reading=s.chatReading;
    send.title=s.chatStopping?t("Stopping…"):reading?t("Stop reading"):t("Stop generating");
  }else{
    send.disabled=saving||!!s.chatPending||s.busy==="connectChat"||!entry.value.trim();
    send.title=t("Send to Gemini")+(prefs.enter?" (Enter)":" (Ctrl+Enter)");
  }
  send.setAttribute("aria-label",send.title);
  const bar=$("actionBar");
  bar.hidden=true;
  bar.replaceChildren();
  const note=$("footnote");
  note.hidden=false;
  note.textContent=t("Only your message goes to Gemini. Codex stays off.");
  if(s.busy==="connectChat"){
    actionRow(t("Opening Gemini Chat…"),null,null,"loader-circle",true);
  }else if(s.chatPending&&!pending){
    const thread=s.chatPending;
    note.replaceChildren(t("Another chat is active."),btn(t("View chat"),"",()=>selectTask(thread)));
  }else if(!s.chatPending&&selected){
    const last=groups.find(g=>g.job===selected)?.events.at(-1);
    if(last?.role==="issue"){
      const thread=selected;
      const recheck=()=>post("recheckChat",{thread,latest:last.id});
      const match=s.chatMatch;
      if(last.notSent){
        actionRow(t("Gemini did not receive this message."),t("Send again"),()=>{
          lastFeed="";
          post("retryChat",{thread,latest:last.id});
        },"history");
      }else if(match?.thread===thread && match.latest===last.id){
        const path=s.path;
        actionRow(t("Check the chat before continuing."),t("Review chat"),()=>{
          confirmBox(t("Is this the original Gemini chat?"),[
            info(t("The question matches, but GCX could not verify the first send. Check the open chat in Gemini. Future messages will go to this chat.")),
            pair(match.title||t("New chat"),t("Chat ID ending in {id}",{id:match.reference}),"message-square")
          ],t("Confirm and read"),()=>post("recheckChat",{path,thread,latest:last.id,match:match.token}));
        },"history");
        note.replaceChildren(btn(t("Read reply again"),"",recheck));
      }else if(last.chatTrace?.at(-1)[0]==="stopped")
        note.replaceChildren(btn(t("Read reply again"),"",recheck));
      else actionRow(t("Check the original Gemini reply without resending."),t("Read reply again"),recheck,"history");
    }
  }
  resize();
}
function updateComposer() {
  if(!s)return;
  document.body.classList.toggle("chat-mode",chatMode);
  $("chatMode").setAttribute("aria-pressed",String(chatMode));
  $("workMode").setAttribute("aria-pressed",String(!chatMode));
  $("chatMode").disabled=$("workMode").disabled=saving||s.busy==="connectChat";
  $("chatProvider").hidden=!chatMode;
  collaboration.update();
  $("import").hidden=chatMode||!!s.active;
  for(const id of ["modelChoice","codexChoice","strategyChoice","rights"])$(id).hidden=chatMode;
  $("projectChoice").disabled=!canSwitch();
  entry.setAttribute("aria-label",chatMode?t("Message Gemini…"):t("Task description"));
  $("send").dataset.do="send";
  const hasText=!!entry.value.trim();
  updateWorkControls(hasText);
  if(chatMode)return updateChatComposer();
  const history=selected && selected!==s.job;
  const busy=!!(s.busy||s.recovering);
  const waiting=desktopWait(s);
  const showReply=replyMode(s)&&!s.paused;
  const proposal=showReply&&s.phase==="question"&&s.proposal;
  const ready=!history;
  const queue=queueMode();
  displayQueue(!ready);
  $("composer").hidden=!ready;
  entry.disabled=!ready;
  entry.readOnly=saving;
  entry.placeholder=proposal?t("Ask a question, combine options or describe your changes…"):
      s.phase==="question"?t("Reply to Gemini…"):s.phase==="held"?t("Enter a summary that is safe to share…"):
      queue?t("Add the next task to the queue…"):
      selected?t("Describe a follow-up task…"):t("Describe a task for Gemini and Codex…");
  const sendButton=$("send");
  const autoConnect=!s.linked&&s.autoConnectEnabled;
  if(working()){
    if(canSteer()){
      entry.placeholder=t("Add instructions for this task…");
      entry.setAttribute("aria-label",t("Add instruction"));
    }
    if(hasText&&!s.cancel_after){
      sendButton.dataset.do="steerTask";
      sendButton.disabled=saving||!canSteer();
      sendButton.title=canSteer()?t("Send instruction"):t("Use Add to queue for a separate task.");
    }else{
      sendButton.dataset.do="stopWork";
      sendButton.disabled=saving||!!s.cancel_after;
      sendButton.title=s.cancel_after?t("Stopping…"):t("Stop task");
    }
  }else{
    sendButton.disabled=entry.disabled||saving||s.importing||!hasText||(replyMode(s)&&s.paused);
    sendButton.title=(proposal?t("Continue discussion"):queue?t("Add to queue"):s.linked?t("Send"):autoConnect?t("Connect and send"):t("Queue locally"))+(prefs.enter?" (Enter)":" (Ctrl+Enter)");
  }
  sendButton.setAttribute("aria-label",sendButton.title);
  $("prompts").hidden=!prefs.prompts||!!selected||hasText||$("composer").classList.contains("expanded");
  $("import").disabled=s.importing||s.active||saving;
  $("import").replaceChildren(s.importing?icon("loader-circle","spin"):icon("plus"));
  updateAccess();
  $("actionBar").hidden=true;
  $("actionBar").replaceChildren();
  if(history){
    if(s.active)actionRow(t("You’re viewing an earlier task."),t("Current task"),()=>selectTask(s.job),"history");
    else actionRow(t("This task is in your history."),t("New task"),newTask,"history");
  } else if(s.recovering&&!s.paused&&!s.cancel_after){
    actionRow(recoveryMessage(),null,null,"loader-circle",true);
  } else if(s.canSubmitReport && selected===s.job && s.phase==="error"){
    const {path,job,phase,tag}=s;
    if(busy)actionRow(waiting||connectionLabel(),null,null,"loader-circle",true);
    else actionRow(t("Codex finished. Send the saved report for review without running Codex again."),
      t("Submit report"),()=>post("submitReport",{path,job,phase,tag}),"list-checks");
  } else if(s.canRecheck && selected===s.job && s.phase==="error"){
    const {path,job,phase,tag}=s;
    if(busy)actionRow(waiting||connectionLabel(),null,null,"loader-circle",true);
    else actionRow(s.linked?t("Continue from the original reply without resending."):t("Reconnect and check the original reply without resending."),t("Check and continue"),
      ()=>post("recheck",{path,job,phase,tag}),"clock");
    if(!busy && s.queue?.length){
      const id=s.queue[0].id;
      $("actionBar").append(btn(t("Start next task"),"secondary",()=>post("startNext",{id,path,job,phase})));
    }
  } else if(proposal){
    const turn=replyTurn(s),path=s.path;
    actionRow(t("Send a message to keep discussing"),hasText?t("Proceed with my changes"):t("Use recommendation"),
      ()=>{if(path===s.path&&turn===replyTurn(s))send("confirmPlan")},"message-square");
    $("actionBar").querySelector("button").disabled=saving;
  } else if(s.phase==="held"&&!s.paused){
    actionRow(t("Step {step} finished. The report is still local.",{step:s.step}),
      s.previewAvailable?t("View local report"):null,()=>post("previewReport",{step:s.step}),"circle-alert");
  } else if(s.active&&!showReply) {
    if(s.cancel_after)actionRow(t("Finishing the current request before stopping…"),null,null,"loader-circle",true);
    else if(s.paused)actionRow(t("Task paused."),t("Resume"),()=>post("resume"),"pause");
    else if(s.phase==="approve")actionRow(t("Codex needs permission to edit this project."),t("Review edit"),review,"shield-check");
    else if(s.phase==="visual"){
      const {path,job,phase,tag,visualBatch:batch}=s;
      actionRow(t("This saved report is still local. Submit the text to Gemini without images."),
        t("Submit report"),()=>post("confirmVisual",{path,job,phase,tag,batch,positions:[],images:[]}),"list-checks");
    }
    else if(s.phase==="sending"&&s.sendingPictures)
      actionRow(t("Attaching images in Gemini. Leave the file picker open while GCX checks them."),null,null,"loader-circle",true);
    else if(waiting)actionRow(waiting,null,null,"clock");
    else if(connecting())actionRow(s.phase==="waiting"?t("Reconnecting to read the original reply. GCX won’t resend your request."):
      t("Connecting to Gemini. Your task will start automatically."),null,null,"loader-circle",true);
    else if(s.watchReason)actionRow(t("GCX checks every 5 seconds while idle. It won’t send or clear your draft."),
      t("Reconnect"),()=>post("reconnect"),"link-2");
    else if(!s.linked&&s.savedChat&&!busy)actionRow(s.phase==="queued"?t("Your task is queued locally."):
      t("Your task is saved."),t("Reconnect"),()=>post("reconnect"),"link-2");
    else if(!s.linked)actionRow(s.phase==="queued"?t("Queued locally. Connect Gemini to start."):t("Reconnect Gemini to continue."),busy?t("Connecting…"):t("Connect Gemini"),services,"link-2");
    else if(s.phase==="waiting" && s.confirming && !s.rechecking)
      actionRow(t("Checking delivery. If it stalls, bring Gemini forward. No need to send again."),null,null,"loader-circle",true);
    else {
      actionRow(phaseLabel()+(s.step?t(" · Step {step}",{step:s.step}):""),null,null,"loader-circle",true);
    }
  } else if(!s.active && s.queue?.length && !s.queueReady) {
    const id=s.queue[0].id;
    actionRow(t("Queue paused."),t("Start next task"),()=>post("startNext",{id}),"pause");
  }
  if(s.active&&!history)showTaskProgress();
  const note=$("footnote");
  const text=entry.value.trim();
  note.hidden=!!working()||!ready||(!text&&!selected);
  if(!note.hidden){
    note.textContent=queue?(s.paused||s.cancel_after||(!s.active&&!s.queueReady)?t("New requests stay in the queue until you continue."):
        prefs.enter?t("Enter to queue  ·  Shift + Enter for a new line"):t("Ctrl + Enter to queue")):
      proposal?t("{key} continues the discussion. Confirming a plan keeps your edit permissions.",{key:prefs.enter?"Enter":"Ctrl + Enter"}):
      s.phase==="held"?(s.previewAvailable?t("Only the summary you enter will go to Gemini."):t("Check the report in /cx before sharing a summary.")):
      s.recovering||(selected===s.job&&s.canRecheck)?t("New requests are separate tasks."):
      connecting()?waiting||t("Connecting to Gemini. Your task will start automatically."):
      autoConnect?t("GCX will connect to Gemini when you submit."):
      !s.linked?t("Offline · Sending will queue this task until you connect Gemini."):
      text.length>2500?t("{n} / 2,800 characters",{n:entry.value.length}):
      prefs.enter?t("Enter to send  ·  Shift + Enter for a new line"):t("Ctrl + Enter to send");
  }
  resize();
}
function render(){
  if(!s)return;
  document.body.classList.toggle("collapsed",prefs.collapsed);
  const group=groups.find(g=>g.job===selected);
  if(!group)selected="";
  const viewing=!!selected, live=viewing&&s.job===selected;
  document.body.classList.toggle("thread-mode",viewing);
  $("welcome").querySelector("h1").textContent=chatMode?t("Ask Gemini anything"):t("What should we work on?");
  $("newLabel").textContent=chatMode?t("New chat"):t("New task");
  $("searchLabel").textContent=chatMode?t("Search chats"):t("Search tasks");
  $("new").classList.toggle("active",!viewing);
  $("pageTitle").hidden=!viewing;
  $("name").textContent=s.name;
  $("projectChoice").title=t("Current project")+" · "+s.path;
  $("projectChoice").setAttribute("aria-label",t("Current project")+" · "+s.name);
  $("currentFolderName").textContent=s.name;
  $("currentFolderPath").textContent=$("currentFolder").title=s.path;
  $("threadPane").hidden=!viewing;
  $("pageTitle").textContent=group?.title||"";
  $("pageTitle").title=$("pageTitle").textContent;
  $("jobStatus").hidden=!live;
  // File checks may finish after this update. Only the task controls the header.
  $("jobStatus").dataset.phase=s.phase;
  $("jobStatus").textContent=live && s.phase==="error" && replies.interrupted(group.events.at(-1))
    ? t("Execution interrupted") : phaseLabel();
  $("returnLive").hidden=!s.active||live;
  $("connectionDot").className="dot "+(chatMode?(s.chatLinked?"online":""):s.recovering?"":s.error?"warn":s.linked?"online":"");
  $("connectionLabel").textContent=connectionLabel();
  $("serviceLink").title=chatMode?t("Chat directly with Gemini"):t("Manage Gemini connection");
  drawUsage();
  refreshServices();
  const notice=$("notice"); notice.hidden=chatMode||!s.error||!!s.recovering;
  if(!notice.hidden) {
    notice.replaceChildren(icon("circle-alert"),el("span","",connectionIssue()));
    if(!s.linked&&!s.busy&&s.savedChat&&!(live&&(s.canRecheck||s.active)))notice.append(btn(t("Reconnect"),"secondary",()=>post("reconnect")));
    if(!s.linked)notice.append(smallIcon("x",t("Dismiss"),()=>post("clearError")));
  }
  drawProjects();chatRail.draw();drawFeed(group);updateComposer();
}
function update(data) {
  const firstView=!s;
  if(modal.dataset.progress && (data.path!==s?.path || data.job!==s?.job))closeModal(false);
  if(modal.dataset.image && (data.path!==s?.path || data.job!==s?.job))closeModal(false);
  if(modal.dataset.preview && (data.phase!=="held"||data.job!==s?.job||data.step!==s?.step))closeModal(false);
  const switched=s && s.path!==data.path;
  const projectChanged=s?.path!==data.path;
  const newTaskArrived=s?.job!==data.job;
  if(switched&&chatMode){
    saveChatView();
    entry.value=workText;
    workText="";
    chatMode=false;
  }
  switchWorkDraft(data);
  if(newTaskArrived||projectChanged||replyMode(s)!==replyMode(data)) {
    if(openPicker)openPicker.panel.hidePopover();
    if(modal.open&&modal.querySelector(".permission-list"))closeModal(false);
  }
  if(projectChanged) {
    if(projectMenu.matches(":popover-open"))projectMenu.hidePopover();
    if($("chatDetails").matches(":popover-open"))$("chatDetails").hidePopover();
    if(composerProject.matches(":popover-open"))composerProject.hidePopover();
    if(modal.open)closeModal(false);
    saving=false;lastFeed="";lastProjects="";
    $("composer").classList.remove("expanded");
    updateExpandLabel();
  }
  s=data;
  chatRail.sync(data.chatIndex);
  for(const p of s.projects){
    p.folderName=p.name;
    p.name=projectAlias(p);
  }
  s.name=s.projects.find(p=>p.current)?.name||s.name;
  const navigation=nextProject?.target===s.path&&(switched||
    nextProject.job&&data.events.some(e=>e.job===nextProject.job))?nextProject:null;
  if(projectChanged||navigation)nextProject=null;
  if((newTaskArrived&&data.job)||projectChanged){
    const job=s.active||s.canRecheck||s.canSubmitReport||((!projectChanged||switched)&&s.job)?s.job:"";
    if(chatMode)workSelection=job;
    else selected=job;
  }
  buildGroups();
  if(selected&&!groups.some(g=>g.job===selected))selected=!chatMode&&s.active?s.job:"";
  if(projectChanged||navigation?.job){
    const target=navigation?.job||(firstView&&data.initialTask);
    if(target)changeView(isChat(target),groups.some(g=>g.job===target)?target:"",true);
    else if(data.inputMode==="chat")changeView(true,lastChat(),true);
  }
  render();
  if(data.storageNotice){
    if(data.storageNotice.startsWith("error:"))warn(statusText(data.storageNotice.slice(6)));
    else toast(t(data.storageNotice));
  }
  if(navigation?.forTask)return useCurrentProject(true);
  if(projectChanged && !entry.disabled)entry.focus();
  if(switched&&entry.value)toast(t("Unsent draft restored"));
  onboarding.sync();
  updates.sync();
  localUpdate.sync();
}
function receive({data}) {
  if(collaboration.receive(data))return;
  switch(data.type){
    case "state": update(data);break;
    case "taskImages": replies.showImages(data);break;
    case "taskFiles": replies.showFiles(data);break;
    case "outputResult": replies.outputResult(data.status);break;
    case "imageSaveResult": replies.saveResult(data.status);break;
    case "error":nextProject=null;warn(statusText(data.message));break;
    case "toast":toast(statusText(data.message));break;
    case "historyCleared":
      expandedProjects.delete(data.path);
      chatViews.delete(data.path);
      for(const key of savedChatDrafts(data.path))chatDrafts.delete(key);
      localStorage.removeItem(projectPref(data.path,"seen"));
      if(data.path===s.path)workSelection="";
      toast(t("Project chat history cleared."));
      break;
    case "picked":requestProject(data.target,browseForTask);break;
    case "confirm":confirmLink(data);break;
    case "localReport":
      if(s?.phase!=="held"||s.job!==data.job||s.step!==data.step)break;
      show(t("Local report preview"),[
        info(t("This preview may contain private information. Check /cx for the full report."),"small"),
        detail(data.text)
      ],[btn(t("Write a summary"),"primary",()=>{closeModal();entry.focus()})]);
      modal.dataset.preview="true";
      break;
    case "chatSubmitted":
      if(chatMode&&data.path===s.path){
        if(entry.value===data.text)entry.value="";
        saving=false;
        selected=data.thread;
        chatRail.submitted();
        setExpanded(false);
        if(!modal.open)entry.focus({preventScroll:true});
      }
      break;
    case "instructionAdded":
      if(chatMode||data.path!==s.path||data.job!==s.job)break;
      if(entry.value===data.text){entry.value="";draftJob=null}
      saving=false;
      setExpanded(false);
      if(!modal.open&&!entry.disabled)entry.focus({preventScroll:true});
      break;
    case "instructionWithdrawn":
      if(data.path!==s.path||data.job!==s.job)break;
      if(canSteer()&&!saving&&!modal.open&&!entry.value.trim()){
        entry.value=data.text;
        draftJob=data.job;
        updateComposer();
        entry.focus({preventScroll:true});
        toast(t("Instruction withdrawn and restored to the input box."));
      }else toast(t("Instruction withdrawn."));
      break;
    case "submitted":
      if(data.taskSubmitted) {
        collaboration.clear(data.path);
        if(data.path!==s.path)break;
      }
      if(entry.value===data.text)entry.value="";
      // Keep the old selection until the matching state arrives. Selecting
      // a not-yet-rendered job temporarily disables the focused textarea.
      draftAccess="ask";draftJob=null;saving=false;
      setExpanded(false);
      if(!modal.open&&!entry.disabled)entry.focus({preventScroll:true});
      break;
    case "closeRequest":requestExit();break;
    case "startup":syncStartup(data);break;
    case "updateResult":updates.result(data);break;
    case "maintenance":localUpdate.receive(data);break;
    case "storageInfo":showStorage(data);break;
    case "storageConfirm":confirmStorage(data);break;
  }
}
function setExpanded(on) {
  $("composer").classList.toggle("expanded",on);
  $("growEntry").replaceChildren(icon(on?"minimize-2":"maximize-2"));
  updateExpandLabel();
  updateComposer();
}
function updateExpandLabel() {
  const on=$("composer").classList.contains("expanded");
  $("growEntry").title=on?t("Collapse editor"):t("Expand editor");
  $("growEntry").setAttribute("aria-label",$("growEntry").title);
}
const actions={
  sidebar:toggleSidebar,new:newTask,search:searchTasks,browse:()=>browseFolder(),
  services,settings,help,permissions,strategies,parallel,
  live:()=>selectTask(s.job),cancel:askCancel,
  dismiss:()=>closeModal(),import:()=>collaboration.reviewProgress(),send:()=>send(),
  stopWork:askCancel,steerTask:()=>send("steer"),queueTask:()=>send("queue"),
  stopChat:b=>{
    if(!chatMode||!selected||s.chatPending!==selected||s.chatStopping)return;
    b.disabled=true;
    post("stopChat",{thread:selected,started:s.chatStarted});
  },
  expand:()=>{setExpanded(!$("composer").classList.contains("expanded"));entry.focus()},
  sample:b=>{entry.value=b.dataset.prompt;entry.focus();updateComposer()}
};
document.addEventListener("click",e=>{
  const b=e.target.closest("[data-do]");
  if(s&&b&&!b.disabled)actions[b.dataset.do](b);
});
entry.addEventListener("input",()=>{
  if(!chatMode&&!replyMode(s)){
    if(!entry.value.trim())draftJob=null;
    else if(draftJob===null)draftJob=working()?s.job:"";
  }
  updateComposer();
});
entry.addEventListener("keydown",e=>{
  if(e.key==="Enter"&&!e.shiftKey&&!e.altKey&&!e.isComposing&&e.keyCode!==229&&(e.ctrlKey||prefs.enter)){
    e.preventDefault();if(!e.repeat)send();
  }
});
document.addEventListener("keydown",e=>{
  if(!s||modal.open||e.isComposing||openPicker||composerProject.matches(":popover-open")||$("usagePanel").matches(":popover-open"))return;
  if(e.key==="Escape"&&$("composer").classList.contains("expanded"))setExpanded(false);
  if(e.ctrlKey&&!e.altKey&&!e.shiftKey){
    const fn={k:searchTasks,n:newTask,b:toggleSidebar}[e.key.toLowerCase()];
    if(fn){e.preventDefault();fn()}
  }
});
window.addEventListener("resize",()=>fitRail());
fitRail();
collaboration.init();
applyTemplate();
if(bridge){
  bridge.addEventListener("message",receive);
  post("ready",{parallelLimit:prefs.limit,autoConnect:prefs.autoConnect,autoUsage:prefs.autoUsage,
    checkSetup:!localStorage.getItem("gcxSetupV1"),...windowStyle()});
}else{
  $("notice").hidden=false;
  $("notice").textContent=t("Open GCX.exe to use the desktop console.");
  entry.disabled=true;
}
