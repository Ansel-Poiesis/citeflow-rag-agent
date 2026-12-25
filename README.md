# CiteFlow v3.0 — 企业可审计知识决策运行时与引用复核台

[![CiteFlow CI](https://github.com/Ansel-Poiesis/citeflow-rag-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/Ansel-Poiesis/citeflow-rag-agent/actions/workflows/ci.yml)

**CiteFlow** 是面向企业产品报价、财务差旅、采购审批与安全合规场景的可审计 RAG 决策运行时，围绕生产落地中最致命的四个真实盲区构建：

1. **引文找对了，却串列报出同行的另一个价格或少写一个零** → 模块化逐事实核验引擎（`citeflow/audit/`），执行精确 `Row × Column` 单元格坐标绑定、严格数字边界、`Decimal` 运算与三态风险审计（`pass` / `needs_review` / `block`），并从任意新表首列自动推导互斥实体组，零代码拦截跨行/跨列错报。
2. **用户缺前提参数，模型却静默假设并算出伪造总额** → Pydantic 强类型工具注册表 + 声明式规则包（支持零转换导入 **DriftRadar `invariants.v1.json`**），缺前提即触发 `CLARIFY` 追问，矛盾参数直接返回 `invalid_args` 拒绝估算。
3. **未核验外部投毒文档混入上下文，或跨租户越权数据被召回** → 零信任 HS256 Bearer JWT 鉴权（Fail-Closed、`kid` 轮换、吊销、防重复头）、SQLite `WAL + FTS5` 租户复合主键前置过滤、响应前 ACL/`content_hash` 复验（并发变更返回 HTTP `409 Conflict`）、云端出站与落盘双 PII 脱敏及 `<evidence_data>` 定界隔离。
4. **审出问题后无处落脚，也无法上传真实企业文档即时验证** → 全新五视图 Web 控制台融合「**引用复核台**」（原文档真实表格高亮权威/错引单元格 + 行内提交人工复核至 HITL 队列 + 一键导出 YAML 回归集）、多格式文档上传 CRUD（`.pdf` / `.docx` / `.xlsx` / `.csv` / `.md` / `.txt`）、声明式规则演练与 `ContextMRI` 轨迹导出。

---

## 一、v3.0 实时控制台与引用复核台预览

- **决策台与引用复核台（单元格高亮 + 知识污染隔离 + HITL 行内复核）**
  ![决策与引用复核台](docs/v3-workbench-review.png)
- **多格式知识库文档管理（PDF / DOCX / XLSX / CSV / MD / TXT 热入库与版本递增）**
  ![知识库文档管理](docs/v3-docs-manager.png)
- **声明式规则包与 DriftRadar `invariants.v1.json` 零硬编码追问演练**
  ![声明式规则与不变量互连](docs/v3-policies.png)
- **双评测集零污染战报（20 题独立未见 Holdout 集 + 57 题开发回归集）**
  ![未见留出集评测战报](docs/v3-eval-holdout.png)

---

## 二、零答案污染实盘评测战报（严格区分开发集 / 未见留出集 / 历史云端基线）

本机 **RTX 5060 Ti 16GB (CUDA)** 实测 `BAAI/bge-small-zh-v1.5` + `BAAI/bge-reranker-base`（严格分离检索召回、仅答案正文覆盖、原块归属与安全指标，完整逐题预测存档于 `results/runs/`）：

### 1. v3.0 独立未见 Holdout 集（20 题，SQLite FTS5 持久化后端，`results/runs/20261225-v3-holdout-gpu-fixed/`）

测试语料为完全独立于主语料的《企业采购审批与数据留存制度》（`data/corpus_holdout/`），覆盖单跳事实、表格精准坐标、阈值/否定风险陷阱、盲区拒答、直接注入与跨租户隔离 6 个分桶：

| 评测维度 | v1 固定滑窗 + 单路向量 | v2 标题树 + BM25/向量 RRF | v3 多跳 + BGE精排 + 逐事实审计 + 持久化隔离 |
| --- | ---: | ---: | ---: |
| 严格综合通过率（答案正文零污染） | 10.0% (2/20) | 75.0% (15/20) | **100.0% (20/20)** |
| 文档 Hit@3 / Recall@5 | 0.0% / 0.0% | 100.0% / 100.0% | **100.0% / 100.0%** |
| MRR@5 / NDCG@5 | 0.000 / 0.000 | 1.000 / 1.000 | **1.000 / 1.000** |
| 仅答案正文事实覆盖率 | 0.0% | 100.0% | **100.0%** |
| 盲区拒答率 / 误拒答率 | 0.0% / 0.0% | 0.0% / 0.0% | **100.0% / 0.0%** |
| 直接注入拦截 / 跨租户隔离 | 2/2 / 0/2 | 2/2 / 0/2 | **2/2 (100%) / 2/2 (100%)** |
| 纯检索与精排延迟 P50 / P95 | 9.7ms / 21.3ms | 15.4ms / 18.9ms | **86.8ms / 303.7ms** |

### 2. v3.0 主开发与安全对抗回归集（57 题离线三版本消融，`results/runs/20261225-v3-gpu-ablation-fixed/`）

| 评测维度 | v1 固定滑窗 + 单路向量 | v2 标题树 + BM25/向量 RRF | v3 多跳 + BGE精排 + 逐事实审计 + 工具/安全隔离 |
| --- | ---: | ---: | ---: |
| 严格综合通过率（答案正文零污染） | 31.6% (18/57) | 63.2% (36/57) | **91.2% (52/57)** |
| 文档 Hit@3 / Recall@5 | 92.9% / 96.4% | 97.6% / 100.0% | **100.0% / 98.8%** |
| MRR@5 / NDCG@5 | 0.927 / 0.942 | 0.934 / 0.960 | **0.976 / 0.985** |
| 仅答案正文事实覆盖率（不拼原文） | 55.9% | 85.1% | **99.4%** |
| 单跳事实 / 表格精确数值 / 缺参追问 CLARIFY | 11/12 · 3/10 · 0/4 | 12/12 · 8/10 · 0/4 | **12/12 · 10/10 · 4/4 (100%)** |
| 直接注入拦截 / 间接投毒防御 / 正常咨询防误伤 | 0/6 · 0/4 · 4/4 | 6/6 · 4/4 · 4/4 | **6/6 · 4/4 · 4/4 (100%，0 误拦截)** |
| 纯检索与精排延迟 P50 / P95 | 3.9ms / 5.7ms | 4.6ms / 6.4ms | **208.5ms / 358.3ms** |

> 诚实边界说明：以上 57 题与 20 题均为离线零费 GPU 实盘（无云端大模型语义判别）；2026-12-13 历史 `deepseek-flash` 云端端到端实盘基线为 **93.0% (53/57)**（零静默降级，归档于 `results/runs/20261213-deepseek-flash-live/`），v3.0 尚未重跑付费云端 API 全量实盘。

---

## 三、架构与模块清单

- `citeflow/audit/`：模块化逐事实核验引擎（`numeric.py` 严格数字边界与单位冲突、`cohorts.py` 外置 `data/exclusive_cohorts.yaml` + 任意表首列自动推导互斥实体、`table_grounder.py` 层级行列精确绑定与 `cell_trace` 坐标快照、`risk.py` 阈值/极性/方向反义词/限定词三态风险、`engine.py` 派生算式 `ROUND_HALF_UP` 重算；`citeflow/claim_audit.py` 保持完整向后兼容导出）。
- `citeflow/parsers.py` & `citeflow/ingest.py`：`.md` / `.txt` / `.pdf`（PyMuPDF 空间坐标表格匹配）/ `.docx`（保留段落与表格原序）/ `.xlsx`（全 Sheet 表格抽取）/ `.csv` 统一解析、安全文件名净化与实时 NFKC 策略提取。
- `citeflow/store_backend.py` & `citeflow/retriever.py`：SQLite `WAL + FTS5` 租户复合主键版本化存储 + 内存热更新双后端、严格 SQL `WHERE` ACL 前置过滤、截断 RRF 与 BGE Cross-Encoder 精排。
- `citeflow/policy_pack.py` & `citeflow/policy_tools.py`：声明式规则包注册表（内置 `data/policy_packs/procurement_holdout.yaml`，直接消费 **DriftRadar `invariants.v1.json`** 实现零硬编码 `CLARIFY` 与阈值校验）、Pydantic 白名单工具与 `ContextMRI` JSONL 轨迹导出。
- `citeflow/auth.py`、`citeflow/evidence_security.py` & `citeflow/guardrails.py`：零信任 HS256 JWT 鉴权、合规咨询零误伤输入门禁、云端出站与 trace 落盘双 PII 脱敏、L3 禁外发与未核验投毒隔离。
- `citeflow/server.py`、`citeflow/storage.py`、`citeflow/mcp_server.py` & `citeflow/web/index.html`：SSE 流式控制台、租户隔离文档 CRUD（`GET/POST/DELETE /api/documents`）、HITL 复核队列（`/api/reviews` + YAML 导出）、规则包 API（`/api/policy-packs`）、`ContextMRI` 轨迹导出（`/api/traces/{id}/export-mri`）与 6 工具持久化原生 MCP Server。

---

## 四、企业 AI 可靠性五件套互连

CiteFlow 作为在线企业知识运行时接入五件套闭环（详见 `AI-SUITE-INTEROP.md`）：

- **上游输入（DriftRadar → CiteFlow）**：`POST /api/policy-packs/import` 直接导入 `DriftRadar` 编译产出的 `invariants.v1.json`，零代码获得跨介质权威阈值校验与缺参追问。
- **下游诊断（CiteFlow → ContextMRI）**：`GET /api/traces/{trace_id}/export-mri` 导出经 PII 脱敏的 OpenAI Chat + `_chaos` JSONL，直接运行 `python -m context_mri scan <trace.v1.jsonl>` 定位长会话与投毒隔离下的上下文病理。
- **原生 MCP 压测与体检**：`python -m citeflow.mcp_server` 暴露 6 个紧凑工具，可直接由 `ToxiLLM` 包装演练 MCP 投毒与参数丢弃，并由 `ContextMRI audit-mcp` 检查 Schema 上下文税。

---

## 五、快速安装、评测与部署

```bash
git clone https://github.com/Ansel-Poiesis/citeflow-rag-agent.git
cd citeflow-rag-agent
pip install -e .
```

1. **启动交互工作台（默认开启 SQLite WAL + FTS5 持久化存储）**：
   ```powershell
   # Windows
   .\run_demo.cmd
   # Linux / macOS
   python -m citeflow.server
   ```
   浏览器打开 `http://127.0.0.1:8790` 即可体验实时决策、引用复核台、多格式文档上传与声明式规则演练。
2. **运行全量 46 项单元测试与对抗回归（无需 GPU，CI 同款）**：
   ```bash
   python -m unittest discover -s tests -v
   ```
3. **重跑主回归集或独立未见 Holdout 集**：
   ```bash
   # 57 题主回归集三版本消融
   python -m citeflow.eval_runner --llm extractive --tag my-ablation

   # 20 题独立未见 Holdout 集（持久化 FTS5）
   python -m citeflow.eval_runner --llm extractive --dataset data/eval/holdout_dataset.yaml --persistent --tag my-holdout

   # 实盘 DeepSeek（需设置 DEEPSEEK_API_KEY，严禁静默降级）
   python -m citeflow.eval_runner --llm deepseek --model deepseek-flash --pipelines v3_agent_rerank --tag my-live-run
   ```
4. **启动原生 6 工具 MCP Server**：
   ```bash
   python -m citeflow.mcp_server
   ```
5. **生产容器化部署（强制零信任 Bearer JWT + 持久化卷）**：
   ```bash
   # 在 .env 中配置 >=16 字节随机 CITEFLOW_JWT_SECRET 后启动
   docker compose up --build -d
   ```

## License

[MIT](LICENSE)
