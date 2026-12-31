"use strict";

// A small offline renderer. Untrusted content only enters text nodes.
// No HTML, URLs, navigation or commands from model output. Only the
// controller can supply inline images from saved project results.
const replies = (() => {
  function copyButton(text, label=t("Copy message")) {
    const b=smallIcon("copy",label,async()=>{
      try {
        await navigator.clipboard.writeText(text);
        b.replaceChildren(icon("check"));
        setTimeout(()=>b.replaceChildren(icon("copy")),1400);
        toast(t("Copied"));
      } catch { toast(t("Select the text and press Ctrl+C.")); }
    });
    return b;
  }

  function timeLabel(ev) {
    const date=new Date(ev.at);
    const node=el("time","",date.toLocaleTimeString(language,{hour:"numeric",minute:"2-digit"}));
    node.dateTime=ev.at;
    node.title=date.toLocaleString(language);
    return node;
  }

  function inline(parent,text,allowStrong=true) {
    const tokens=/`([^`\n]+)`|\*\*([^*\n]+)\*\*|(\bcodex(?:\.exe)? --version\b|\bcodex-cli \d+\.\d+\.\d+(?:[-.][\w.]+)?)/gi;
    let start=0;
    for(const match of text.matchAll(tokens)){
      parent.append(text.slice(start,match.index));
      if(match[2] && allowStrong){
        const strong=el("strong");
        inline(strong,match[2],false);
        parent.append(strong);
      } else if(match[2])parent.append(match[0]);
      else parent.append(el("code","",match[1]||match[3]));
      start=match.index+match[0].length;
    }
    parent.append(text.slice(start));
    return parent;
  }

  function codeBlock(languageName,code) {
    const block=el("div","snippet"),bar=el("div","snippet-bar");
    bar.append(el("span","",languageName||t("Code")),copyButton(code,t("Copy code")));
    const pre=el("pre");
    pre.append(el("code","",code));
    block.append(bar,pre);
    return block;
  }

  const cells=line=>line.trim().replace(/^\||\|$/g,"").split(/(?<!\\)\|/).map(cell=>cell.trim().replace(/\\\|/g,"|"));
  function tableAt(lines,i) {
    if(!lines[i]?.includes("|")||!lines[i+1]?.includes("|"))return false;
    const cols=cells(lines[i+1]);
    return cols.length>1 && cols.length===cells(lines[i]).length && cols.every(c=>/^:?-{3,}:?$/.test(c));
  }

  function richText(text) {
    const body=el("div","answer-body");
    const lines=text.replace(/\r\n?/g,"\n").split("\n");
    const listItem=/^\s*(?:([-*+])|(\d{1,4})[.)、])\s+(.+)/;
    let paragraph=null;
    const lists=[];
    for(let i=0;i<lines.length;i++){
      const line=lines[i],fence=/^\s*(```|~~~)([^`~]*)$/.exec(line);
      const heading=/^#{1,4}\s+(.+)/.exec(line),item=listItem.exec(line);
      if(!item)lists.length=0;
      if(!line.trim()){paragraph=null;continue;}
      if(fence){
        const start=++i;
        while(i<lines.length&&lines[i].trim()!==fence[1])i++;
        if(i===lines.length){
          body.append(el("p","",lines.slice(start-1).join("\n")));
          break;
        }
        body.append(codeBlock(fence[2].trim(),lines.slice(start,i).join("\n")));
      } else if(tableAt(lines,i)){
        const wrap=el("div","answer-table"), table=el("table");
        const count=cells(line).length;
        const row=(src,head=false)=>{
          const tr=el("tr");
          for(const cell of cells(src))tr.append(inline(el(head?"th":"td"),cell));
          table.append(tr);
        };
        row(line,true);
        i++;
        while(lines[i+1]?.includes("|") && cells(lines[i+1]).length===count)row(lines[++i]);
        wrap.append(table);body.append(wrap);
      } else if(heading){
        body.append(inline(el("h3"),heading[1]));
      } else if(item){
        const type=item[1]?"ul":"ol";
        const indent=line.length-line.trimStart().length;
        while(lists.length && lists.at(-1).indent>indent)lists.pop();
        if(lists.at(-1)?.indent===indent&&lists.at(-1).list.localName!==type)lists.pop();
        if(lists.at(-1)?.indent!==indent){
          const list=el(type);
          (lists.at(-1)?.list.lastElementChild||body).append(list);
          lists.push({indent,list});
        }
        const li=el("li"),label=/^([^：:\n*\x60]{1,36}：)(.*)$/.exec(item[3]);
        if(label){
          li.append(el("strong","",label[1]));
          inline(li,label[2]);
        }else inline(li,item[3]);
        if(item[2])li.value=Number(item[2]);
        lists.at(-1).list.append(li);
      } else if(/^> /.test(line)){
        body.append(inline(el("blockquote"),line.slice(2)));
      } else if(/^(-{3,}|\*{3,})\s*$/.test(line)){
        body.append(el("hr"));
      } else {
        if(!paragraph){paragraph=el("p");body.append(paragraph);}
        else paragraph.append("\n");
        inline(paragraph,line);
        continue;
      }
      paragraph=null;
    }
    return body;
  }

  function prompt(ev) {
    const row=el("article","user"), tools=el("div","reply-tools");
    tools.append(timeLabel(ev),copyButton(ev.text));
    if(ev.kind){
      const origin=el("div","origin",t(ev.kind));
      if(ev.kind==="Task instruction"&&ev.job===s.job&&s.active&&!s.cancel_after&&s.pendingInstructionIds?.includes(ev.id)){
        const {path,job}=s;
        const withdraw=btn(t("Withdraw"),"withdraw-instruction",()=>{
          if(s.path!==path||s.job!==job||!s.pendingInstructionIds?.includes(ev.id))return;
          withdraw.disabled=true;
          post("withdrawInstruction",{path,job,id:ev.id});
        },"rotate-ccw");
        withdraw.title=t("Withdraw before the next request is sent");
        origin.append(el("span","instruction-pending",t("Pending send")),withdraw);
      }
      row.append(origin);
    }
    row.append(el("div","message",ev.text),tools);
    return row;
  }

  const warning=/^WARNING: .+/i;
  function cliResult(ev) {
    if(ev.role!=="codex")return null;
    const lines=ev.text.trim().split(/\r?\n/);
    const version=/^codex-cli[ \t]+(\d+\.\d+\.\d+(?:\.\d+)?(?:-(?:alpha|beta|rc)(?:\.\d+){0,3})?)$/i.exec(lines.pop());
    if(!version || !lines.every(l=>warning.test(l) && !/\d+\.\d+\.\d+/.test(l)))return null;
    return {version:version[1],output:"codex-cli "+version[1]};
  }

  // Only controller milestones and recognized public Gemini activity labels.
  // Message text is never used to guess what a tool or a model is doing.
  function chatLabel(kind,active=true){
    if(!active){
      const stage={
        queued:t("Queued"),open:t("Connect to Gemini"),new:t("Open new chat"),
        send:t("Send message"),wait:t("Wait for reply"),read:t("Read original reply"),
        preview:t("Receive reply"),processing:t("Process request"),thinking:t("Reasoning"),
        search:t("Search the web"),image:t("Generate image"),importImage:t("Retrieve image"),
        code:t("Run code"),file:t("Analyze files")
      }[kind];
      if(stage)return stage;
    }
    return ({
      queued:t("Waiting for Gemini Desktop…"),open:t("Connecting to Gemini"),
      new:t("Opening a new chat"),send:t("Sending"),wait:t("Waiting for a reply"),
      read:t("Reading the original reply…"),preview:t("Receiving reply"),
      processing:t("Processing request"),
      importImage:t("Retrieving image"),
      restoreDraft:t("Restoring Gemini draft"),draftRestored:t("Gemini draft restored"),
      draftSaved:t("Gemini draft saved locally"),notSent:t("Message not sent"),
      thinking:t("Thinking"),search:t("Searching the web"),image:t("Generating an image"),
      code:t("Running code"),file:t("Analyzing files"),stopping:t("Stopping…"),
      stopped:t("Stopped"),failed:t("Interrupted"),done:t("Reply received")
    })[kind]||t("Activity");
  }

  function chatActivity(trace,id,start=0,stopLabel=""){
    const fold=el("details","activity chat-activity");
    fold.dataset.event=id;
    const summary=el("summary"),clock=el("time"),list=el("ol","chat-steps");
    if(start){
      fold.classList.add("chat-progress");
      const current=el("span","chat-current");
      current.setAttribute("role","status");
      clock.dataset.start=start;
      clock.className="chat-elapsed";
      summary.append(current,el("span","chat-separator","·"));
    }else{
      const [kind,seconds]=trace.at(-1);
      if(kind==="stopped")summary.append(el("span","",stopLabel||t("Stopped")),el("span","chat-separator","·"));
      const time=seconds===0?t("under 1s"):t("{s}s",{s:seconds});
      clock.textContent=kind!=="stopped"&&trace.some(([stage])=>stage==="read")
        ?t("Re-read · {time}",{time}):t("Worked for {time}",{time});
    }
    summary.append(clock,icon("chevron-right"),el("span","rule"));
    fold.append(summary,list);
    updateSteps(fold,trace);
    fold.addEventListener("toggle",()=>{
      if(fold.open&&fold.isConnected)fold.scrollIntoView({block:"nearest"});
    });
    return fold;
  }
  function updateSteps(fold,trace){
    const key=JSON.stringify(trace);
    if(fold.traceKey===key)return;
    fold.traceKey=key;
    const current=fold.querySelector(".chat-current");
    if(current)current.textContent=chatLabel(trace.at(-1)[0]);
    const list=fold.querySelector(".chat-steps");
    list.replaceChildren();
    for(const [index,[kind,seconds]] of trace.entries()){
      if(kind==="queued"&&trace[1]?.[1]===0)continue;
      const item=el("li");
      const glyph=({search:"search",thinking:"sparkles",image:"image",importImage:"download",code:"terminal",file:"file-text"})[kind];
      const at=el("time","","+"+t("{s}s",{s:seconds}));
      at.title=t("Time since start");
      const label=chatLabel(kind,!!current&&index===trace.length-1);
      item.append(glyph?icon(glyph):el("span","step-dot"),el("span","",label),at);
      list.append(item);
    }
  }
  function updateChatActivity(feed,state,opened){
    let fold=feed.querySelector(".chat-progress");
    if(!state){fold?.remove();return;}
    const trace=state.chatTrace?.length?[...state.chatTrace]:[[state.chatStage||"queued",0]];
    const start=state.chatStarted;
    if(state.chatStopping)trace.push(["stopping",Math.max(0,Math.floor((Date.now()-start)/1000))]);
    const id="chat-"+start;
    if(fold?.dataset.event===id){updateSteps(fold,trace);return;}
    fold?.remove();
    fold=chatActivity(trace,id,start);
    fold.open=!!opened?.has(id);
    feed.insertBefore(fold,feed.querySelector(".chat-preview"));
    startClock(fold.querySelector("time"));
  }

  function updatePreview(feed,text) {
    let row=feed.querySelector(".chat-preview");
    if(!text){row?.remove();return;}
    if(row?.sourceText===text)return;
    if(!row){
      row=el("article","answer gemini chat-preview");
      row.setAttribute("aria-busy","true");
      feed.append(row);
    }
    row.sourceText=text;
    row.replaceChildren(richText(text));
  }

  function answer(ev,cli) {
    const row=el("article","answer "+ev.role);
    const tools=el("div","reply-tools");
    if(cli?.output||ev.text)tools.append(copyButton(cli?.output||ev.text));
    tools.append(el("span","",ev.author),timeLabel(ev));
    const content=cli?t("The installed **Codex CLI** version is `{version}`.",cli):ev.text;
    if(ev.imageCount){
      row.dataset.imageEvent=ev.id;
      row.append(btn(t("Load image"),"load-image",()=>requestImages({job:ev.job},ev.id),"image"));
    }
    if(content)row.append(richText(content));
    row.append(tools);
    return row;
  }

  // Only known, plain plan fields get a label column. The original string is
  // retained for copying and the native approval flow.
  function planBody(text) {
    const parts=text.trim().split(/(?:^|(?<=[。；]))[ \t]*(目标|范围|验收条件|限制|要求|Goal|Scope|Acceptance criteria|Requirements|Constraints)[：:][ \t]*/im);
    if(parts[0] || parts.length<5 || /```|~~~/.test(text))return richText(text);
    const body=el("dl","plan-fields");
    for(let i=1;i<parts.length;i+=2){
      const value=el("dd");
      value.append(richText(parts[i+1].trim()));
      body.append(el("dt","",parts[i]),value);
    }
    return body;
  }

  const quota="Codex reached its usage limit. This step did not finish.";
  function interrupted(ev){
    return ev?.role==="issue" && (ev.text===quota ||
      ev.text==="Codex could not finish this step. Check the /cx session for details.");
  }
  function stepModel(row,model){
    if(!model || row.dataset.hasModel)return;
    let meta=row.querySelector(".step-meta");
    if(!meta){
      meta=el("div","step-meta");
      row.append(meta);
    }
    meta.append((meta.textContent?" · ":"")+"Codex · "+modelDescription(model));
    row.dataset.hasModel="true";
  }
  function activityItem(ev,taskStart) {
    if(ev.role==="issue" || ev.role==="system"){
      const row=el("article",ev.role==="issue"?"system issue":"system");
      const stopped=taskStart && interrupted(ev);
      const blocked=ev.notSent&&ev.text==="Wait for Gemini to finish, then clear the draft and try again.";
      const body=el("div","message",blocked?t("Gemini was busy or had an unsent draft."):
        stopped && ev.text===quota?t("Codex reached its usage limit before returning a final report."):eventText(ev));
      if(ev.original)body.title=ev.original;
      if(stopped){
        row.classList.add("interrupted");
        row.append(icon("circle-alert"),el("strong","",t("Execution interrupted")));
      }else body.prepend(icon(ev.role==="issue"?"circle-alert":needsAttention(ev)?"x":"check"));
      row.append(body);
      if(taskStart && !ev.chatTrace?.length && Date.parse(ev.at)>Date.parse(taskStart.at))
        row.append(el("div","step-meta",duration(taskStart,ev)));
      stepModel(row,ev.codexModel);
      return row;
    }
    const row=el("article","step "+ev.role);
    const meta=el("div","step-meta");
    meta.append(icon(ev.role==="codex"?"terminal":"sparkles"),el("strong","",ev.author));
    if(ev.kind)meta.append(el("span","kind",t(ev.kind)));
    if(ev.codexModel)meta.append(el("span","step-model",modelDescription(ev.codexModel)));
    meta.append(timeLabel(ev));
    if(ev.text)meta.append(copyButton(ev.text,ev.role==="codex"?t("Copy original output"):t("Copy message")));
    row.append(meta);
    if(!ev.text)return row;
    if(ev.role==="codex"){
      const raw=el("pre","terminal-output");
      for(const [i,line] of ev.text.split(/\r?\n/).entries()){
        if(i)raw.append("\n");
        raw.append(warning.test(line)?el("span","warning",line):line);
      }
      row.append(raw);
    } else {
      row.append(planBody(ev.text));
    }
    return row;
  }

  function duration(start,end) {
    const seconds=Math.round((Date.parse(end?.at)-Date.parse(start?.at))/1000);
    if(!Number.isFinite(seconds)||seconds<1)return t("Activity");
    const m=Math.floor(seconds/60),s=seconds%60;
    const time=m>=60?t("{h}h {m}m",{h:Math.floor(m/60),m:m%60}):m?t("{m}m {s}s",{m,s}):t("{s}s",{s});
    return t("Worked for {time}",{time});
  }

  function activity(steps,label,opened,model) {
    const fold=el("details","activity");
    fold.dataset.event=String(steps[0].id);
    fold.open=opened.has(fold.dataset.event);
    const summary=el("summary");
    summary.append(el("span","",label),icon("chevron-right"),el("span","rule"));
    if(model){
      const executor=el("span","summary-model truncate","Codex · "+modelName(model));
      executor.title=t("Session model · {model}",{model:modelDescription(model)});
      summary.append(executor);
    }
    let count=0;
    const trail=el("div","trail");
    for(const step of steps){
      if(step.role==="codex")count+=step.text.split(/\r?\n/).filter(l=>warning.test(l)).length;
      trail.append(activityItem(step));
    }
    if(count){
      const alert=el("span","warning-count",count===1?t("1 warning"):t("{n} warnings",{n:count}));
      alert.prepend(icon("circle-alert"));
      summary.append(alert);
    }
    fold.append(summary,trail);
    return fold;
  }

  function needsAttention(ev) {
    return ev.role==="issue" || (ev.role==="system" && ev.text==="Cancelled. Existing edits are preserved.");
  }

  function renderTurn(feed,user,events,finished,opened,taskStart,approving=false) {
    if(user)feed.append(prompt(user));
    if(!events.length)return;
    if(events.at(-1).chatTrace?.length){
      const last=events.at(-1);
      const local=last.role==="issue"&&last.text==="GCX stopped waiting. Gemini may still be generating.";
      const readStopped=last.role==="issue"&&last.text==="Reading stopped.";
      const stopLabel=local||readStopped?t("Stopped waiting"):last.role==="gemini"||last.text==="Gemini response stopped."
        ?t("Stopped generating"):t("Stopped");
      const fold=chatActivity(last.chatTrace,"reply-"+last.id,0,stopLabel);
      fold.open=opened.has(fold.dataset.event);
      feed.append(fold);
      if(last.chatTrace.some(([stage])=>stage==="draftSaved"))
        feed.append(el("p","chat-local-stop",t("Your Gemini draft is backed up locally. GCX will retry restoring it when the original editor is empty.")));
      if(local){
        feed.append(el("p","chat-local-stop",t("Gemini may still be generating.")));
        return;
      }
      if(readStopped||(last.role==="system"&&last.chatTrace.at(-1)[0]==="stopped"))return;
    }
    const last=events.findLast(ev=>ev.role==="gemini"||ev.role==="codex");
    const blocked=events.slice(events.lastIndexOf(last)+1).some(needsAttention);
    const result=last && !blocked && (last.kind==="Summary" || (finished && last.role==="codex"))?last:null;
    const cli=result && cliResult(result);
    const steps=[];
    function flush(completed=false){
      if(!steps.length)return;
      const pendingPlan=last?.role==="gemini" && steps.includes(last) && last===events.at(-1) && last.kind;
      const label=completed?duration(taskStart,result):pendingPlan?t(last.kind):t("Activity");
      const model=completed?events.findLast(ev=>ev.role==="codex")?.codexModel:null;
      feed.append(activity(steps.splice(0),label,opened,model));
    }
    for(let i=0;i<events.length;i++){
      const ev=events[i],next=events[i+1];
      if(ev.role==="issue" && ["Gemini has not confirmed this message. Check the chat before resending.",
         "Gemini timed out. GCX did not resend the request.",
         "Gemini returned an unexpected response. No task was dispatched.",
         "Codex returned its report. The Gemini review is incomplete. Check the original reply without rerunning the task."].includes(ev.text)
         && next?.role==="system" && next.text==="Checking the original message without resending it."){
        // Keep earlier timeout diagnostics inside Activity during rechecks.
        // Only a verified Gemini event proves recovery.
        const text=events[i+2]?.role==="gemini"?"Original reply recovered without resending.":next.text;
        steps.push({...next,text,original:eventText(ev)});
        i++;
      } else if(ev.kind==="Plan and acceptance criteria"){
        flush();
        feed.append(collaboration.plan(ev,finished));
      } else if(ev===result){
        // Preserve the actual command output in the disclosure if the answer
        // has been reformatted. Don't repeat a generic report as a step.
        if(cli)steps.push(ev);
      } else if(needsAttention(ev) || ev.kind==="Question" ||
                (ev.kind==="Edit request" && ev===last && approving)){
        flush();
        feed.append(ev.kind==="Question"?answer(ev):activityItem(ev,needsAttention(ev)&&!next?taskStart:null));
      } else if(ev.role==="system" && !result && !steps.length &&
                ev.text!=="Approved edits for this step only." && !/^Step \d+ sent to Codex for /.test(ev.text)){
        feed.append(activityItem(ev));
      } else steps.push(ev);
    }
    flush(!!result);
    if(result)feed.append(answer(result,cli));
  }

  function renderFeed(feed,group,finished,opened,approving) {
    let user=null,events=[];
    const chat=isChat(group.job);
    for(const ev of group.events){
      if(ev.role==="user"){
        renderTurn(feed,user,events,false,opened,chat?user:group.events[0]);
        user=ev;
        events=[];
      } else {
        // Re-reading a chat can replace a failed observation without another
        // user message. Keep the original diagnostics in the local history.
        if(chat && events.at(-1)?.role==="issue")events.pop();
        events.push(ev);
      }
    }
    renderTurn(feed,user,events,finished,opened,chat?user:group.events[0],approving);
  }
  // Keep the user's position through asynchronous updates to this task only.
  let fileRequest=0,fileView=null;
  function requestFiles(group){
    const request=++fileRequest;
    if(!group || isChat(group.job)){
      fileView=null;
      return;
    }
    const events=group.events;
    if(fileView?.path!==s.path || fileView?.job!==group.job)
      fileView={path:s.path,job:group.job,open:false,scroll:0};
    if(group.job===s.job && s.phase==="running"){
      if(s.outputRevision){
        post("taskFiles",{job:group.job,request});
        return;
      }
      if(s.expectedFile){
        const row=el("div","pending-output");
        row.append(icon("file-text"),el("span","",t("Waiting for a file update")),el("code","",s.expectedFile));
        $("feed").append(row);
      }
    }
    const write=events.some(ev=>ev.role==="system" && /^Step \d+ sent to Codex for workspace edits\.$/.test(ev.text));
    const output=events.some(ev=>(ev.role==="codex"||ev.kind==="Summary"||ev.kind==="Reviewed summary") &&
      /\.[a-z][a-z0-9]{0,6}\b/i.test(ev.text));
    if(output || (write && events.some(ev=>ev.role==="codex" || needsAttention(ev)))){
      post("taskFiles",{job:group.job,request});
    }
  }
  function checkLabel(check){
    return ({
      empty:t("Empty file"),
      changed:t("Modified since this task"),missing:t("File no longer found"),
      reference:t("Referenced file")
    })[check]||"";
  }
  function fileSize(size){
    if(!size)return "";
    if(size<1024)return size+" B";
    return size<1048576?(size/1024).toFixed(1)+" KB":(size/1048576).toFixed(2)+" MB";
  }
  function fileLink(label,hint,action){
    const link=btn(label,"file-link",action);
    link.setAttribute("role","link");
    link.title=hint;
    link.setAttribute("aria-label",hint);
    return link;
  }
  // Link only exact names matched by the controller. Never turn a model URL
  // into a WebView navigation, or rewrite the source for Copy message.
  function linkReferences(feed,items){
    if(!items.length)return;
    // Match the known names literally, including spaces, brackets, drive
    // letters and parentheses. Never resolve a basename to a different folder.
    const targets=new Map();
    for(const item of items){
      for(const key of [item.name,item.full,"./"+item.name])targets.set(key.toLowerCase(),item);
    }
    const names=[...targets.keys()].sort((a,b)=>b.length-a.length)
      .map(name=>name.replace(/[.*+?^$()|[\]\\]/g,"\\$&")).join("|");
    const links=new RegExp("\\[[^\\]\\n]*\\]\\(("+names+")\\)|"+
      "(?:^|[\\s(（【：，、‘“'\"])("+names+")(?=$|[\\s,，。；;、)）】’”'\"]|\\.(?:$|\\s))","gi");
    const walk=document.createTreeWalker(feed,NodeFilter.SHOW_TEXT);
    const nodes=[];
    for(let node;node=walk.nextNode();){
      if(node.parentElement.closest(".answer .answer-body") &&
         !node.parentElement.closest("pre,button,.snippet"))nodes.push(node);
    }
    for(const node of nodes){
      const text=node.data,parts=[];
      let start=0;
      for(const match of text.replaceAll("\\","/").matchAll(links)){
        const token=match[1]||match[2];
        const item=targets.get(token.toLowerCase());
        if(!item)continue;
        const pos=match.index+(match[1]?0:match[0].length-token.length);
        const label=match[1]?item.name:text.slice(pos,pos+token.length);
        parts.push(text.slice(start,pos),fileLink(label,item.hint,item.open));
        start=match.index+match[0].length;
      }
      if(parts.length)node.replaceWith(...parts,text.slice(start));
    }
  }
  function fileDisclosure(card,data,label,flag,view){
    const {files,status,reviewed,limit}=data;
    const fold=el("details","file-disclosure"),summary=el("summary");
    const references=files.filter(item=>item.kind==="reference").length;
    const count=files.length-references;
    const issues=files.filter(item=>["empty","missing","changed"].includes(item.check)).length;
    summary.append(icon("chevron-right","file-chevron"));
    function group(name,total){
      const title=el("span","file-group",name);
      title.append(el("span","file-count",total));
      summary.append(title);
    }
    if(count)group(t("File changes"),count);
    if(references)group(t("Referenced files"),references);
    if(status!=="reference"){
      let text=label;
      if(issues)text=issues===1?t("1 file to check"):t("{n} files to check",{n:issues});
      else if(status==="reviewed")text=t("Gemini reviewed");
      else if(status==="written" && !reviewed)text=t("Gemini review pending");
      else if(status==="writing")text=t("Edits in progress");
      const state=el("span","file-state",text);
      state.prepend(icon(flag));
      state.title=status==="attention" && !reviewed?label+" · "+t("Gemini review pending"):label;
      summary.append(state);
    }
    const list=el("ul","change-list");
    fold.append(summary,list);
    if(limit && files.length>=limit){
      const note=t("Showing up to {n} files",{n:limit});
      summary.title=note;
      fold.append(el("div","file-limit",note));
    }
    fold.open=view.open;
    fold.ontoggle=()=>{
      if(!fold.isConnected || fold.open===view.open)return;
      view.open=fold.open;
      if(view.open)fold.scrollIntoView({block:"nearest"});
    };
    list.onscroll=()=>{if(fold.open && fold.isConnected)view.scroll=list.scrollTop;};
    card.append(fold);
    return list;
  }
  function changeRow(item,link,absolute,folder){
    const row=el("li","change-row");
    const parts=item.name.split("/").slice(0,-1);
    const directory=parts.length>3?parts[0]+"/…/"+parts.slice(-2).join("/"):parts.join("/");
    const kind=item.kind==="add"?t("Added"):item.kind==="update"?t("Modified"):t("Saved");
    const check=checkLabel(item.check);
    row.dataset.kind=item.kind;
    const note=el("span","change-kind",check||kind);
    if(check && item.check!=="reference")note.classList.add("needs-check");
    const title=el("div","change-title");
    link.classList.add("truncate");
    if(link.title){
      const hint=item.open?t("Open file"):t("Open containing folder");
      link.title=hint+"\n"+absolute;
      link.setAttribute("aria-label",item.name+" · "+hint);
    }
    title.title=absolute;
    title.append(link);
    if(directory)title.append(el("span","change-dir truncate",directory));
    row.append(note,title);
    if(item.modified)row.title=t("Updated at {time}",{time:new Date(item.modified).toLocaleTimeString(language)});
    const tools=el("div","change-tools");
    if(item.check!=="missing")tools.append(smallIcon("folder-open",t("Open containing folder"),folder));
    tools.append(copyButton(absolute,t("Copy file path")));
    for(const button of tools.children)button.setAttribute("aria-label",button.title+" · "+item.name);
    row.append(el("span","change-size",fileSize(item.size)),tools);
    return row;
  }
  function showFiles(data){
    const {path,job,request,status,files}=data;
    if(!s || !fileView || path!==s.path || job!==selected || request!==fileRequest)return;
    const feed=$("feed"),thread=$("thread");
    if(feed.querySelector(".file-result") || (!files.length && status!=="failed" && status!=="unknown"))return;
    const follow=thread.scrollHeight-thread.scrollTop-thread.clientHeight<90;
    const stopped=feed.querySelector(":scope > .interrupted:last-of-type");
    if(stopped)stepModel(stopped,data.interruptedModel);
    const label=({
      writing:t("File saved · Further edits are possible"),
      written:t("File saved"),
      reviewed:t("Task complete · Gemini reviewed"),attention:t("Check the output files"),
      reference:t("Referenced file"),failed:t("No file write could be confirmed for this task."),unknown:t("Could not check output files")
    })[status];
    const card=el("section","file-result");
    card.dataset.status=status;
    if(stopped && status==="written")
      stopped.querySelector("strong").textContent=t("Execution interrupted · Files saved");
    const flag=status==="reviewed"?"circle-check":
      status==="reference"?"files":["written","writing"].includes(status)?"clock":"circle-alert";
    const single=files.length===1;
    // A standalone, openable result keeps its direct action. Source files
    // and batches share a disclosure, with warnings outside the hidden list.
    const compact=files.length>1 || (single && !files[0].open && status!=="attention");
    const list=compact?fileDisclosure(card,data,label,flag,fileView):null;
    const head=compact?null:el("div","file-heading");
    if(head){
      head.append(icon(flag),el("strong","",label));
      if(["written","attention"].includes(status) && !data.reviewed){
        const review=el("span","file-review",t("Gemini review pending"));
        review.prepend(icon("clock"));
        head.append(review);
      }
    }
    if(["attention","unknown","failed"].includes(status)){
      const refresh=()=>{
        lastFeed="";
        render();
      };
      const check=compact?smallIcon("refresh-cw",t("Refresh file links"),refresh):
        btn(t("Refresh file links"),"",refresh,"refresh-cw");
      check.title=t("Refresh links without running the task again");
      check.classList.add("check-files");
      (head||card).append(check);
    }
    const items=[];
    for(const [index,item] of files.entries()){
      const absolute=(path.replace(/[\\/]+$/,"")+"/"+item.name).replaceAll("/","\\");
      const open=()=>post("openOutput",{path,job,request,index,action:"open"});
      const folder=()=>post("openOutput",{path,job,request,index,action:"folder"});
      const missing=item.check==="missing";
      const name=item.name.split("/").at(-1);
      const hint=item.open?t("Open {name}",{name:item.name}):t("Open containing folder");
      const action=item.open?open:folder;
      const link=missing?el("strong","",name):fileLink(name,hint,action);
      if(!missing){
        items.push({name:item.name,full:absolute.replaceAll("\\","/").toLowerCase(),open:action,hint});
      }
      if(list){
        list.append(changeRow(item,link,absolute,folder));
        continue;
      }
      const row=el("div","file-row"),body=el("div","file-info");
      row.append(icon("file-text","file-symbol"),body);
      if(!missing)link.append(icon("arrow-up-right"));
      const title=el("div","file-title");
      title.append(link,el("span","",fileSize(item.size)));
      if(status==="writing" && item.modified){
        const time=new Date(item.modified).toLocaleTimeString(language);
        title.append(el("span","",t("Updated at {time}",{time})));
      }
      const location=missing?el("span","",absolute):fileLink(absolute,hint,action);
      location.classList.add("file-path");
      body.append(title,location);
      const notes=[];
      const note=checkLabel(item.check);
      if(note && !(single && item.check===status))notes.push(note);
      if(!missing && !item.open)notes.push(t("Link opens folder"));
      if(notes.length)body.append(el("div","file-check",notes.join(" · ")));
      if(!missing && item.open && single && status!=="attention"){
        const launch=btn(t("Open file"),"open-file",open);
        launch.append(icon("arrow-up-right"));
        launch.title=hint;
        launch.setAttribute("aria-label",hint);
        row.append(launch);
      }
      if(!missing)row.append(smallIcon("folder-open",t("Open containing folder"),folder));
      row.append(copyButton(absolute,t("Copy file path")));
      card.append(row);
    }
    if(head)card.append(head);
    linkReferences(feed,items);
    feed.append(card);
    if(list && fileView.open)list.scrollTop=fileView.scroll;
    if(follow)requestAnimationFrame(()=>{
      if(card.isConnected)thread.scrollTop+=Math.min(card.getBoundingClientRect().top-thread.getBoundingClientRect().top-12,
        thread.scrollHeight-thread.clientHeight-thread.scrollTop);
    });
  }
  function outputResult(status){
    if(status==="stale"){
      toast(t("The file changed or moved. Checking the current files again."));
      lastFeed="";
      render();
    }else if(status!=="opened")toast(t("Could not open this file. Try opening its folder."));
  }

  let imageRequest=0,focusedImageEvent=0;
  function requestImages(group,event){
    imageRequest++;
    focusedImageEvent=event||0;
    if(isChat(group.job)){
      if(event||group.events.some(ev=>ev.imageCount))post("taskImages",{job:group.job,request:imageRequest,event});
      return;
    }
    if(!group.events.some(ev=>(ev.role==="codex" || ev.kind==="Summary") &&
        /\.(?:png|jpe?g|gif|webp)\b/i.test(ev.text)))return;
    post("taskImages",{job:group.job,request:imageRequest});
  }

  function downloadButton(name,save,large=false){
    const label=t("Download {name}",{name});
    const button=btn(large?t("Download original"):"","image-download",save,"download");
    button.title=label;
    button.setAttribute("aria-label",label);
    return button;
  }

  function saveResult(status){
    if(status==="cancelled")return;
    if(modal.dataset.image)modal.append($("toast"));
    if(status==="saved")toast(t("Image saved"));
    else if(status==="stale")toast(t("The preview changed. Reopen the image and try again."));
    else if(status==="extension")toast(t("Keep the original file extension when saving."));
    else toast(t("Could not save the image. Try another folder."));
  }

  function openImage(image,name,save){
    const full=image.cloneNode(false);
    const viewer=el("div","image-viewer");
    const toggle=btn("","image-toggle",()=>{
      const zoom=viewer.classList.toggle("actual-size");
      toggle.title=zoom?t("Fit to window"):t("Actual size");
      toggle.setAttribute("aria-label",toggle.title);
    });
    toggle.title=t("Actual size");
    toggle.setAttribute("aria-label",toggle.title);
    toggle.append(full);
    viewer.append(toggle);
    show(name,[viewer]);
    modal.dataset.image="true";
    $("modalTitle").after(downloadButton(name,save,true));
  }

  function showImages(data){
    if(!s || data.path!==s.path || data.job!==selected || data.request!==imageRequest || !data.images?.length)return;
    const feed=$("feed"),thread=$("thread");
    const chat=isChat(data.job),galleries=new Map();
    if(chat){
      for(const row of feed.querySelectorAll("[data-image-event]")){
        row.querySelector(".image-gallery")?.remove();
        row.querySelector(".load-image").hidden=false;
      }
    }
    let first=true;
    for(const [index,item] of data.images.entries()){
      if(!/^data:image\/(png|jpeg|gif|webp);base64,/.test(item.src))continue;
      if(chat&&!Number.isSafeInteger(item.event))continue;
      const target=chat?feed.querySelector('[data-image-event="'+item.event+'"]'):
        feed.querySelector(".answer:last-child,.answer:has(+.file-result)");
      if(chat&&!target)continue;
      let gallery=galleries.get(target);
      if(!gallery){
        gallery=el("div","image-gallery");
        galleries.set(target,gallery);
        if(target)target.prepend(gallery);
        else feed.insertBefore(gallery,feed.querySelector(".file-result"));
      }
      const image=el("img");
      image.alt=item.name;
      image.draggable=false;
      const {job,request,path}=data;
      const save=()=>post("saveImage",{path,job,request,index,language});
      const card=el("div","image-card");
      card.hidden=true;
      const frame=btn("","image-frame",()=>openImage(image,item.name,save));
      frame.title=t("Enlarge {name}",{name:item.name});
      frame.setAttribute("aria-label",frame.title);
      frame.append(image,icon("maximize-2"));
      const caption=el("span","image-caption");
      const dimensions=el("span","image-size");
      caption.append(el("span","truncate",item.name),dimensions,downloadButton(item.name,save));
      card.append(frame,caption);
      if(chat)card.append(btn(t("Use in project"),"use-asset",()=>{
        collaboration.useAsset(item,{path,job,request,index});
      },"folder-plus"));
      gallery.append(card);
      image.onload=()=>{
        if(!gallery.isConnected || data.request!==imageRequest)return;
        const follow=thread.scrollHeight-thread.scrollTop-thread.clientHeight<90;
        dimensions.textContent=image.naturalWidth+" × "+image.naturalHeight;
        if(chat)target.querySelector(".load-image").hidden=true;
        card.hidden=false;
        // Repainting a chat re-loads its earlier images too. Keep the latest
        // turn visible unless the user scrolled up or opened a specific image.
        if(chat && !focusedImageEvent && follow){
          thread.scrollTop=thread.scrollHeight;
        }else if(first && follow){
          const top=gallery.getBoundingClientRect().top-thread.getBoundingClientRect().top;
          if(top<0 || top+card.offsetHeight>thread.clientHeight)
            thread.scrollTop+=top-16;
        }
        first=false;
      };
      image.onerror=()=>card.remove();
      image.src=item.src;
    }
  }
  return {render:renderFeed,updateChatActivity,updatePreview,interrupted,requestImages,showImages,saveResult,requestFiles,showFiles,outputResult};
})();
