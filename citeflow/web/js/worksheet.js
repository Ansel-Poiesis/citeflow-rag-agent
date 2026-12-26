/** Money and directions come from tool outputs. Changing a quantity always sends a new question. */
import { esc, cleanDisp } from "./state.js";

const fmt = new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 2 });
const amount = n => "¥" + fmt.format(n);
const editions = ["标准 SaaS 版", "企业专享版", "私有化旗舰版"];
const limits = {
  target_qps: [1, 2000], nights: [0, 60], travel_days: [1, 60],
  covered_meal_days: [0, 60], contract_years: [1, 10], custom_mcp_connectors: [0, 50],
};

function field(f) {
  const key = esc(f.name);
  const id = "param-" + key;
  const attrs = `id="${id}" required data-fname="${key}"`;
  let control;
  if (f.name === "special_client_accompanied") {
    control = `<select ${attrs}><option value="">请选择</option><option value="false">没有特殊客户陪同</option><option value="true">有特殊客户陪同</option></select>`;
  } else if (f.name === "taxi_paid_cny") {
    control = `<input ${attrs} type="number" min="0" step="0.01" placeholder="当天实际垫付金额">`;
  } else if (f.name === "destination") {
    control = `<input ${attrs} type="text" list="${id}-tiers" maxlength="120" pattern=".*\\S.*"
      autocomplete="off" placeholder="填写城市或按制度选择等级">
      <datalist id="${id}-tiers">${["一类城市", "二类城市", "三类城市"].map(tier =>
        `<option value="${tier}" label="按制度确认${tier}"></option>`).join("")}</datalist>`;
  } else if (f.name === "edition") {
    control = `<select ${attrs}><option value="">选择版本</option>${editions.map(name =>
      `<option>${name}</option>`).join("")}</select>`;
  } else if (Object.hasOwn(limits, f.name)) {
    const [min, max] = limits[f.name];
    control = `<input ${attrs} type="number" min="${min}" max="${max}" step="1" placeholder="${min} 至 ${max}">`;
  } else {
    control = `<input ${attrs} type="text" maxlength="120" pattern=".*\\S.*" placeholder="${esc(f.suggested || "请填写")}">`;
  }
  const label = f.name === "covered_meal_days" ? "统一安排全天用餐的天数" : f.label;
  return `<div class="field"><label for="${id}">${esc(label || f.name)}</label>${control}</div>`;
}

export function askForInputs(res, onContinue) {
  const box = document.getElementById("clarifyContainer");
  box.replaceChildren();
  if (res.decision !== "clarify") return;
  const fields = Array.from(new Map((res.clarify_fields || []).map(f => [f.name, f])).values());
  if (!fields.length) return;
  box.innerHTML = `<form class="clarify-box">
    <h3>${fields.some(f => f.constraint) ? "核对有冲突的条件" : "补全条件后再计算"}</h3>
    <div class="form-row">${fields.map(field).join("")}</div>
    <button class="btn-primary" id="btnContinueClarify" type="submit">继续核算</button>
  </form>`;
  box.querySelector("form").onsubmit = e => {
    e.preventDefault();
    const entries = Array.from(box.querySelectorAll("[data-fname]"), el =>
      [el.dataset.fname, el.dataset.fname === "special_client_accompanied" ? el.value === "true" :
        el.type === "number" ? el.valueAsNumber : el.value.trim()]);
    onContinue(Object.fromEntries(entries));
  };
  if (fields.length === 1 && fields[0].name === "target_qps" && /企业(?:专享)?版/.test(res.query)) {
    const pair = res.query.match(/(?:扩容?|提升)[到至]\s*(\d{1,4})\s*(?:QPS)?\s*(?:和|与|、|或(?:者)?)\s*(?:扩容?[到至])?\s*(\d{1,4})\s*QPS/i);
    if (pair) {
      const targets = pair.slice(1).map(Number);
      if (targets.every(n => n >= 1 && n <= 2000) && targets[0] !== targets[1]) {
        box.querySelector("form").append(compareButton(targets));
      }
    }
  }
}

function compareButton(targets) {
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "btn-secondary";
  btn.textContent = targets.length === 2 ? `对比 ${targets.join(" 和 ")} QPS 的扩容年费` : "带入报价沙盘";
  btn.onclick = () => document.dispatchEvent(new CustomEvent("citeflow:compare", {detail:targets}));
  return btn;
}

function costRows(tool) {
  const r = tool.result;
  if (tool.tool === "calc_qps_expansion") {
    return ["每年新增费用", r.annual_extra_cny, [
      ["并发上限", `${r.base_qps} → ${r.target_qps} QPS`],
      ["按整包购买", `${r.delta_qps} QPS ÷ ${r.pack_unit_qps}，向上取整为 ${r.packs_needed} 份`],
      ["扩容年费", `${r.packs_needed} × ${amount(r.pack_unit_price)}`],
    ]];
  }
  if (tool.tool === "calc_travel_reimbursement" && Number.isFinite(r.taxi_reimbursable_cap)) {
    return ["当日打车可报上限", r.taxi_reimbursable_cap, [
      ["实际垫付", amount(r.taxi_paid_cny)], ["无特殊客户陪同", "每日上限 " + amount(r.taxi_daily_cap)],
      ["所需单据", "电子发票和完整行程单"],
    ]];
  }
  if (tool.tool === "calc_travel_reimbursement" && Number.isFinite(r.grand_total)) {
    return ["差旅报销上限", r.grand_total, [
      ...(Number.isFinite(r.nightly_hotel_cap_unrounded) ? [
        ["旺季单晚上限未取整", amount(r.nightly_hotel_cap_unrounded)],
        ["当前按元四舍五入", amount(r.nightly_hotel_cap)],
        ["取整方式", "制度未明确，需复核"],
      ] : []),
      [`住宿 ${r.nights} 晚`, amount(r.hotel_total)],
      [`伙食 ${r.travel_days} 天，含 ${r.covered_meal_days} 天统一供餐`, amount(r.meal_total)],
    ]];
  }
  if (tool.tool === "calc_multiyear_mcp_quote") {
    return ["合同期合计", r.grand_total_cny, [
      [`${r.contract_years} 年软件费`, amount(r.software_total_cny)],
      ["实施交付", amount(r.implementation_cny)],
      [`付费连接器 ${r.billable_mcp} 个`, amount(r.mcp_total_cny)],
    ]];
  }
  return null;
}

export function showWorksheet(res, previous, rerun) {
  const box = document.getElementById("worksheet");
  box.replaceChildren();
  const tools = res.tool_outputs || [];
  if (tools.length !== 1 || tools[0].status !== "ok" || !tools[0].result ||
      res.decision !== "answer" || res.claim_audit?.verdict !== "pass" ||
      !res.claim_audit?.total_count || res.claim_audit?.all_passed !== true) return false;
  const tool = tools[0], r = tool.result;
  const receipt = costRows(tool);
  if (!receipt || !Number.isFinite(receipt[1])) return false;
  const [title, total, rows] = receipt;
  box.innerHTML = `<div class="receipt num">
    <div class="receipt-top"><div>${title}<strong>${amount(total)}</strong></div>
      <span>${esc(r.edition || r.destination || (r.is_same_city ? "同城出差" : ""))}</span></div>
    <dl>${rows.map(([label, value]) => `<div><dt>${esc(label)}</dt><dd>${esc(value)}</dd></div>`).join("")}</dl>
  </div>`;
  if (tool.tool === "calc_qps_expansion") {
    const sameTerms = previous && ["edition","base_qps","pack_unit_qps","pack_unit_price"].every(k => r[k] === previous[k]);
    if (sameTerms) {
      const delta = total - previous.annual_extra_cny;
      const comparison = delta ? `${delta > 0 ? "多" : "少"}付 ${amount(Math.abs(delta))} / 年` : "年费不变";
      box.querySelector(".receipt").insertAdjacentHTML("beforeend",
        `<p class="compared">与上次 ${esc(previous.target_qps)} QPS 相比，${comparison}</p>`);
    }
    // A comparison uses a new, explicit question, never an inferred change to the original request.
    if (editions.includes(r.edition) && res.pipeline_mode === "v3_agent_rerank" && res.requested_provider === "extractive") {
      const targets = new Set([r.base_qps + r.packs_needed * r.pack_unit_qps, r.base_qps + r.packs_needed * r.pack_unit_qps + 1]);
      if (sameTerms) targets.add(previous.target_qps);
      const options = Array.from(targets).filter(n => n !== r.target_qps && n >= 1 && n <= 2000);
      if (options.length) {
        const strip = document.createElement("div");
        strip.className = "bar-group compare-target";
        strip.innerHTML = "<span>对比其他目标</span>";
        for (const n of options) {
          const button = document.createElement("button");
          button.type = "button";
          button.textContent = `${n} QPS`;
          button.onclick = () => rerun(`${r.edition}从默认 ${r.base_qps} QPS 扩容到 ${n} QPS，要买几份扩容包，每年多付多少钱？`, r);
          strip.append(button);
        }
        strip.append(compareButton([r.target_qps]));
        box.append(strip);
      }
    }
  }
  return true;
}

export function renderAnswer(res, hasWorksheet) {
  const box = document.getElementById("answerBox");
  box.className = "answer-box" + (res.decision === "block" ? " blocked" : (res.decision === "clarify" ? " clarify" : (res.abstained ? " abstained" : "")));
  const parts = res.answer.split("**知识库核验依据**：");
  const text = (parts.length === 2 && parts[0].trim() ? parts[0] : res.answer)
    .replace(/^\*\*受控业务规则工具核算\*\*：\s*-\s*/, "").trim();
  const display = cleanDisp(text).replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>");
  box.innerHTML = hasWorksheet ? `<details><summary>查看核算说明</summary>${display}</details>` : display;
  const full = document.getElementById("rawAnswer");
  full.hidden = text === res.answer;
  full.open = false;
  full.querySelector("pre").innerHTML = cleanDisp(res.answer);
}
