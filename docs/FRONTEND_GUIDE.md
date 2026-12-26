# CiteFlow v3.0 前端控制台与二次开发手册

CiteFlow Web 控制台采用**零构建、零外部 CDN、原生 ES Modules** 架构：FastAPI 在 `/assets` 直接托管静态文件，无需 Node.js、npm 或打包器即可修改与调试。

---

## 一、目录结构与模块职责

```text
citeflow/web/
├─ index.html           # 语义化壳层 + 6 视图骨架 + JWT/Diff 原生 <dialog>
├─ styles.css           # oklch 设计令牌、组件样式、SSE 阶段条、版本 Diff 与多档响应断点
├─ quotes.css           # 报价沙盘与调价复核专用样式（复用主站令牌，支持离线独立携带）
└─ js/
   ├─ state.js          # 共享状态单例、XSS 转义 esc()、cleanDisp() 与状态徽标助手
   ├─ api.js            # sessionStorage Bearer JWT 注入、apiFetch() 与 POST SSE 流消费器（含断流检测）
   ├─ worksheet.js      # 视图 1 核算收据、参数追问表单与回答摘要折叠
   ├─ workbench.js      # 视图 1：实时 SSE 五阶段进度条、四段耗时条、CLARIFY 交互与引用复核台
   ├─ quote_math.js     # 视图 2 纯算式引擎（与 Python 计价工具通过 check_quote_math.py 全组合对账）
   ├─ quotes.js         # 视图 2：报价沙盘、SVG 阶梯计费图、三版本比价、历史调价复核与 CSV 导出
   ├─ docs_view.js      # 视图 3：文档 CRUD、上传/粘贴入库、版本历史与条款 Diff 弹窗
   ├─ policies_view.js  # 视图 5：声明式规则包清单、缺参演练与 DriftRadar invariants.v1 热导入
   ├─ eval_view.js      # 视图 4 & 6：HITL 复核队列、YAML 导出、双数据集战报（防竞态乱序）与 ContextMRI 导出
   └─ app.js            # 启动引导、顶栏遥测（含缓存命中计数）、JWT 弹窗与 6 视图路由
```

> **Windows 静态资源 MIME 保护**：[server.py](../citeflow/server.py) 显式注册了 `mimetypes.add_type("application/javascript", ".js")` 与 `text/css`，防止某些 Windows 注册表把 `.js` 错发为 `text/plain` 导致原生 ESM 拒载。

---

## 二、视觉系统与体验红线

- **色板（`oklch` 单色单义）**：
  - `--paper` / `--surface`：温和浅灰纸底与纯白面板，长文核验不刺眼；
  - `--teal`：主操作、高亮选中与版本号；
  - `--jade`：核验通过（`PASS`）、目标单元格、Diff 新增行；
  - `--amber`：待人工复核（`needs_review`）、缺参追问（`CLARIFY`）、盲区拒答；
  - `--red`：冲突拦截（`BLOCK`）、错引单元格、Diff 删除行与受影响规则告警。
- **排印与布局规范**：
  - 数值、得分、耗时、ID 统一加 `.num`（`font-variant-numeric: tabular-nums`），避免列对齐抖动；
  - 按钮全局 `white-space: nowrap` 且禁用 `transition: all`，仅对背景/边框/文字色做 140ms 过渡；
  - 界面文案统一用 `/` 或空格分隔，不使用间隔点（`U+00B7`）；
  - 宽表容器使用 `.no-scrollbar` 隐藏滚动条同时保留滚轮与触控横向滚动，390px 移动端视口保证 `0px` 横向溢出。

---

## 三、核心前后端数据协议

### 1. SSE 实时五阶段进度条（`workbench.js`）

`streamQuerySSE()` 使用 `fetch().body.getReader()` 按双换行拆帧消费 `POST /api/query/stream`，将后端步骤事件映射到顶部 5 个阶段节点：

| 进度条节点 | 监听的后端 `step.type` | 状态样式 |
| --- | --- | --- |
| `1. 安全校验` | `guardrail_pass`, `guardrail_block` | `done` / `blocked` |
| `2. 多跳检索精排` | `query_rewrite`, `retrieval` | `running` / `done` |
| `3. 证据隔离` | `evidence_security`, `pii_redaction` | `done` |
| `4. 规则与生成` | `tool_call`, `abstain` | `done` / `blocked` |
| `5. 单元格审计` | `claim_audit`, `version_conflict_block` | `done` / `blocked` |

收到 `event: result` 后，自动渲染 `stage_timings_ms` 四段耗时条（召回 / 精排 / 生成 / 审计 / 总计）并展开逐事实清单。

### 2. 引用复核台 `cell_trace` 坐标协议

后端审计引擎在每条命中表格的 `claim` 上附带 `cell_trace` 对象，前端据此 1:1 还原原表网格并高亮坐标：

```json
{
  "doc_name": "06-云枢部署规格与硬件报价表.pdf",
  "headers": ["版本", "年度软件费", "一次性实施交付费"],
  "rows": [
    ["标准版", "48,000 元/年", "12,000 元/次"],
    ["企业专享版", "120,000 元/年", "30,000 元/次"]
  ],
  "row_indices": [0, 1],
  "target_row": 1,
  "target_col": 1,
  "target_row_label": "企业专享版",
  "target_col_label": "年度软件费",
  "target_cell": "120,000 元/年",
  "actual_row": 1,
  "actual_col": 1,
  "actual_cell": "120,000 元/年"
}
```
- `(ct.row_indices?.[rIdx] ?? rIdx) === target_row && cIdx === target_col` → 绿色权威高亮（`.cell-target`），长表截断后仍按原始行坐标对齐
- `(ct.row_indices?.[rIdx] ?? rIdx) === actual_row && cIdx === actual_col` 且与目标不一致 → 红色错引冲突高亮（`.cell-conflict`）
- 复核台底部直接向 `POST /api/reviews` 提交 `approved / corrected / rejected / needs_policy_update`，无需跳转页面。

### 3. 文档版本 Diff 弹窗（`docs_view.js`）

- 点击文档行 `版本对比` → 调用 `GET /api/documents/{doc_id}/versions` 填充基线/目标版本下拉框 → 自动调用 `GET /api/documents/{doc_id}/diff`。
- 若 `impacted_rules` 非空，顶部弹出受影响声明式规则告警横幅，提示运营人员核查是否需要同步更新规则包或 `DriftRadar` 不变量。
- 若 `numeric_changes` 非空，单独摘要所有旧值 → 新值的数值变动。

---

## 四、二次开发指南

### 新增一个功能视图
1. 在 [index.html](../citeflow/web/index.html) 的 `.nav-tabs` 中新增 `<button class="tab-btn" data-view="my_tab">新视图</button>`，并在 `<main>` 内添加对应 `<section class="view" id="view-my_tab">`。
2. 在 `citeflow/web/js/` 下新建 `my_tab.js`，按需引入 `apiFetch`（自动携带零信任 Bearer JWT）与 `esc`（所有动态文本必须经 `esc()` 转义防 XSS）。
3. 在 [app.js](../citeflow/web/js/app.js) 的 `initRouter()` 中注册切换加载钩子，并调用 `initMyTab()`。
4. 刷新浏览器即可生效（零构建编译）。如需打包发布，确认 `pyproject.toml` 中的 `package-data` 已覆盖 `web/*.html`、`web/*.css`、`web/js/*.js`。
