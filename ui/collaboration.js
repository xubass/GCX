"use strict";
// Draft attachments belong to one project's next Work task, never a reply or a Chat message.
const collaboration=(()=>{
  const drafts=new Map();
  const invalid="Choose up to four PNG, JPEG or WebP images under 16 MiB in total.";
  const targets={auto:"Auto detect",desktop:"Desktop only",mobile:"Mobile only",both:"Desktop and mobile",
    images:"Finished images only"};
  const draft=()=>drafts.get(s.path)||{visual:false,images:[]};
  const clear=path=>drafts.delete(path);
  const hasDraft=path=>path?drafts.has(path):drafts.size>0;
  function checkbox(name,checked){
    const box=el("input","collab-check");
    box.type="checkbox";
    box.checked=checked;
    box.setAttribute("aria-label",name);
    return box;
  }
  function plan(event,finished){
    let value;
    try {value=JSON.parse(event.text)}catch{return detail(event.text)}
    if(!Array.isArray(value?.plan)||!Array.isArray(value?.checks))return detail(event.text);
    const panel=el("details","gemini-plan");
    panel.dataset.event=String(event.id);
    panel.open=!finished;
    const title=el("summary");
    title.append(icon("list-checks"),el("strong","",t("Gemini plan")),
      el("span","",t("{n} steps · {m} checks",{n:value.plan.length,m:value.checks.length})),icon("chevron-down"));
    panel.append(title);
    for(const key of ["plan","checks"]){
      const list=el(key==="plan"?"ol":"ul");
      if(key==="checks")panel.append(el("strong","",t("Acceptance criteria")));
      for(const item of value[key])list.append(el("li","",item));
      panel.append(list);
    }
    return panel;
  }
  function read(file){
    return new Promise((resolve,reject)=>{
      const reader=new FileReader();
      reader.onload=()=>resolve(reader.result);
      reader.onerror=()=>reject();
      reader.readAsDataURL(file);
    });
  }
  function imageDialog(initial=[]){
    if(!s||chatMode||replyMode(s))return;
    const path=s.path, existing=[...draft().images];
    const visual=checkbox(t("Local visual checks"),draft().visual&&draftAccess!=="read");
    visual.disabled=draftAccess==="read";
    const target=el("select","collab-topic visual-target");
    target.setAttribute("aria-label",t("Check scope"));
    for(const [key,name] of Object.entries(targets)){
      const option=el("option","",t(name));
      option.value=key;
      target.append(option);
    }
    target.value=draft().visualTarget||"auto";
    const body=el("section","visual-settings");
    const grid=el("div","visual-grid");
    const error=el("div","visual-error");
    error.setAttribute("role","alert");
    const picker=el("input");
    picker.type="file";
    picker.hidden=true;
    picker.multiple=true;
    picker.accept="image/png,image/jpeg,image/webp";
    const add=btn(t("Add images"),"secondary",()=>picker.click(),"image");
    const cancel=btn(t("Cancel"),"secondary",()=>closeModal());
    const ok=btn(t("Apply"),"primary",()=>{
      if(s.path!==path)return;
      revision++;
      if(existing.length||visual.checked)drafts.set(path,{images:existing,visual:visual.checked,visualTarget:target.value});
      else clear(path);
      closeModal();
      updateComposer();
    });
    const draw=()=>{
      grid.replaceChildren();
      existing.forEach((src,index)=>{
        const name=t("Image {n}",{n:index+1});
        const frame=el("div","visual-item");
        const image=el("img");
        image.src=src;image.alt=name;
        const zoom=btn("","visual-zoom",()=>frame.classList.toggle("enlarged"));
        zoom.title=t("Enlarge {name}",{name});
        zoom.append(image);
        const caption=el("label");
        caption.append(el("span","truncate",name),smallIcon("x",t("Remove image"),()=>{existing.splice(index,1);draw()}));
        frame.append(zoom,caption);grid.append(frame);
      });
      add.disabled=existing.length>=4;
    };
    const load=async files=>{
      if(!files.length||ok.disabled)return;
      error.textContent="";
      if(existing.length+files.length>4||files.some(file=>!/^image\/(png|jpeg|webp)$/.test(file.type))
          ||files.reduce((size,f)=>size+f.size,0)+existing.reduce((size,img)=>size+img.split(",")[1].length*.75,0)>16*1024*1024){
        error.textContent=t(invalid);return;
      }
      ok.disabled=add.disabled=true;
      try {
        const images=await Promise.all(files.map(read));
        if(existing.length+images.length>4)throw Error();
        existing.push(...images);
      }catch{error.textContent=t(invalid)}
      finally{ok.disabled=false;draw()}
    };
    picker.onchange=()=>{load([...picker.files]);picker.value=""};
    body.append(info(t("Send reference images to Gemini with your next Work task. Codex receives the design instructions.")));
    body.append(grid,picker,add,error);
    body.append(info(t("Up to four images, 16 MiB total. GCX sends JPEG copies without metadata."),"small"));
    body.append(pair(t("Local visual checks"),visual.disabled?t("Available for tasks that allow edits."):
      t("Ask Codex to check the result locally. Gemini reviews the written report without screenshots."),"list-checks",visual));
    const scope=el("div","visual-scope");
    const row=el("label","collab-heading");
    row.append(el("span","",t("Check scope")),target);
    scope.append(row);
    body.append(scope);
    visual.onchange=()=>{
      scope.hidden=!visual.checked;
      if(visual.checked)scope.scrollIntoView({block:"nearest"});
    };
    visual.onchange();
    show(t("Reference images and local checks"),[body],[cancel,ok]);
    body.onpaste=e=>{if(e.clipboardData?.files.length){e.preventDefault();load([...e.clipboardData.files])}};
    draw();
    if(initial.length)load(initial);
  }

  function useAsset(item,identity){
    if(s.active)return warn(t("Finish the current task before adding context."));
    const image=el("img","asset-preview");image.src=item.src;image.alt=item.name;
    confirmBox(t("Add this image to the project?"),[image,detail("assets/gemini/"+item.name),
      info(t("GCX will save the original without overwriting files and add its path to your Work draft."),"small")],
      t("Use in project"),()=>post("useAsset",identity));
  }
  function submission(){
    const {images,visual,visualTarget}=draft();
    return {collaborate:true,...(images.length?{images}:{}),
      ...(visual&&draftAccess!=="read"?{visual:true,visualTarget:visualTarget||"auto"}:{})};
  }
  function update(){
    const hidden=chatMode||replyMode(s);
    $("attachments").hidden=hidden;
    $("attachments").disabled=saving;
    const strip=$("visualDraft"),{images,visual,visualTarget}=draft();
    const key=JSON.stringify([s.path,language,hidden,visual,visualTarget,draftAccess,queueMode(),images.map(img=>img.length)]);
    if(strip.dataset.key===key&&strip.firstChild?.dataset?.revision===String(revision))return;
    strip.dataset.key=key;
    strip.hidden=hidden||!images.length&&!visual;
    strip.replaceChildren();
    if(strip.hidden)return;
    const edit=btn("","draft-images",()=>imageDialog());
    edit.dataset.revision=String(revision);
    for(const src of images){const img=el("img");img.src=src;img.alt="";edit.append(img)}
    const text=[queueMode()?t("Next queued task"):"",images.length?t("{n} references",{n:images.length}):"",
      visual?(draftAccess==="read"?t("Local visual checks off in read-only mode"):t("Local visual checks")):"",
      visual&&draftAccess!=="read"?t(targets[visualTarget||"auto"]):""].filter(Boolean);
    edit.append(el("span","truncate",text.join(" · ")));
    strip.append(edit,smallIcon("x",t("Remove visual options"),()=>{clear(s.path);update()}));
  }
  let revision=0;
  function receive(data){
    if(data.type==="assetAdded"){
      if(data.path===s.path){
        if(!s.active&&chatMode&&selected===data.job){
          changeView(false,"");
          const text=[entry.value,data.name].filter(Boolean).join("\n");
          if(text.length<=2800)entry.value=text;
          render();entry.focus();
        }
        toast(t("Image saved")+" · "+data.name);
      }
    }else return false;
    return true;
  }
  function init(){
    $("attachments").onclick=()=>imageDialog();
    entry.addEventListener("paste",e=>{
      if(s&&!chatMode&&!replyMode(s)&&!saving&&e.clipboardData?.files.length){
        e.preventDefault();imageDialog([...e.clipboardData.files]);
      }
    });
  }
  return {init,receive,update,submission,clear,hasDraft,plan,useAsset};
})();
