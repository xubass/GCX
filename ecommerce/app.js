'use strict';
const $ = id => document.getElementById(id);
const icons = {
 search:'M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0M15 15l6 6',
 heart:'M12 21C-6 10 6-2 12 6 18-2 30 10 12 21Z',
 bag:'M4 7h16l1 14H3ZM8 9V6a4 4 0 0 1 8 0v3',
 arrow:'M3 12h17m-7-7 7 7-7 7',
 truck:'M2 17V5h13v12H8m7-9h4l3 5v4h-2M8 18a2 2 0 1 1-4 0 2 2 0 1 1 4 0m12 0a2 2 0 1 1-4 0 2 2 0 1 1 4 0',
 shield:'M12 2 3 6q0 13 9 16 9-3 9-16ZM8 12l3 3 5-6',
 return:'M3 10a9 9 0 1 1 1 7M3 4v6h6',
 plus:'M4 12h16M12 4v16'
};
const icon = name => `<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${icons[name]}"/></svg>`;
document.querySelectorAll('[data-icon]').forEach(n=>n.innerHTML=icon(n.dataset.icon));
const cats=['全部分类','数码配件','家居美学','服饰穿搭','咖啡茶饮'];
const products=[
 ['云朵无线降噪耳机',1,499,699,4.9,2368,'热卖','燕麦白 暮灰色','efe9df','dcccb6','877661'],
 ['落日蘑菇台灯',2,169,229,4.8,1586,'新品','琥珀橙 奶油白','f5e7db','e97838','9c3619'],
 ['原野水洗帆布托特包',3,129,129,4.9,936,'人气','苔藓绿 沙岩色','e7ebe3','828568','414934'],
 ['八角意式摩卡壶',4,239,299,4.8,1207,'精选','经典银 石墨黑','e9e6e2','c9c9c6','525253'],
 ['山谷便携蓝牙音箱',1,259,319,4.7,705,'折扣','松针绿 陶土红','e4eae6','718678','2e4338'],
 ['素陶细颈花瓶',2,89,89,4.9,640,'手作','砂白 岩灰','f3e9df','e2c7a3','ab8667'],
 ['漫游纯棉棒球帽',3,99,139,4.8,1834,'热卖','靛蓝 杏色','e6e9ef','556683','232f46'],
 ['晨光陶瓷马克杯',4,69,89,4.9,3026,'人气','焦糖棕 奶白色','f3e6d9','c48556','87482a'],
 ['复古机械键盘',1,369,369,4.8,562,'新品','云灰 奶茶','ebe9e5','cac3b4','807768'],
 ['静时榉木挂钟',2,159,199,4.7,740,'精选','原木色 胡桃色','f3ece1','be9161','91633e'],
 ['微风宽松短袖 T 恤',3,119,159,4.9,1529,'折扣','S M L XL','e4eae9','839c98','415955'],
 ['日晒精品咖啡豆',4,98,98,4.9,889,'新烘焙','整豆 手冲研磨','f0e5db','9d5239','522d23']
].map(([name,cat,price,old,score,sales,tag,opts,bg,c,d],id)=>({id,name,cat,price,old,score,sales,tag,opts:opts.split(' '),bg,c,d}));
let serial=0;
function art(p,hero=false){
 const k='a'+serial++, C='#'+p.c,D='#'+p.d;
 const g='url(#'+k+'g)',m='url(#'+k+'m)';
 const rect=(x,y,w,h,r,f=g)=>`<rect x="${x}" y="${y}" width="${w}" height="${h}" rx="${r}" fill="${f}"/>`;
 const path=(d,f=g,s='none',w=1)=>`<path d="${d}" fill="${f}" stroke="${s}" stroke-width="${w}" stroke-linecap="round"/>`;
 const line=(d,s,w)=>path(d,'none',s,w);
 const dot=(x,y,r,f)=>`<circle cx="${x}" cy="${y}" r="${r}" fill="${f}"/>`;
 const repeat=(n,fn)=>Array.from({length:n},(_,i)=>fn(i)).join('');
 const drawings=[
 ()=>`<g transform="rotate(-19 150 118)">
 ${line('M66 153V108a84 84 0 0 1 168 0v45',D,18)}
 ${line('M65 132V105a85 85 0 0 1 170 0v27',m,15)}
 ${line('M66 87C78 -2 218 -5 234 87',g,22)}
 ${line('M69 73C95 -4 213 6 230 72','#fff9ec',3)}
 ${repeat(2,i=>`<g transform="${i?'translate(300) scale(-1 1)':''} rotate(-14 78 157)">
 ${rect(76,109,44,103,22,D)}${rect(73,107,43,102,21,g)}
 ${rect(56,106,37,102,18,m)}${rect(42,109,44,96,22,g)}
 ${rect(39,114,42,86,21,'#f3ebde')}${rect(42,117,37,80,18,g)}
 ${line('M50 136q4-15 16-12','#fff8eb',2)}${rect(48,164,3,15,2,D)}</g>`)}
 </g>`,
 ()=>rect(135,95,30,101,9)+rect(98,186,104,14,7)+rect(90,194,120,9,5,D)+line('M207 124v35',D,2)+dot(207,161,4,D)+path('M53 126a97 95 0 0 1 194 0Q150 137 53 126')+path('M69 97Q82 43 148 39Q95 51 69 97','#ffffff65')+path('M53 126Q150 120 247 126Q150 141 53 126','#ffd79a'),
 ()=>line('M104 105Q103 -48 172 98M132 98Q173 -48 196 104',D,10)+path('M58 78L232 71L248 195L83 211L54 194Z',D)+path('M58 78L224 77L236 198L82 210Z')+line('M105 99Q91 -42 174 94',C,11)+line('M66 89L220 87M83 205L71 97','#ffffff66',1)+rect(128,118,43,23,1,'#efe6d2')+line('M137 128h24m-21 5h17',D,2),
 ()=>line('M182 66Q249 43 220 104L199 137','#292621',15)+rect(128,23,27,19,6,'#312b26')+path('M70 58L139 37L197 54L174 133H108L86 83Z',m)+path('M90 56L119 56L128 133H107Z',D)+path('M119 56L165 56L156 133H128Z','#eeeae3')+path('M165 56H197L175 133H156Z',g)+rect(103,128,76,13,3,'#35302c')+path('M105 141H177L197 197Q140 213 85 197Z',m)+path('M122 141H160L168 204H114Z','#eeeae3')+dot(142,97,10,D)+dot(142,97,7,'#eeeae3'),
 ()=>rect(51,59,198,137,25)+rect(59,70,179,116,21,D)+repeat(29,i=>line('M'+(68+i*5.7)+' 86v84',C,2))+rect(122,112,54,26,4,'#e7d6b8')+rect(170,53,40,8,4,D),
 ()=>path('M124 32H176Q160 85 193 108C246 148 217 209 180 209H120C80 209 55 148 107 108Q140 85 124 32')+rect(122,29,56,8,4,D),
 ()=>path('M58 151Q62 44 158 51Q237 58 230 156Z')+path('M58 149Q86 123 180 146L250 176Q211 199 154 179Z',D)+line('M155 53Q111 66 113 137',D,2)+dot(151,50,6,D)+path('M142 112l13-24 14 24Z','#fff'),
 ()=>line('M194 91Q269 69 228 137Q218 151 190 153',C,16)+path('M65 63H204Q206 191 174 196H100Q65 192 65 63')+rect(65,59,139,13,7,D)+line('M78 82q1 68 15 84','#fff5',4),
 ()=>`<g transform="rotate(-12 150 120)">${rect(23,66,254,116,10)}${repeat(60,i=>rect(30+i%12*20,73+Math.floor(i/12)*20,17,17,3,i===11?'#c75f24':i%12?'#faf6ed':D))}${rect(90,153,99,17,3,'white')}</g>`,
 ()=>dot(150,117,93,g)+dot(150,117,83,'#fffbef')+repeat(12,i=>dot(150+70*Math.sin(i*Math.PI/6),117+70*Math.cos(i*Math.PI/6),3,D))+line('M118 93L150 117L194 82','#443831',5)+dot(150,117,6,D),
 ()=>path('M115 34Q150 57 185 34L226 51L263 105L222 128L206 102V205H94V102L78 128L37 105L74 51Z')+line('M117 36Q150 76 183 36',D,6)+rect(164,92,28,31,3,C),
 ()=>path('M95 32H207L220 202L79 209Z')+rect(93,37,115,8,1,D)+rect(103,78,90,88,2,'#ffedd1')+dot(148,112,20,C)+line('M118 143h59m-48 8h38',D,3)
 ];
 return `<svg viewBox="0 0 300 235" aria-hidden="true"><defs>
 <linearGradient id="${k}g" x2="100%" y2="18%"><stop stop-color="${D}"/><stop offset=".22" stop-color="${C}"/><stop offset=".38" stop-color="${C}"/><stop offset=".4" stop-color="${C}"/><stop offset="1" stop-color="${D}"/></linearGradient>
 <linearGradient id="${k}m"><stop stop-color="#756958"/><stop offset=".28" stop-color="#fffdf6"/><stop offset=".62" stop-color="#b6ada1"/><stop offset="1" stop-color="#635749"/></linearGradient>
 <radialGradient id="${k}s"><stop stop-color="#4c311f" stop-opacity=".32"/><stop offset="1" stop-color="#624125" stop-opacity="0"/></radialGradient></defs>
 <ellipse cx="155" cy="207" rx="112" ry="14" fill="url(#${k}s)"/><g style="filter:drop-shadow(4px 7px 5px #43291426)">${drawings[p.id]()}</g></svg>`;
}

let wishes=[],cart=[],promo=false,category=0,only=false,slide=0,timer;
try{
 const saved=JSON.parse(localStorage.getItem('shiwu-v1'));
 if(saved){
  wishes=saved.wishes.filter(id=>products[id]);
  cart=saved.cart.filter(l=>products[l.id]?.opts.includes(l.opt)&&Number.isInteger(l.qty)&&l.qty>0);
  promo=saved.promo===true;
 }
}catch{}
function toast(msg){
 const t=$('toast');t.textContent=msg;
 (document.querySelector('dialog[open]')||document.body).append(t);
 t.classList.add('show');clearTimeout(timer);
 timer=setTimeout(()=>t.classList.remove('show'),1900);
}
function save(){
 try{localStorage.setItem('shiwu-v1',JSON.stringify({wishes,cart,promo}))}catch{toast('浏览器限制存储，仅本次有效')}
 badges();
}
function badges(){
 $('wish').lastElementChild.textContent=wishes.length;
 $('bag').lastElementChild.textContent=cart.reduce((a,l)=>a+l.qty,0);
 $('wish').setAttribute('aria-pressed',only);
}
const slides=[
 [0,'听见生活的留白','云朵无线降噪耳机 · 轻盈包耳，沉浸好声音'],
 [1,'留一盏暖光','落日蘑菇台灯 · 柔和漫射，点亮阅读时光'],
 [3,'慢煮清晨时光','八角意式摩卡壶 · 在家享受浓郁咖啡香']
];
function banner(delta){
 slide=(slide+delta+slides.length)%slides.length;
 const [id,title,desc]=slides[slide];
 $('scene').innerHTML=art(products[id]);
 $('headline').textContent=title;$('sub').textContent=desc;
 $('issue').textContent='0'+(slide+1);$('page').textContent='0'+(slide+1)+' / 03';
}
$('prev').onclick=()=>banner(-1);$('next').onclick=()=>banner(1);
$('shop').onclick=()=>details(slides[slide][0]);
const price=p=>`<strong>¥${p.price}</strong> <del>¥${p.old}</del>`;
const fav=p=>`<button class="favorite" data-fav="${p.id}" aria-label="收藏${p.name}" aria-pressed="${wishes.includes(p.id)}">${icon('heart')}</button>`;
function render(){
 badges();
 const q=$('query').value.trim().toLowerCase();
 const list=products.filter(p=>(!only||wishes.includes(p.id))&&(!category||category===p.cat)&&(!$('sale').checked||p.price<p.old)&&(p.name+cats[p.cat]+p.opts.join(' ')).toLowerCase().includes(q));
 list.sort([(a,b)=>a.id-b.id,(a,b)=>a.price-b.price,(a,b)=>b.price-a.price,(a,b)=>b.sales-a.sales][$('sort').selectedIndex]);
 $('heading').textContent=only?'我的心愿单':q?'搜索结果':'精选好物';
 $('count').textContent=list.length+' 件商品';
 $('reset').hidden=!(q||category||only||$('sale').checked||$('sort').selectedIndex);
 $('cats').innerHTML=cats.map((s,i)=>`<button data-cat="${i}" aria-pressed="${category===i}">${s}</button>`).join('');
 $('grid').innerHTML=list.map(p=>`<article>
 <button class="image" style="background:#${p.bg}" data-detail="${p.id}" aria-label="查看${p.name}详情">${art(p)}<span>${p.tag}</span></button>${fav(p)}
 <div class="info"><button class="name" data-detail="${p.id}">${p.name}</button>
 <div class="meta"><em>★</em> ${p.score}　·　已售 ${p.sales} 件</div>
 <div class="row">${price(p)}<button class="quick" data-add="${p.id}" aria-label="加入购物车" title="默认规格加入购物车">${icon('plus')}</button></div></div></article>`).join('')||'<p class="empty">暂无符合条件的好物，试试重置筛选。</p>';
}
function reset(){
 category=0;only=false;$('query').value='';$('sale').checked=false;$('sort').selectedIndex=0;
}
$('nav').innerHTML=cats.slice(1).map((s,i)=>`<a href="#goods" data-nav="${i+1}">${s}</a>`).join('');
$('reset').onclick=()=>{reset();render()};
$('wish').onclick=()=>{const on=!only;reset();only=on;render();$('goods').scrollIntoView()};
$('query').oninput=()=>{render();$('goods').scrollIntoView()};
$('sale').onchange=$('sort').onchange=render;
const stepper=(qty,i)=>`<div class="step"><button data-step="-1" data-index="${i}" aria-label="减少" ${qty<=1?'disabled':''}>−</button>${qty}<button data-step="1" data-index="${i}" aria-label="增加">+</button></div>`;
let selected,opt,qty;
function details(id){
 selected=products[id];opt=selected.opts[0];qty=1;
 drawDetail();$('detail').showModal();
}
function drawDetail(){
 const p=selected;
 $('detail').innerHTML=`<button data-close aria-label="关闭">×</button>
 <div class="preview" style="background:#${p.bg}">${art(p)}</div>
 <div class="detailBody"><h2>${p.name}</h2><p>${price(p)}</p>
 <p>颜色 / 规格</p><div class="opts">${p.opts.map(o=>`<button data-opt="${o}" aria-pressed="${o===opt}">${o}</button>`).join('')}</div>
 <div class="row amount">数量 ${stepper(qty,-1)}</div>
 <button class="primary" data-confirm>加入购物车　¥${qty*p.price}</button></div>`;
}
function add(id,o,n){
 const l=cart.find(l=>l.id===id&&l.opt===o);
 if(l)l.qty+=n;else cart.push({id,opt:o,qty:n});
 toast('已加入购物车 · '+o);save();
}
function totals(){
 const sum=cart.reduce((a,l)=>a+products[l.id].price*l.qty,0);
 const fee=sum&&sum<299?10:0,discount=promo&&sum>=100?20:0;
 return {sum,fee,discount,total:sum+fee-discount};
}
function drawCart(){
 const {sum,fee,discount,total}=totals();
 $('shipping').innerHTML=(sum>=299?'已享受包邮':'商品满 ¥299 包邮，还差 ¥'+(299-sum))+`<progress max="299" value="${Math.min(sum,299)}"></progress>`;
 $('lines').innerHTML=cart.map((l,i)=>{
 const p=products[l.id];
 return `<div class="line"><div style="background:#${p.bg}">${art(p)}</div><section><b>${p.name}</b>
 <p>${l.opt} · ¥${p.price}</p>${stepper(l.qty,i)}</section><button data-remove="${i}">删除</button></div>`;
 }).join('')||'<div class="empty">购物车还是空的<p><button data-browse>去逛逛 →</button></p></div>';
 $('coupon').hidden=!sum;
 $('coupon').querySelector('button').textContent=promo?'取消优惠':'使用';
 const input=$('coupon').querySelector('input');input.disabled=promo;input.value=promo?'WELCOME20':'';
 $('bill').innerHTML=`<p>商品小计 <span>¥${sum}</span></p><p>运费 <span>¥${fee}</span></p><p>优惠${promo&&!discount?'（未满 ¥100）':''}<span>− ¥${discount}</span></p><h3>合计 <span>¥${total}</span></h3>`;
 $('checkout').disabled=!sum;
}
$('bag').onclick=()=>{drawCart();$('cart').showModal()};
$('coupon').onsubmit=e=>{
 e.preventDefault();
 if(promo)promo=false;
 else if(e.target.querySelector('input').value.trim().toUpperCase()!=='WELCOME20')return toast('优惠码无效');
 else if(totals().sum<100)return toast('商品满 ¥100 可用');
 else promo=true;
 toast(promo?'已优惠 ¥20':'优惠已取消');save();drawCart();
};
$('checkout').onclick=()=>{
 if(!cart.length)return;
 $('receipt').textContent='订单号 SW'+Date.now()+' · ¥'+totals().total;
 cart=[];promo=false;save();$('cart').close();$('success').showModal();
};
document.addEventListener('click',e=>{
 const b=e.target.closest('button,a');if(!b)return;
 const d=b.dataset;
 if('close' in d)b.closest('dialog').close();
 if('browse' in d){$('cart').close();reset();render();$('goods').scrollIntoView()}
 if(d.nav){reset();category=+d.nav;render()}
 if(d.cat){category=+d.cat;render()}
 if(d.detail)details(+d.detail);
 if(d.fav){
  const id=+d.fav,on=wishes.includes(id);
  wishes=on?wishes.filter(x=>x!==id):[...wishes,id];
  toast(on?'已取消收藏':'已收藏到心愿单');save();render();
 }
 if(d.add)add(+d.add,products[+d.add].opts[0],1);
 if(d.opt){opt=d.opt;drawDetail()}
 if('confirm' in d){$('detail').close();add(selected.id,opt,qty)}
 if(d.step){
  if(+d.index===-1){qty=Math.max(1,qty+Number(d.step));drawDetail()}
  else {const l=cart[d.index];l.qty=Math.max(1,l.qty+Number(d.step));save();drawCart()}
 }
 if(d.remove){cart.splice(+d.remove,1);if(!cart.length)promo=false;toast('已移除商品');save();drawCart()}
});
document.querySelectorAll('dialog').forEach(el=>{
 el.onclick=e=>{
  const r=el.getBoundingClientRect();
  if(e.target===el&&(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom))el.close();
 };
});
banner(0);render();