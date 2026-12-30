"use strict";

// The marks navigate only the user messages in the displayed thread.
function setupTurnHistory(){
  const thread=$("thread"), feed=$("feed"), rail=$("turnHistory"), preview=$("turnPreview");
  const layout=$("layout"), clock=preview.querySelector("time");
  let rows=[], current=-1, shown=-1, jumpTop=null, pending=false, enlarged=[];

  function positionRail(){
    const step=rail.firstElementChild?.offsetHeight;
    if(!step || !thread.clientHeight)return;
    // Match the sidebar grip's midpoint even when the composer grows.
    // Fit a whole number of rows between the header and the composer.
    const pane=thread.getBoundingClientRect(), frame=layout.getBoundingClientRect();
    const middle=frame.top+frame.height/2-pane.top;
    const margin=Math.min(pane.height/2,8+Math.min(rows.length,3)*step/2);
    const center=Math.max(margin,Math.min(middle,pane.height-margin));
    const room=2*(Math.min(center,pane.height-center)-8);
    rail.style.top=center+"px";
    rail.style.maxHeight=Math.min(pane.height,Math.max(1,Math.floor(room/step))*step)+"px";
    if(shown>=0)positionPreview();
  }

  function wave(position){
    // A continuous peak follows the pointer across the gaps between marks.
    const next=[], radius=3.5;
    if(position!=null && rows.length>1){
      const first=Math.max(0,Math.ceil(position-radius));
      const last=Math.min(rows.length-1,Math.floor(position+radius));
      for(let i=first;i<=last;i++){
        const mark=rail.children[i];
        const strength=(1+Math.cos(Math.PI*(i-position)/radius))/2;
        mark.style.setProperty("--wave",strength.toFixed(3));
        next.push(mark);
      }
    }
    for(const mark of enlarged)if(!next.includes(mark))mark.style.removeProperty("--wave");
    enlarged=next;
  }

  function followPointer(e){
    const mark=e.target;
    if(e.pointerType==="touch" || mark.parentNode!==rail)return;
    const index=Number(mark.dataset.index);
    if(rows.length>1)wave(index+e.offsetY/mark.offsetHeight-.5);
    if(index!==shown)show(index);
  }

  function show(index){
    const row=rows[index], time=row.querySelector("time");
    shown=index;
    $("turnPosition").textContent=(index+1)+" / "+rows.length;
    clock.dateTime=time.dateTime;
    clock.textContent=new Date(time.dateTime).toLocaleString(language,{
      month:"short",day:"numeric",hour:"2-digit",minute:"2-digit",hourCycle:"h23"
    });
    $("turnText").textContent=row.querySelector(".message").textContent;
    preview.hidden=false;
    positionPreview();
  }
  function positionPreview(){
    const mark=rail.children[shown];
    const center=mark.getBoundingClientRect().top+mark.offsetHeight/2-thread.getBoundingClientRect().top;
    const top=Math.min(center-preview.offsetHeight/2,thread.clientHeight-preview.offsetHeight-6);
    preview.style.top=Math.max(6,top)+"px";
  }
  function hide(){shown=-1;preview.hidden=true}

  function select(index){
    const mark=rail.children[index];
    if(current!==index){
      const previous=rail.children[current];
      if(previous){
        previous.removeAttribute("aria-current");
        previous.tabIndex=-1;
      }
      current=index;
      mark.setAttribute("aria-current","location");
      mark.tabIndex=0;
    }
    if(mark.offsetTop<rail.scrollTop || mark.offsetTop+mark.offsetHeight>rail.scrollTop+rail.clientHeight){
      const slots=Math.max(1,Math.floor(rail.clientHeight/mark.offsetHeight));
      rail.scrollTop=mark.offsetTop-Math.floor((slots-1)/2)*mark.offsetHeight;
    }
  }

  function sync(){
    pending=false;
    if(!rows.length || !thread.clientHeight)return;
    // Several short turns can share the same scroll position near the end.
    if(thread.scrollTop===jumpTop)return select(current);
    jumpTop=null;
    if(thread.scrollHeight-thread.clientHeight-thread.scrollTop<2)return select(rows.length-1);
    // Messages are ordered vertically. Avoid measuring every turn on each scroll.
    const line=thread.getBoundingClientRect().top+Math.min(68,thread.clientHeight/4);
    let first=0, end=rows.length;
    while(first+1<end){
      const mid=Math.floor((first+end)/2);
      if(rows[mid].getBoundingClientRect().top<=line)first=mid;
      else end=mid;
    }
    select(first);
  }
  function schedule(){
    if(!pending){pending=true;requestAnimationFrame(sync)}
  }

  function jump(index){
    hide();
    const row=rows[index];
    thread.scrollTop+=row.getBoundingClientRect().top-thread.getBoundingClientRect().top-16;
    jumpTop=thread.scrollTop;
    select(index);
    if(!matchMedia("(prefers-reduced-motion: reduce)").matches)
      row.querySelector(".message").animate({boxShadow:["0 0 0 2px var(--focus)","0 0 0 2px transparent"]},1050);
  }

  rail.onkeydown=e=>{
    if(e.key==="Escape"){
      e.stopPropagation();
      hide();
      thread.focus({preventScroll:true});
      return;
    }
    const index=Number(e.target.dataset.index);
    const next={ArrowUp:index-1,ArrowDown:index+1,Home:0,End:rows.length-1};
    if(!Object.hasOwn(next,e.key))return;
    e.preventDefault();
    const target=Math.max(0,Math.min(rows.length-1,next[e.key]));
    rail.children[target].focus();
  };
  rail.onpointermove=followPointer;
  rail.onpointerleave=rail.onpointercancel=()=>{wave(null);hide()};
  rail.onfocusout=e=>{
    wave(null);
    hide();
    e.target.tabIndex=-1;
    if(current>=0)rail.children[current].tabIndex=0;
  };
  thread.addEventListener("scroll",schedule);
  const observer=new ResizeObserver(()=>{positionRail();schedule()});
  observer.observe(layout);
  observer.observe($("notice"));
  observer.observe(thread);
  observer.observe(feed);

  return function drawTurnHistory(){
    wave(null);
    hide();
    $("turnText").textContent="";
    current=-1;
    jumpTop=null;
    rows=Array.from(feed.querySelectorAll(":scope > .user"));
    rail.hidden=!rows.length;
    rail.replaceChildren(...rows.map((row,index)=>{
      const mark=btn("","turn-mark",()=>jump(index));
      mark.dataset.index=index;
      mark.tabIndex=-1;
      const text=row.querySelector(".message").textContent.replace(/\s+/g," ").trim();
      mark.setAttribute("aria-label",t("Go to message {number}",{number:index+1})+" · "+text.slice(0,120));
      mark.onpointerenter=e=>{
        // Keyboard scrolling can move a new mark under a stationary mouse.
        if(!rail.querySelector(":focus-visible"))followPointer(e);
      };
      mark.onfocus=()=>{
        if(current>=0)rail.children[current].tabIndex=-1;
        mark.tabIndex=0;
        if(mark.matches(":focus-visible"))wave(index);
        show(index);
      };
      return mark;
    }));
    positionRail();
    schedule();
  };
}
