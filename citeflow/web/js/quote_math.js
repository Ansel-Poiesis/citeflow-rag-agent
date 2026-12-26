/** Scenario math mirrors the two quote tools. The only simulated policy change is the pack price. */
export const editions = ["标准 SaaS 版", "企业专享版", "私有化旗舰版"];
export const limits = { qps: [1, 2000], years: [1, 10], count: [0, 50], price: [1, 10000000] };
const isInt = n => Number.isSafeInteger(n) && n >= 0;
export function validPolicy(p) {
  return Boolean(p && [p.qps_pack_unit, p.qps_pack_price, p.mcp_connector_price].every(n => isInt(n) && n > 0)
    && isInt(p.free_mcp_on_3y)
    && [p.discount_2y,p.discount_3y].every(n => Number.isFinite(n) && n > 0 && n <= 1)
    && editions.every(k => p[k] && isInt(p[k].impl) && isInt(p[k].annual) && p[k].annual > 0 &&
      isInt(p[k].qps) && p[k].qps > 0 && typeof p[k].supports_qps_pack === "boolean"));
}
export function checkRange(key,n) {
  return isInt(n) && n >= limits[key][0] && n <= limits[key][1];
}
export function project(p, request) {
  const {edition,qps,years,count,install,listed} = request;
  if (!editions.includes(edition) || !checkRange("qps",qps) || !checkRange("years",years) ||
    !checkRange("count",count) || typeof install !== "boolean" || typeof listed !== "boolean") {
    throw new RangeError("请检查试算条件");
  }
  const e = p[edition];
  if (count && edition === editions[0]) return {reason:"标准版不支持挂载 MCP"};
  if (count && !listed && edition === editions[1]) return {reason:"企业版只能挂载白名单 MCP"};
  if (qps > e.qps && !e.supports_qps_pack) return {reason:`上限 ${e.qps} QPS，不能加购`};
  const rate = years >= 3 ? p.discount_3y : years === 2 ? p.discount_2y : 1;
  // Only annual software fees are discounted. Round to whole yuan before multiplying by term.
  const annual = Math.round(e.annual * rate);
  const software = annual * years;
  const packs = Math.max(0, Math.ceil((qps-e.qps)/p.qps_pack_unit));
  const added = packs * p.qps_pack_price;
  const capacity = e.qps + packs*p.qps_pack_unit;
  const free = years >= 3 ? Math.min(count, p.free_mcp_on_3y) : 0;
  const connectors = (count-free)*p.mcp_connector_price;
  const implementation = install ? e.impl : 0;
  const total = software + implementation + connectors + added*years;
  if (!isInt(total)) throw new RangeError("金额超出可安全计算的范围");
  return {annual,rate,software,packs,added,capacity,free,connectors,implementation,total};
}
export function reprice(row,price) {
  if (!checkRange("price",price) || !isInt(row.packs) || !isInt(row.unit_price) || row.unit_price===0 ||
    row.packs*row.unit_price !== row.annual_extra_cny || !isInt(row.annual_extra_cny) || !isInt(row.packs*price)) {
    throw new RangeError("无法核对单价与历史金额");
  }
  const revised = row.packs*price;
  return {...row,revised,change:revised-row.annual_extra_cny};
}
