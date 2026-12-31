"use strict";

// Ordinary Gemini chats keep their original workspace and thread identity.
// Only display preferences live in WebView storage.
function setupChatRail(){
  const rail=$("chats"), toggle=$("toggleChats"), options=$("chatOptions"), menu=$("chatDetails");
  const key=(path,job)=>JSON.stringify([path,job]);
  const pref=(chat,field)=>"chat."+field+"."+key(chat.path,chat.job);
  const pinned=chat=>Number(localStorage.getItem(pref(chat,"pin"))||0);
  const title=chat=>localStorage.getItem(pref(chat,"name"))||chat.title||t("Chat");
  const project=chat=>s.projects.find(p=>p.path===chat.path)||
    {path:chat.path,name:chat.path.split(/[\\/]/).pop()||chat.path};
  let folded=localStorage.getItem("chatsFolded")==="1";
  let byName=localStorage.getItem("chatsByName")==="1";
  let currentOnly=localStorage.getItem("chatsCurrentOnly")==="1";
  let expanded=false, index=new Map(), last="";

  function sync(rows){
    if(!Array.isArray(rows))return;
    const next=new Map(rows.map(chat=>[key(chat.path,chat.job),chat]));
    for(const [id,chat] of index){
      if(next.has(id))continue;
      localStorage.removeItem(pref(chat,"name"));
      localStorage.removeItem(pref(chat,"pin"));
      chatDrafts.delete(id);
      if(chatViews.get(chat.path)===chat.job)chatViews.delete(chat.path);
    }
    index=next;
    last="";
  }
  function find(job){return index.get(key(s.path,job))}
  function list(){
    const rows=[...index.values()].filter(c=>!currentOnly||c.path===s.path);
    return rows.sort((a,b)=>pinned(b)-pinned(a)||
      (byName?title(a).localeCompare(title(b),language):0)||b.latest-a.latest);
  }
  function open(chat){
    if(saving)return;
    if(chat.path===s.path&&groups.some(g=>g.job===chat.job)){
      selectTask(chat.job,true);
      entry.focus({preventScroll:true});
    }else requestProject(chat.path,false,chat.job);
  }
  function search(){
    const input=el("input"), results=el("div");
    input.id="query";
    input.placeholder=t("Search chats");
    input.autocomplete="off";
    results.id="results";
    function filter(){
      const q=input.value.trim().toLocaleLowerCase();
      const rows=list().filter(chat=>!q||[title(chat),chat.title,project(chat).name]
        .some(text=>text.toLocaleLowerCase().includes(q))||
        (chat.path===s.path&&groups.find(g=>g.job===chat.job)?.events
          .some(e=>eventText(e).toLocaleLowerCase().includes(q))));
      results.replaceChildren(...rows.map(chat=>option("message-square",title(chat),
        project(chat).name+" · "+new Date(chat.at).toLocaleString(language),
        ()=>{closeModal();open(chat)},chat.path===s.path&&chat.job===selected)));
      if(!rows.length)results.append(info(q?t("No matching chats."):t("No chats yet."),"empty-label"));
    }
    input.oninput=filter;
    input.onkeydown=e=>{if(e.key==="Enter"&&!e.isComposing)results.querySelector("button")?.click()};
    show(t("Search chats"),[input,results]);
    filter();
    input.focus();
  }
  function rename(chat){
    const field=el("input");
    field.id="chatAlias";
    field.maxLength=80;
    field.value=title(chat);
    field.placeholder=chat.title||t("Chat");
    const label=el("label","caption",t("Chat title"));
    label.htmlFor=field.id;
    const save=btn(t("Save"),"primary",()=>{
      const value=field.value.trim(), name=pref(chat,"name");
      if(!value||value===chat.title)localStorage.removeItem(name);
      else localStorage.setItem(name,value);
      closeModal();
      last="";
      buildGroups();
      render();
    });
    field.onkeydown=e=>{if(e.key==="Enter"&&!e.isComposing)save.click()};
    show(t("Rename chat"),[label,field,info(t("Only the title in GCX changes. Leave it blank to restore the original title."),"small")],
      [btn(t("Cancel"),"secondary",()=>closeModal()),save]);
    field.focus();
    field.select();
  }
  function details(chat,line){
    const pin=pinned(chat);
    const action=(label,glyph,fn)=>btn(label,"menu-option",()=>{menu.hidePopover();fn()},glyph);
    const pinButton=action(pin?t("Unpin chat"):t("Pin chat"),"pin",()=>{
      if(pin)localStorage.removeItem(pref(chat,"pin"));
      else localStorage.setItem(pref(chat,"pin"),String(Date.now()));
      refresh();
      if(!pin)rail.scrollTop=0;
    });
    const remove=action(t("Delete conversation"),"trash",()=>deleteThread(project(chat),{...chat,title:title(chat)}));
    remove.classList.add("menu-clear-history");
    remove.disabled=chat.pending;
    if(chat.pending)remove.title=t("Finish or stop this task before deleting the conversation.");
    const origin=el("div","menu-label",project(chat).name);
    origin.title=chat.path;
    menu.replaceChildren(origin,pinButton,action(t("Rename chat"),"square-pen",()=>rename(chat)),el("hr"),remove);
    menu.showPopover();
    alignRailMenu(menu,line);
    pinButton.focus({preventScroll:true});
  }
  function refresh(){last="";draw()}
  function fold(value){
    folded=value;
    localStorage.setItem("chatsFolded",value?"1":"0");
    refresh();
  }
  toggle.onclick=()=>fold(!folded);
  $("newChat").onclick=()=>{
    if(saving)return;
    if(folded)fold(false);
    if(chatMode)newChat();
    else {selectTask("",true);entry.focus()}
  };
  options.addEventListener("beforetoggle",e=>{
    if(e.newState!=="open")return;
    function setting(label,checked,key,apply){
      const item=btn(label,"menu-option",()=>{
        localStorage.setItem(key,apply()?"1":"0");
        options.hidePopover();
        refresh();
        rail.scrollTop=0;
      });
      item.setAttribute("aria-pressed",String(checked));
      if(checked)item.append(icon("check"));
      return item;
    }
    options.replaceChildren(btn(t("Search chats"),"",()=>{options.hidePopover();search()},"search"),
      el("hr"),el("div","menu-label",t("Sort chats")),
      setting(t("Recent activity"),!byName,"chatsByName",()=>byName=false),
      setting(t("Chat title"),byName,"chatsByName",()=>byName=true),el("hr"),
      setting(t("Current project only"),currentOnly,"chatsCurrentOnly",()=>currentOnly=!currentOnly));
    requestAnimationFrame(()=>alignRailMenu(options,toggle.parentElement));
  });
  function draw(){
    const state=JSON.stringify([s.path,language,selected,s.chatPending]);
    if(state===last)return;
    last=state;
    toggle.setAttribute("aria-expanded",String(!folded));
    rail.hidden=folded;
    const y=rail.scrollTop;
    rail.replaceChildren();
    if(folded)return;
    const rows=list(), visible=expanded?rows:rows.slice(0,8);
    const active=find(selected);
    if(active&&!visible.includes(active))visible.push(active);
    if(!rows.length)rail.append(info(t("No chats yet."),"empty-label"));
    for(const chat of visible){
      const line=el("div","task-line");
      const name=title(chat);
      const row=btn("","task chat-item"+(chat===active?" selected":""),()=>open(chat));
      const pin=pinned(chat);
      row.append(icon(pin?"pin":"message-square",pin?"chat-badge pinned":"chat-badge"),el("span","truncate",name));
      row.title=name+" · "+project(chat).name+" · "+new Date(chat.at).toLocaleString(language);
      if(chat===active)row.setAttribute("aria-current","page");
      if(chat.pending)row.append(el("span","dot online"));
      const more=smallIcon("ellipsis",t("Chat options"),()=>details(chat,line));
      more.classList.add("chat-more");
      more.setAttribute("aria-controls","chatDetails");
      line.append(row,more);
      rail.append(line);
    }
    if(rows.length>8)rail.append(btn(expanded?t("Show less"):t("Show more"),"more-tasks",()=>{
      expanded=!expanded;
      refresh();
    }));
    rail.scrollTop=y;
  }
  return {sync,draw,find,title,search,submitted(){
    if(folded)fold(false);
    rail.scrollTop=0;
  }};
}
