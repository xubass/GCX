"use strict";

function changeLanguage(next) {
  if (language === next) return;
  localStorage.setItem("gcxLanguage", next);
  language = next;
  applyTemplate();
  $("toast").hidden = true;
  buildGroups();
  render();
  updateExpandLabel();
}

function themePicker() {
  const picker=el("section","theme-picker");
  const names={graphite:t("Graphite"),cloud:t("Cloud"),midnight:t("Midnight"),
               pine:t("Pine"),paper:t("Paper"),system:t("System")};
  const choices=el("div","theme-choices");
  choices.setAttribute("role","group");
  choices.setAttribute("aria-label",t("Theme"));
  for (const key of gcxTheme.choices) {
    const choice=btn("","theme-choice",()=>gcxTheme.select(key));
    choice.dataset.palette=key;
    choice.setAttribute("aria-pressed",String(key===gcxTheme.choice));
    const sample=el("span","theme-sample");
    sample.setAttribute("aria-hidden","true");
    function miniature(theme){
      const ui=el("span","sample-window");
      ui.dataset.theme=theme;
      const rail=el("span","sample-rail");
      rail.append(el("b"),el("i"),el("i"),el("i"));
      const page=el("span","sample-page"), answer=el("span","sample-answer");
      answer.append(el("i"),el("i"),el("i"));
      const compose=el("span","sample-compose");
      compose.append(icon("arrow-up"));
      page.append(el("span","sample-question"),answer,compose);
      ui.append(rail,page);
      return ui;
    }
    if(key==="system")sample.append(miniature("cloud"),miniature("graphite"));
    else sample.append(miniature(key));
    const name=el("span","theme-name",names[key]);
    name.append(icon("check"));
    choice.append(sample,name);
    choices.append(choice);
  }
  picker.append(pair(t("Theme"),t("Applies to the main window and tray menu.")),choices);
  return picker;
}
function windowStyle(){
  return {frame:gcxTheme.frame,language,trayColors:gcxTheme.trayColors};
}
window.addEventListener("gcx-theme-change",()=>{
  for(const node of $("modalBody").querySelectorAll(".theme-choice"))
    node.setAttribute("aria-pressed",String(node.dataset.palette===gcxTheme.choice));
  post("theme",windowStyle());
});

function languagePicker() {
  const choices = el("section","locale-choices");
  choices.setAttribute("role","group");
  choices.setAttribute("aria-label",t("Language"));
  for (const [code, name] of [["zh-CN","简体中文"], ["en","English"]]) {
    const choice = btn(name,"",()=>{
      if (language === code) return;
      changeLanguage(code);
      post("theme",windowStyle());
      $("modalTitle").textContent=t("Settings");
      $("modalBody").replaceChildren(settingsView());
      updates.refresh();
      $("modalBody").querySelector("button[lang][aria-pressed=true]").focus();
    });
    choice.lang = code;
    choice.setAttribute("aria-pressed",String(language === code));
    choices.append(choice);
  }
  return pair(t("Language"),t("Choose the display language for GCX."),null,choices);
}

function outputPicker(){
  const choices=el("section","locale-choices output-choices");
  choices.setAttribute("role","group");
  choices.setAttribute("aria-label",t("Task output"));
  for(const [value,label] of [["card",t("File card")],["chat",t("Compact chat")],["timeline",t("Timeline")]]){
    const choice=btn(label,"",()=>{
      const thread=$("thread"),follow=thread.scrollHeight-thread.scrollTop-thread.clientHeight<90;
      prefs.output=value;
      localStorage.setItem("gcxOutputStyle",value);
      $("feed").dataset.output=value;
      for(const node of choices.children)node.setAttribute("aria-pressed",String(node===choice));
      if(follow)thread.scrollTop=thread.scrollHeight;
    });
    choice.setAttribute("aria-pressed",String(prefs.output===value));
    choices.append(choice);
  }
  return pair(t("Task output"),t("Choose how task results appear."),null,choices);
}

function refreshAutoLimit(picker=$("settings-tasks")){
  const summary=picker?.querySelector("#autoLimitSummary");
  if(!summary||prefs.limit!=="auto")return;
  const load=s?.autoConcurrency;
  picker.querySelector("#autoLimitValue").textContent=t("Up to {count} projects",{count:load?s.concurrency:3});
  summary.textContent=load?.unavailable?t("Resource data unavailable. Using 3."):
    load?.cpu==null?t("Measuring system load…"):t("CPU {cpu}% · Memory {memory}%",load);
}

function limitPicker(){
  const picker=el("section","limit-picker");
  const title=el("div","limit-heading",t("Concurrent projects"));
  const modes=el("section","locale-choices limit-modes");
  const choices=el("section","locale-choices limit-choices");
  for(const group of [modes,choices]){
    group.setAttribute("role","group");
    group.setAttribute("aria-label",group===modes?t("Limit mode"):t("Concurrent projects"));
  }
  const custom=el("form","limit-custom"), field=el("input"), label=el("label","",t("Custom (1–32)"));
  const apply=el("button","secondary",t("Apply"));
  const note=el("small");
  field.id=label.htmlFor="customLimit";
  field.type="number";
  field.inputMode="numeric";
  field.min="1";field.max=String(maxProjects);field.step="1";
  note.id="limitHint";
  note.setAttribute("aria-live","polite");
  field.setAttribute("aria-describedby",note.id);
  custom.noValidate=true;
  custom.append(label,field,apply,note);

  const automatic=el("section","limit-auto"),reading=el("div","limit-reading");
  const value=el("strong"),summary=el("span");
  value.id="autoLimitValue";summary.id="autoLimitSummary";
  reading.append(value,summary);
  automatic.append(reading,el("small","",t("Adjusts between 1 and 10 based on CPU, memory and queued projects.")));

  function validate(){
    const valid=validProjectCount(field.value);
    field.setAttribute("aria-invalid",String(!valid));
    apply.disabled=!valid||Number(field.value)===prefs.limit;
    note.textContent=valid?t("Running tasks keep their slots."):t("Choose a whole number from 1 to 32.");
    return valid;
  }
  function display(){
    const auto=prefs.limit==="auto";
    manual.setAttribute("aria-pressed",String(!auto));
    adaptive.setAttribute("aria-pressed",String(auto));
    choices.hidden=custom.hidden=auto;
    automatic.hidden=!auto;
    for(const child of choices.children)
      child.setAttribute("aria-pressed",String(Number(child.textContent)===prefs.limit));
    field.value=String(prefs.manualLimit);
    validate();
    refreshAutoLimit(picker);
  }
  function select(limit){
    if(limit!==prefs.limit){
      if(limit!=="auto")prefs.manualLimit=limit;
      // Older versions store only parallelLimit. Preserve it on the first switch to auto.
      localStorage.setItem("parallelManualLimit",String(prefs.manualLimit));
      prefs.limit=limit;
      localStorage.setItem("parallelLimit",String(limit));
      post("parallelLimit",{count:limit});
    }
    display();
  }
  const manual=btn(t("Manual"),"",()=>select(prefs.manualLimit));
  const adaptive=btn(t("Automatic"),"",()=>select("auto"));
  modes.append(manual,adaptive);
  title.append(modes);
  for(let count=1;count<=10;count++)
    choices.append(btn(String(count),"",()=>select(count)));
  field.oninput=validate;
  custom.onsubmit=e=>{
    e.preventDefault();
    if(validate())select(Number(field.value));
  };
  picker.append(title,choices,custom,automatic);
  display();
  return picker;
}
function unsentDrafts(){
  return entry.value.trim()||workText.trim()||chatDrafts.size||taskDrafts.size||replyDrafts.size||collaboration.hasDraft();
}
function requestExit() {
  if(s?.release?.restart)return;
  if(localUpdate.building())return localUpdate.progress();
  if(modal.open)closeModal();
  if(unsentDrafts()||s?.active||s?.backgroundActive){
    post("showWindow");
    confirmBox(t("Quit GCX?"),[info(t("GCX will disconnect all projects. Task history is kept, but unsent drafts will be lost."))],
      t("Quit GCX"),()=>post("close"));
  } else post("close");
}
function startupControl(key,title,description){
  const row=el("label","row setting-toggle"), label=el("span","setting-label",title);
  const hint=el("small","",description);
  const toggle=el("input");
  hint.id=key+"Hint";
  hint.dataset.description=description;
  hint.setAttribute("aria-live","polite");
  toggle.id=key+"Toggle";
  toggle.dataset.option=key;
  toggle.type="checkbox";
  toggle.disabled=true;
  toggle.setAttribute("aria-label",title);
  toggle.setAttribute("aria-describedby",hint.id);
  toggle.onchange=()=>{
    if(toggle.hasAttribute("aria-busy"))return;
    toggle.setAttribute("aria-busy","true");
    if(key==="startup")toggle.disabled=true;
    post("startup",{key,enabled:toggle.checked});
  };
  label.append(hint);
  row.append(label,toggle);
  return row;
}
function syncStartup(data){
  const panel=$("settings-startup");
  if(!panel)return;
  const options=data.options;
  for(const toggle of panel.querySelectorAll("input[data-option]")){
    const key=toggle.dataset.option, hint=$(key+"Hint");
    const value=key==="startup"?data.enabled:options?.[key];
    toggle.removeAttribute("aria-busy");
    toggle.checked=value===true;
    toggle.disabled=typeof value!=="boolean";
    let text=hint.dataset.description;
    if(key==="startup"&&data.failed){
      toggle.disabled=true;
      text=t("Could not access the Windows startup shortcut. Reopen this tab to retry.");
    }else if(key==="minimizeToTray"){
      if(options?.showTrayIcon===false){
        toggle.disabled=true;
        toggle.checked=false;
        text=t("Turn on the system tray icon to use this option.");
      }else if(value)text=t("Click the tray icon to restore a minimized window.");
    }else if(key==="keepRunning"){
      if(value===false)text=t("Closing the window quits GCX. You’ll be asked about unsent drafts.");
      else if(options?.showTrayIcon===false)text=t("Close to hide the window. Reopen GCX from the taskbar or desktop.");
    }else if(key==="showTrayIcon"&&value===false){
      text=t("Reopen GCX from the taskbar or desktop.");
    }
    hint.textContent=data.failedKey===key?t("Could not save this setting. Try again."):text;
  }
}
function settingsView() {
  function setting(title, sub, key, storageKey) {
    const row=el("label","row setting-toggle"),label=el("span","setting-label",title),cb=el("input");
    const description=el("small","",sub);
    description.id="setting-hint-"+key;
    label.append(description);
    cb.type="checkbox";cb.checked=prefs[key];cb.setAttribute("aria-label",title);
    cb.setAttribute("aria-describedby",description.id);
    cb.onchange=()=>{
      prefs[key]=cb.checked;
      localStorage.setItem(storageKey,cb.checked?"1":"0");
      if(key==="autoUsage"){
        post("autoUsage",{enabled:cb.checked});
        drawUsage();
      }
      if(key==="autoUpdates"||key==="updatePrompts")updates.preference(key);
      updateComposer();
    };
    row.append(label,cb);
    return row;
  }
  function shortcut(label, glyph, key, action) {
    const button=btn(label,"row shortcut",()=>{closeModal();action()},glyph);
    const keys=el("span","shortcut-keys");
    keys.append(el("kbd","","Ctrl"),el("kbd","",key));
    button.append(keys);
    return button;
  }
  function projectSync() {
    const path=s.path;
    const title=t("Sync external progress · {name}",{name:s.name});
    const enabled=s.memoryEnabled!==false;
    const row=setting(title,enabled?
      t("For new Work tasks, share recognized development facts with Gemini and Codex. Review new requests separately."):
      t("Enable project memory to use automatic sync."),"syncProgress");
    row.title=path;
    const toggle=row.querySelector("input");
    toggle.checked=enabled && !!s.syncProgress;
    toggle.disabled=!enabled;
    toggle.onchange=()=>post("setProgressSync",{path,enabled:toggle.checked});
    return row;
  }
  function projectRules() {
    const files=Array.isArray(s.ruleFiles)?s.ruleFiles:[];
    const available=files.length>0;
    const row=el("label","row setting-toggle"), label=el("span","setting-label");
    const title=t("Use project rules");
    const description=el("small","",available
      ? t("For new Work tasks, share AGENTS.md rules with Gemini. Codex reads them from the project folder.")
      : t("No AGENTS.md was found in this project."));
    label.append(document.createTextNode(title),description);
    const toggle=el("input");
    toggle.type="checkbox";
    toggle.checked=available && s.ruleBridge!==false;
    toggle.disabled=!available;
    toggle.setAttribute("aria-label",title);
    toggle.setAttribute("aria-describedby","projectRulesHint");
    description.id="projectRulesHint";
    row.title=available?t("Project rules file detected: {files}",{files:files.join(", ")}):"";
    toggle.onchange=()=>post("setRuleBridge",{path:s.path,enabled:toggle.checked});
    row.append(label,toggle);
    return row;
  }
  const connection=btn("","row",services);
  connection.id="settingsConnection";
  const caption=el("div","",t("Gemini connection"));
  caption.append(el("span","truncate",s.name+" · "+(chatMode?t("Chat"):t("Work"))));
  connection.append(caption,geminiStatus(),icon("chevron-right"));

  const preferences=[
    ["appearance",t("Appearance"),"monitor",[themePicker(),languagePicker()]],
    ["tasks",t("Tasks"),"list-checks",[
      outputPicker(),limitPicker(),projectSync(),projectRules(),
      setting(t("Show starter prompts"),t("Display task ideas under the new task composer."),"prompts","showPrompts")
    ]],
    ["shortcuts",t("Shortcuts"),"keyboard",[
      setting(t("Send with Enter"),t("Shift + Enter adds a line. Ctrl + Enter always sends."),"enter","sendWithEnter"),
      shortcut(chatMode?t("New chat"):t("New task"),"square-pen","N",newTask),
      shortcut(chatMode?t("Search chats"):t("Search tasks"),"search","K",searchTasks),
      shortcut(t("Toggle sidebar"),"panel-left","B",toggleSidebar)
    ]]
  ];
  const application=[
    ["connection",t("Connection"),"link-2",[
      pair(t("Environment check"),t("Check sign-in and install missing components."),"list-checks",
        btn(t("Check environment"),"secondary",()=>onboarding.open(false))),
      connection,
      setting(t("Connect to Gemini automatically"),t("Connect at startup and retry after a disconnect. Applies on restart."),"autoConnect","gcxAutoConnect"),
      setting(t("Refresh quota automatically"),t("Read Gemini Desktop limits and Codex CLI."),"autoUsage","gcxAutoUsage")
    ]]
  ];
  const storage=el("section","storage-controls");
  storage.id="storageControls";
  storage.setAttribute("aria-live","polite");
  application.push(["storage",t("Data & storage"),"files",[storage]]);
  if(s.release&&!s.release.source){
    application.push(["startup",t("Startup & tray"),"panels-top-left",[
      startupControl("startup",t("Start GCX at sign-in"),t("Run GCX automatically when you sign in to Windows.")),
      startupControl("hideOnStartup",t("Hide the main window at startup"),t("Start in the background only at Windows sign-in.")),
      startupControl("minimizeToTray",t("Minimize to the system tray"),t("Minimized windows stay on the taskbar.")),
      startupControl("keepRunning",t("Keep running when the window closes"),t("Close to the tray and keep tasks and drafts open.")),
      startupControl("showTrayIcon",t("Show the system tray icon"),t("Click to open GCX or right-click to quit.")),
      pair(t("Quit GCX"),t("Stop running in the background. Saved history is kept."),null,btn(t("Quit"),"secondary",requestExit))
    ]]);
  }
  if(s.release)application.push(["updates",t("Version and updates"),"refresh-cw",releaseRows(setting)]);
  return settingsLayout([[t("Preferences"),preferences],[t("Application"),application]]);
}

function releaseRows(setting){
  const r=s.release;
  const rows=[...updates.controls()];
  if(r.source){
    rows.push(info(t("In-app updates are available in the Windows installation. Your source files stay unchanged."),"small"));
    return rows;
  }
  const actions=el("div");
  actions.id="installActions";
  actions.append(...installationRows());
  rows.push(setting(t("Automatically check for updates"),t("Check GitHub on startup and every 12 hours."),"autoUpdates","gcxAutoUpdates"),
    setting(t("Show new version alerts"),t("Show release notes when GCX is idle."),"updatePrompts","gcxUpdatePrompts"),
    actions, info(t("GCX backs up your database before changing versions. Open tasks keep running."),"small"));
  return rows;
}
function installationRows(){
  const r=s.release,rows=[];
  const action=(label,name)=>btn(label,"secondary",()=>{closeModal();post("maintenance",{action:name})});
  if(localUpdate.building()){
    const downloading=r.build.stage==="download"&&!r.build.cancelling;
    const subtitle=downloading?localUpdate.downloadAmount(r.build):t("Running in the background. You can keep working.");
    const row=pair(localUpdate.status(),subtitle,"loader-circle",btn(t("View progress"),"secondary",()=>localUpdate.progress()));
    if(downloading)row.querySelector("span").id="backgroundDownload";
    rows.push(row);
    return rows;
  } else if(r.current && r.current!==r.version){
    rows.push(pair(t("Version {version} is ready",{version:r.current}),
      t("Restart when you are ready. No need to install again."),"check",
      btn(t("Restart and update"),"primary",()=>localUpdate.restart(r.current))));
  } else if(r.local){
    rows.push(pair(t("Local source update"),t("Build from the linked development folder. For GitHub releases, use Check for updates above."),
      null,action(t("Build update"),"publish")));
  }
  if(r.previous)rows.push(pair(t("Previous version {version}",{version:r.previous}),
    t("Switch versions and keep your latest history."),null,action(t("Roll back"),"rollback")));
  return rows;
}
function settings(){
  show(t("Settings"),[settingsView()]);
  updates.refresh();
}

function storageSize(bytes){
  const units=["B","KB","MB","GB","TB"];
  let i=0;
  while(bytes>=1024&&i<units.length-1){bytes/=1024;i++}
  return bytes.toLocaleString(language,{maximumFractionDigits:1})+" "+units[i];
}
function showStorage(data){
  const panel=$("storageControls");
  const result=data.freed==null?"":t("Database compacted. Freed {size}.",{size:storageSize(data.freed)});
  if(!panel||!modal.open){
    if(result)toast(result);
    return;
  }
  const actions=el("div","storage-actions");
  const open=smallIcon("folder-open",t("Open data folder"),()=>post("storageOpen"));
  const move=btn(t("Move data"),"secondary",()=>post("browseStorage",{language}));
  move.id="moveStorage";
  actions.append(open,move);
  const folder=pair(t("Data folder"),data.location,null,actions);
  folder.classList.add("storage-path");
  const usage=el("div","storage-usage");
  const bar=el("div","storage-bar"),legend=el("div","storage-legend");
  bar.setAttribute("aria-hidden","true");
  const free=data.reclaimable??0, images=Math.min(data.images,data.database-free);
  const groups=[
    [t("Chats & project data"),data.database-free-images,"var(--link)"],
    [t("Chat images"),images,"var(--ok)"],
    [t("Reclaimable space"),free,"var(--offline)"],
    [t("Backups"),data.backups,"var(--warn)"],
    [t("App data & drafts"),data.profile+data.drafts,"var(--sub)"]
  ];
  const total=groups.reduce((n,[,bytes])=>n+bytes,0);
  usage.append(el("strong","",t("{size} used",{size:storageSize(total)})),bar,legend);
  for(const [name,bytes,color] of groups){
    const segment=el("div"), item=el("div"), dot=el("span","dot");
    segment.style.background=dot.style.background=color;
    segment.style.width=(100*bytes/Math.max(total,1))+"%";
    bar.append(segment);
    item.append(dot,document.createTextNode(name),el("span","storage-size",storageSize(bytes)));
    legend.append(item);
  }
  const controls=el("div","storage-actions");
  const amount=el("input");
  amount.id="backupLimit";amount.type="number";amount.min="1";amount.max="100";amount.required=true;
  amount.value=data.limit;
  amount.setAttribute("aria-label",t("Backups to keep"));
  const save=btn(t("Save"),"secondary",()=>{
    if(!amount.reportValidity())return;
    const limit=amount.valueAsNumber;
    if(limit<data.count){
      show(t("Reduce backup history?"),[
        info(t("GCX will keep the latest {n} backups and remove {old} older automatic backups. Your current data will be kept.",
          {n:limit,old:data.count-limit}))],
        [btn(t("Cancel"),"secondary",()=>closeModal()),btn(t("Save"),"danger",()=>{
          closeModal(false);openStorageSettings();post("storageLimit",{limit});
        })],openStorageSettings);
    }else post("storageLimit",{limit});
  });
  amount.oninput=()=>save.disabled=!amount.validity.valid||amount.valueAsNumber===data.limit;
  amount.oninput();
  controls.append(amount,save);
  const backup=btn(t("Back up now"),"secondary",()=>{backup.disabled=true;post("storageBackup")});
  const compact=btn(t("Compact database"),"secondary",()=>{
    for(const control of panel.querySelectorAll("button,input"))control.disabled=true;
    compact.textContent=t("Compacting…");
    post("storageCompact");
  });
  compact.id="compactDatabase";
  compact.disabled=!free;
  const hint=result||(free?t("Reclaim about {size} when tasks and chats are idle. Chats, images and project memory are kept.",
    {size:storageSize(free)}):t("No unused database pages to reclaim."));
  const clear=btn(t("Clear cache"),"secondary",()=>post("storageCache"));
  clear.disabled=!data.cache;
  panel.replaceChildren(folder,usage,
    pair(t("Backups to keep"),t("Keep the latest 1–100 automatic backups. The default is 5."),null,controls),
    pair(t("Local backups"),t("{n} saved. GCX backs up before updates and moves.",{n:data.count}),null,backup),
    pair(t("Database space"),hint,null,compact),
    pair(t("Browser cache"),t("{size} can be cleared without changing chats or preferences.",{size:storageSize(data.cache)}),null,clear));
  if(data.custom)panel.append(pair(t("Default folder"),data.default,null,
    btn(t("Move back"),"secondary",()=>post("storageDefault"))));
  if(data.saved)toast(t("Saved"));
}
function openStorageSettings(){
  settings();
  $("settings-tab-storage").click();
}
function confirmStorage(data){
  if(!modal.open||!$("storageControls"))return;
  if(unsentDrafts())return warn(t("Save or discard unsent drafts before restarting GCX."));
  const moving=!!data.target;
  const body=moving?[
    pair(t("Current folder"),data.source,"folder"),
    pair(t("New data folder"),data.target,"folder-open"),
    info(t("GCX will close, back up and verify your data, then reopen. Your original data will be kept for recovery. Project files stay in place."),"small")
  ]:[info(t("GCX will restart and clear temporary browser files. Your chats, projects and preferences will be kept."))];
  show(moving?t("Move GCX data?"):t("Clear browser cache?"),body,
    [btn(t("Cancel"),"secondary",()=>closeModal()),btn(moving?t("Move and restart"):t("Clear and restart"),"primary",()=>{
      closeModal(false);
      post("storageCommit",{token:data.token});
    })],openStorageSettings);
}

// Also match common terms that are not in the labels, in either UI language.
const settingsKeywords={
  appearance:"外观 主题 配色 颜色 深色 浅色 暗色 亮色 语言 中文 英文 appearance theme color dark light language",
  tasks:"任务 并行 并发 并行任务 并行数量 同时运行 自定义 自动调节 上限 输出 示例 项目记忆 同步 外部进度 tasks parallel concurrency concurrent projects cpu memory sync progress",
  shortcuts:"快捷键 按键 键盘 回车 shortcuts keyboard hotkeys enter",
  connection:"环境 检查 组件 安装 登录 连接 服务 配额 额度 用量 gemini codex connection reconnect usage quota setup install",
  storage:"数据 存储 空间 目录 路径 位置 备份 历史 迁移 缓存 移动 data storage space folder backup history move cache",
  startup:"自启 自启动 开机 启动 托盘 后台 关闭 退出 最小化 图标 任务栏 隐藏 主窗口 startup sign-in tray background minimize quit close icon taskbar hide window",
  updates:"版本 更新 升级 备份 回退 回滚 version update rollback"
};

function settingsLayout(sections){
  const view=el("div","settings-view"),rail=el("div","settings-rail");
  const back=btn(t("Back to GCX"),"settings-back",()=>closeModal(),"arrow-left");
  back.title=t("Back to GCX")+" (Esc)";
  const search=el("label","settings-search"),query=el("input");
  query.type="search";
  query.placeholder=t("Search settings");
  query.setAttribute("aria-label",query.placeholder);
  query.setAttribute("aria-keyshortcuts","Control+f");
  search.append(icon("search"),query,el("kbd","","Ctrl F"));
  const tabs=el("div","settings-tabs");
  tabs.setAttribute("role","tablist");
  tabs.setAttribute("aria-label",t("Settings"));
  tabs.setAttribute("aria-orientation","vertical");
  const body=el("div","settings-content");
  const empty=el("section","settings-empty");
  empty.hidden=true;
  empty.append(icon("search"),el("h2","",t("No matching settings")),
    btn(t("Clear search"),"secondary",clearSearch));
  body.append(empty);
  rail.append(back,search,tabs);
  view.append(rail,body);

  const pages=[], groups=[];
  for(const [title,items] of sections){
    const caption=el("div","settings-caption",title);
    caption.setAttribute("role","presentation");
    tabs.append(caption);
    const members=[];
    for(const [key,label,glyph,controls] of items){
      const tab=btn(label,"",()=>activate(key),glyph);
      const pane=el("section","settings-pane");
      tab.id="settings-tab-"+key;
      pane.id="settings-"+key;
      tab.setAttribute("role","tab");
      tab.setAttribute("aria-controls",pane.id);
      pane.setAttribute("role","tabpanel");
      pane.setAttribute("aria-labelledby",tab.id);
      pane.append(el("h2","settings-title",label),...controls);
      tabs.append(tab);
      body.append(pane);
      const keywords=[title,label,settingsKeywords[key],...controls.map(c=>c.textContent)].join(" ").toLowerCase();
      pages.push({key,tab,pane,keywords});
      members.push(tab);
    }
    groups.push({caption,members});
  }
  let current=pages[0].key;
  function activate(key){
    if(key)current=key;
    for(const page of pages){
      const active=page.key===key;
      page.tab.setAttribute("aria-selected",String(active));
      page.tab.tabIndex=active?0:-1;
      page.pane.hidden=!active;
    }
    empty.hidden=!!key;
    body.scrollTop=0;
    if(key==="startup")post("startup");
    if(key==="storage")post("storageInfo");
  }
  function filter(){
    const terms=query.value.trim().toLowerCase().split(/\s+/);
    for(const page of pages)page.tab.hidden=!terms.every(term=>page.keywords.includes(term));
    for(const {caption,members} of groups)caption.hidden=members.every(tab=>tab.hidden);
    const shown=pages.filter(page=>!page.tab.hidden);
    const next=shown.find(page=>page.key===current)||shown[0];
    if(!next || next.pane.hidden)activate(next?.key);
  }
  function clearSearch(){
    query.value="";
    filter();
    query.focus();
  }
  query.oninput=filter;
  view.onkeydown=e=>{
    if(e.isComposing)return;
    if(e.ctrlKey&&!e.altKey&&e.key.toLowerCase()==="f"){
      e.preventDefault();
      query.focus();
      query.select();
    }else if(e.key==="Escape"&&query.value){
      e.preventDefault();
      clearSearch();
    }else if(e.target===query&&(e.key==="ArrowDown"||e.key==="Enter")){
      e.preventDefault();
      pages.find(p=>!p.pane.hidden)?.tab.focus();
    }
  };
  tabs.onkeydown=e=>{
    if(e.altKey||e.ctrlKey||e.metaKey||e.isComposing)return;
    const visible=pages.filter(p=>!p.tab.hidden);
    const i=visible.findIndex(p=>p.tab===e.target),n=visible.length;
    if(i<0)return;
    const next={ArrowUp:(i+n-1)%n,ArrowDown:(i+1)%n,ArrowLeft:(i+n-1)%n,
                ArrowRight:(i+1)%n,Home:0,End:n-1}[e.key];
    if(!Number.isInteger(next))return;
    e.preventDefault();
    activate(visible[next].key);
    visible[next].tab.focus();
  };
  activate(current);
  pages[0].tab.autofocus=true;
  return view;
}
