import { editions, limits, checkRange, validPolicy, project, reprice } from "./quote_math.js";

const fmt = n => n.toLocaleString("zh-CN");
const cash = n => "¥" + fmt(n);
const delta = n => n === 0 ? "不变" : (n > 0 ? "+" : "−") + cash(Math.abs(n));
const esc = s => String(s).replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const number = (id,n) => `<input id="q-${id}" type="number" required inputmode="numeric" min="${limits[id][0]}" max="${limits[id][1]}" step="1" value="${n}">`;
const terms = (name,value) => `<div><dt>${name}</dt><dd>${value}</dd></div>`;
const options = editions.map(s=>`<option>${s}</option>`).join("");
const initial = {edition:editions[1],qps:71,years:1,count:0,install:false,listed:true};

function stairs(p,r,q) {
  const base=p[q.edition].qps, step=p.qps_pack_unit;
  if (!p[q.edition].supports_qps_pack) {
    return `<p class="q-tip">该版本自带 ${base} QPS，不支持单独加购扩容包。</p>`;
  }
  const maxPacks=Math.max(0,Math.ceil((limits.qps[1]-base)/step));
  const span=Math.min(5,maxPacks);
  const first=Math.max(0,Math.min(r.packs-3,maxPacks-span));
  const cellW=span?460/span:92;
  const x=n=>55 + (n-base-first*step)*cellW/step;
  const y=k=>125-(k-first)*21;
  let path=`M 20 ${y(first)} H 55`, marks="";
  for(let i=0;i<=span;i++) {
    const k=first+i, n=Math.min(limits.qps[1],base+step*k);
    if(i) path+=` V ${y(k)} H ${x(n)}`;
    marks+=`<circle cx="${x(n)}" cy="${y(k)}" r="4" fill="#99ded0"/>
      <text x="${x(n)}" y="155" text-anchor="middle">${n}</text>`;
  }
  const focus=x(Math.max(q.qps,base));
  const title=`${q.qps} QPS 需 ${r.packs} 包，年增 ${cash(r.added)}，尚余 ${r.capacity-q.qps} QPS`;
  return `<div class="q-scale"><div><span>扩容年费</span><b>${cash(r.added)}</b></div><span>${r.packs} 包 × ${cash(p.qps_pack_price)}</span></div>
  <svg class="q-plot" viewBox="0 0 550 170" role="img" aria-label="${title}">
    <defs><linearGradient id="q-wash" x1="0" y1="0" x2="0" y2="1"><stop stop-color="#83e2c5" stop-opacity=".34"/><stop offset="1" stop-color="#83e2c5" stop-opacity=".03"/></linearGradient></defs>
    <path d="${path} V133 H20 Z" fill="url(#q-wash)"/>
    <path d="${path}" stroke="#91d8cb" stroke-width="3" fill="none"/>
    ${marks}<path d="M${focus} ${y(r.packs)} V132" stroke="#ffd083" stroke-dasharray="4 4" stroke-width="2"/>
    <circle cx="${focus}" cy="${y(r.packs)}" r="9" fill="#ffce83" stroke="#103d40" stroke-width="3"/>
    <text x="${focus}" y="${y(r.packs)-17}" text-anchor="middle" class="q-dot">${q.qps<base?"≤"+base:q.qps}</text>
  </svg>
  <p class="q-tip">${r.capacity===q.qps ? "当前容量刚好用满" : `还可增加 ${r.capacity-q.qps} QPS，年费不变`}${r.capacity<limits.qps[1] ? `。到 ${r.capacity+1} QPS 需再加 ${cash(p.qps_pack_price)} / 年` : ""}</p>`;
}

export function mountQuotes(root,p,history,{offline=false,targets=[]}={}) {
  root.classList.add("q-lab");
  if(!validPolicy(p)) {
    root.textContent="当前没有可用的报价表，请检查文档版本和访问权限。";
    return;
  }
  const find=id=>root.querySelector("#q-"+id);
  root.innerHTML=`
  <div class="q-head"><h1>报价沙盘</h1><div class="q-jumps"><a href="#q-compare">版本比价</a><a href="#q-impact">调价影响 ↓</a></div></div>
  <div class="q-studio">
    <section class="q-controls">
      <div class="q-line"><h2>采购条件</h2><button type="button" id="q-reset" class="q-link">恢复示例</button></div>
      <label>产品版本<select id="q-edition">${options}</select></label>
      <label for="q-qps">目标并发量　QPS</label>
      <div class="q-stepper"><button id="q-less" aria-label="减少 1 QPS">−</button>${number("qps",71)}<button id="q-more" aria-label="增加 1 QPS">＋</button></div>
      <div class="q-chips" id="q-chips"></div>
      <div class="q-fields"><label>合同年数${number("years",1)}</label><label>挂载连接器数${number("count",0)}</label></div>
      <label class="q-check"><input type="checkbox" id="q-install">包含一次性实施费</label>
      <label class="q-check" id="q-listed-row"><input type="checkbox" id="q-listed">全部接口已在白名单内</label>
      <button id="q-pin" class="q-save">留作对照</button>
      <span class="q-note" role="status" id="q-note"></span>
    </section>
    <section id="q-preview" aria-live="polite"></section>
  </div>
  <div id="q-saved"></div>
  <section class="q-paper" id="q-compare"><div class="q-line"><h2>相同需求，三个版本</h2><span>按合同期总额比较</span></div>
    <div id="q-comparison"></div>
    <details id="q-source"><summary>查看计算依据与适用条件</summary>
      <p>报价政策来源于 ${esc(p.source_doc || "当前生效报价表")}，包含各版本年价、并发额度与实施费。${esc(editions.filter(k=>p[k].supports_qps_pack).join("、") || "支持扩容版本")}每加 ${p.qps_pack_unit} QPS 按整包计费，每包每年 ${cash(p.qps_pack_price)}；定制接口每个 ${cash(p.mcp_connector_price)}。</p>
      <p>软件签约 2 年享 ${+(p.discount_2y*10).toFixed(2)} 折，满 3 年享 ${+(p.discount_3y*10).toFixed(2)} 折并赠送 ${p.free_mcp_on_3y} 个连接器。软件年费按元取整后乘年数，实施和定制只计一次。扩容按合同期内每年保持相同容量估算。</p>
      <p>产品手册对各版本 MCP 挂载能力有相应限制：标准版不支持挂载，企业专享版要求白名单，私有化旗舰版支持原生 MCP。仅比较当前列出的容量、挂载、实施与年限，未计未列明服务。</p>
    </details>
  </section>
  <section class="q-paper" id="q-impact">
    <div class="q-line"><h2>改一个单价，哪些报价要重看？</h2><button class="q-link" id="q-undo">恢复表价</button></div>
    <p>只重算每年扩容费，原始报价和制度保持不变。${offline?"下方为隔离环境产生的演示记录。":"下方为可复核的历史核验记录。"} 点击记录可查重算过程。</p>
    <div class="q-impact-grid">
      <label for="q-price">拟定包价（元 / 年）${number("price",p.qps_pack_price)}</label>
      <div class="q-chips" id="q-prices"></div>
      <div id="q-counts" aria-live="polite"></div>
    </div>
    <div class="q-line q-history-tools">
      <label class="q-check"><input id="q-only" type="checkbox">只看金额变化</label>
      <button id="q-download">导出差额 CSV</button>
    </div>
    <div id="q-history"></div>
    <p class="q-foot">同一需求可能试算多次。每行代表一次核验，差额不能直接累加为合同收益。</p>
  </section>`;
  const keys=Object.keys(initial);
  const get=()=>Object.fromEntries(keys.map(k=>{
    const el=find(k);
    return [k,el.type==="checkbox"?el.checked:el.type==="number"?el.valueAsNumber:el.value];
  }));
  function setAll(next) {
    for(const k of keys) {
      const el=find(k);
      if(el.type==="checkbox") el.checked=next[k];
      else el.value=next[k];
    }
    render();
  }
  function preset(n){find("qps").value=n;render()}
  let pins=[];
  function render(){
    const q=get();
    const bad=["qps","years","count"].find(k=>!checkRange(k,q[k]));
    const names={qps:"目标 QPS",years:"合同年数",count:"连接器数量"};
    find("listed-row").hidden=!q.count;
    find("pin").disabled=true;
    find("note").textContent="";
    find("less").disabled=Number.isFinite(q.qps)&&q.qps<=limits.qps[0];
    find("more").disabled=Number.isFinite(q.qps)&&q.qps>=limits.qps[1];
    const edCfg=p[q.edition]||p[editions[1]];
    const base=edCfg.qps,step=p.qps_pack_unit;
    const rawTargets=edCfg.supports_qps_pack
      ? [base+step*2,base+step*2+1,base+step*3,base+step*4]
      : (base<=20 ? [1,Math.ceil(base/2),base] : [Math.round(base*.25),Math.round(base*.5),Math.round(base*.75),base]);
    const chipTargets=[...new Set(rawTargets)].filter(n=>checkRange("qps",n));
    const chipsBox=find("chips");
    if (chipsBox.dataset.edition!==q.edition || !chipsBox.children.length) {
      chipsBox.dataset.edition=q.edition;
      chipsBox.innerHTML=chipTargets.map(n=>`<button data-qps="${n}">${n}</button>`).join("");
    }
    for(const b of chipsBox.children)b.setAttribute("aria-pressed",Number(b.dataset.qps)===q.qps);
    if(bad) {
      find("preview").innerHTML=`<div class="q-stop"><h2>请核对${names[bad]}</h2><p>请输入 ${limits[bad].join(" 到 ")} 之间的整数。</p></div>`;
      find("comparison").replaceChildren();
      return;
    }
    const plans=editions.map(edition=>project(p,{...q,edition}));
    const best=Math.min(...plans.filter(r=>!r.reason).map(r=>r.total));
    const r=plans[editions.indexOf(q.edition)];
    find("comparison").innerHTML=plans.map((z,i)=>`<button class="q-offer" data-choose="${i}" ${z.reason?"disabled":""} aria-pressed="${editions[i]===q.edition}">
      <span>${editions[i]}${z.total===best?'<b>费用最低</b>':""}</span>
      ${z.reason?`<span>${z.reason}</span>`:`<strong>${cash(z.total)}</strong><span>容量 ${z.capacity} QPS　${z.packs} 个扩容包</span>`}</button>`).join("");
    if(r.reason) {
      find("preview").innerHTML=`<div class="q-stop"><h2>${r.reason}</h2><p>${best===Infinity?"当前没有满足全部条件的版本，请调整容量或挂载要求。":"下方列出了可选版本，点击可切换试算。"}</p></div>`;
      return;
    }
    const annualLabel=r.rate===1?"原价":(+(r.rate*10).toFixed(2))+" 折";
    find("preview").innerHTML=`<div class="q-sum"><div>${q.years} 年合同总额<strong id="q-total">${cash(r.total)}</strong></div>
      <span>${q.edition}<br> 可用 ${r.capacity} QPS</span></div>
      ${stairs(p,r,q)}
      <dl class="q-bill">
        ${terms(`软件费　${annualLabel}，${cash(r.annual)} × ${q.years} 年`,cash(r.software))}
        ${terms(`扩容　${cash(r.added)} × ${q.years} 年`,cash(r.added*q.years))}
        ${terms(`连接器　${q.count} 个，减免 ${r.free} 个`,cash(r.connectors))}
        ${terms(q.install?"首次实施":"不含实施费",cash(r.implementation))}
      </dl>`;
    const duplicate=pins.some(item=>same(item,q));
    find("pin").disabled=duplicate||pins.length>=4;
    find("note").textContent=duplicate?"已在对照中":pins.length>=4?"已有四笔，移除一笔后可再添加。":"";
  }
  function same(a,b){return keys.every(k=>k==="listed"&&!b.count||a[k]===b[k]);}
  function showPins(){
    find("saved").innerHTML=pins.length?`<div class="q-paper"><h2>已留方案</h2>
      <p>相对第一笔比较合同总额。点选方案可恢复全部条件，本次打开期间保留。</p>
      ${pins.map((v,i)=>{const r=project(p,v);return `<div class="q-pinline">
        <button data-use="${i}"><b>${v.edition}　${v.qps} QPS</b>
        <span>${v.years} 年，${v.count} 个连接器，${v.install?"含":"不含"}实施</span>
        <span>年增 ${cash(r.added)}</span><strong>${cash(r.total)}</strong>
        <span>${i?delta(r.total-project(p,pins[0]).total):"基准"}</span></button>
        <button data-drop="${i}" aria-label="移除第 ${i+1} 笔">移除</button></div>`}).join("")}</div>`:"";
  }
  function stepQps(dir){
    const cur=find("qps").valueAsNumber;
    let next;
    if(!Number.isFinite(cur)) next=dir>0?initial.qps:initial.qps-1;
    else if(Number.isInteger(cur)) next=cur+dir;
    else next=dir>0?Math.ceil(cur):Math.floor(cur);
    preset(Math.max(limits.qps[0],Math.min(limits.qps[1],next)));
  }
  find("pin").onclick=()=>{pins.push(get());showPins();render()};
  find("less").onclick=()=>stepQps(-1);
  find("more").onclick=()=>stepQps(1);
  find("reset").onclick=()=>setAll(initial);
  find("chips").onclick=e=>{if(e.target.dataset.qps)preset(+e.target.dataset.qps)};
  find("comparison").onclick=e=>{
    const btn=e.target.closest("[data-choose]");
    if(!btn||btn.disabled)return;
    find("edition").value=editions[+btn.dataset.choose];render();find("edition").focus();
  };
  find("saved").onclick=e=>{
    const btn=e.target.closest("button");
    if(!btn)return;
    if(btn.hasAttribute("data-use")){setAll(pins[+btn.dataset.use]);find("qps").focus()}
    if(btn.hasAttribute("data-drop")){pins.splice(+btn.dataset.drop,1);showPins();render()}
  };
  for(const k of keys)find(k).oninput=render;
  if (targets.length===2) {
    pins=targets.map(qps=>({...initial,qps}));
    showPins();
  }
  setAll({...initial,qps:targets[0]||initial.qps});
  impact(find,p,history);
  return {setAll};
}

function impact(find,p,history){
  const price=find("price"), unit=p.qps_pack_price;
  let rows=[], page=0;
  const size=8;
  const chips=[unit,Math.round(unit*1.2),Math.round(unit*.8)].filter(n=>checkRange("price",n));
  find("prices").innerHTML=chips.map(n=>`<button data-price="${n}">${cash(n)}</button>`).join("");
  function draw(){
    find("download").disabled=true;
    const v=price.valueAsNumber;
    const table=find("history");
    table.replaceChildren();
    for(const b of find("prices").children)b.setAttribute("aria-pressed",Number(b.dataset.price)===v);
    const message=find("counts");
    if(!checkRange("price",v)){message.textContent="请输入 1 到 10,000,000 之间的整数。";return}
    if(!history){message.textContent="历史记录暂不可用，请检查访问权限或重新打开。";return}
    let data;
    try{data=history.rows.map(row=>reprice(row,v))}
    catch{message.textContent="无法核对历史记录，请重新读取。";return}
    const changed=data.filter(row=>row.change!==0);
    message.textContent=`${data.length} 笔核验中，${changed.length} 笔需复核`+(history.skipped?`，另有 ${history.skipped} 笔依据不足未纳入`:"");
    rows=find("only").checked?changed:data;
    if(!rows.length){
      table.textContent=data.length?"没有金额变化的记录。":"暂无历史核验。在问答页完成一次扩容报价后，再打开沙盘。";
      return;
    }
    find("download").disabled=false;
    const pages=Math.ceil(rows.length/size);
    table.innerHTML=`<div class="q-hr q-labels"><span>记录</span><span>扩容包</span><span>原包价</span><span>原年费</span><span>拟定年费</span><span>年费差额</span><span>处理建议</span></div>`+
      rows.slice(page*size,(page+1)*size).map(row=>`<div class="q-hr">
        <button class="q-link" data-record="${Number(row.id)}" aria-expanded="false">核验 #${esc(row.id)}</button><span>${row.packs} 包</span>
        <span data-caption="原包价">${cash(row.unit_price)}</span><span data-caption="原年费">${cash(row.annual_extra_cny)}</span>
        <span data-caption="拟定年费">${cash(row.revised)}</span><strong data-caption="年费差额">${delta(row.change)}</strong>
        <span class="${row.change?"q-flag":""}">${row.change?"需复核":"无变化"}</span></div>`).join("")+
      (pages>1?`<div class="q-pages"><button data-shift="-1" ${page===0?"disabled":""}>上一页</button>${page+1} / ${pages}<button data-shift="1" ${page===pages-1?"disabled":""}>下一页</button></div>`:"");
  }
  function refresh(){page=0;draw()}
  find("prices").onclick=e=>{if(e.target.dataset.price){price.value=e.target.dataset.price;refresh()}};
  find("history").onclick=e=>{
    const btn=e.target;
    if(btn.dataset.shift){page+=+btn.dataset.shift;draw();return}
    if(!btn.dataset.record)return;
    const r=rows.find(item=>item.id===Number(btn.dataset.record));
    const current=btn.parentNode.querySelector(".q-explain");
    btn.setAttribute("aria-expanded",String(!current));
    if(current){current.remove();return}
    const detail=document.createElement("div");
    detail.className="q-explain";
    detail.textContent=`${r.created_at}　原年费 ${r.packs} × ${cash(r.unit_price)} = ${cash(r.annual_extra_cny)}。按拟定价 ${r.packs} × ${cash(price.valueAsNumber)} = ${cash(r.revised)}。按原报价包数计算，差额 ${delta(r.change)}。`;
    btn.parentNode.append(detail);
  };
  find("undo").onclick=()=>{price.value=unit;refresh()};
  find("only").onchange=refresh;
  price.oninput=refresh;
  find("download").onclick=()=>{
    const text=["记录,扩容包,原包价,拟定包价,原年费,拟定年费,年费差额,建议",
      ...rows.map(r=>[Number(r.id),r.packs,r.unit_price,price.valueAsNumber,r.annual_extra_cny,r.revised,r.change,r.change?"需复核":"无变化"].join(","))].join("\r\n");
    const a=document.createElement("a");
    a.href=URL.createObjectURL(new Blob(["\uFEFF"+text],{type:"text/csv;charset=utf-8"}));
    a.download=`扩容调价明细-${price.valueAsNumber}.csv`;
    a.click();setTimeout(()=>URL.revokeObjectURL(a.href),2000);
  };
  refresh();
}
