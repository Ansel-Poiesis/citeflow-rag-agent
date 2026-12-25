# CiteFlow v3.0 — 企业可审计知识决策运行时与引用复核台

[![CiteFlow CI](https://github.com/Ansel-Poiesis/citeflow-rag-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/Ansel-Poiesis/citeflow-rag-agent/actions/workflows/ci.yml)

**CiteFlow** 是面向企业产品报价、财务差旅、采购审批与安全合规场景的可审计 RAG 决策运行时，围绕生产落地中最致命的四个真实盲区构建：

1. **引文找对了，却串列报出同行的另一个价格或少写一个零** → 模块化逐事实核验引擎（`citeflow/audit/`），执行精确 `Row × Column` 单元格坐标绑定、严格数字边界、`Decimal` 运算与三态风险审计（`pass` / `needs_review` / `block`），并从任意新表首列自动推导互斥实体组，零代码拦截跨行/跨列错报。
2. **用户缺前提参数，模型却静默假设并算出伪造总额** → Pydantic 强类型工具注册表 + 声明式规则包（支持零转换导入 **DriftRadar `invariants.v1.json`**），缺前提即触发 `CLARIFY` 追问，矛盾参数直接返回 `invalid_args` 拒绝估算。
3. **未核验外部投毒文档混入上下文，或跨租户越权数据被召回** → 零信任 HS256 Bearer JWT 鉴权（Fail-Closed、`kid` 轮换、吊销、防重复头）、SQLite `WAL + FTS5` 租户复合主键前置过滤 + 内存向量快照缓存、响应前 ACL/`content_hash` 复验（并发变更返回 HTTP `409 Conflict`）、云端出站与落盘双 PII 脱敏及 `<evidence_data>` 定界隔离。
4. **审出问题后无处落脚，文档改版也看不出影响了哪条制度** → 零构建原生 ES Modules 五视图控制台（`citeflow/web/`），集成了**实时 SSE 五阶段进度条与四段耗时画像**、**引用复核台**（原表单元格高亮 + 行内提交 HITL 回归队列）、**多格式文档 CRUD + 跨版本条款 Diff 与受影响规则告警**、**声明式规则演练**及 `ContextMRI` 轨迹导出。

---

## 工程手册索引

- [系统架构与数据流手册（ARCHITECTURE.md）](docs/ARCHITECTURE.md)：8.5 阶段流水线、双 SQLite Schema v2、内存向量快照缓存与零信任安全模型
- [后端 API、SSE 与 MCP 接入手册（BACKEND_API.md）](docs/BACKEND_API.md)：20+ REST/SSE 接口协议、错误码字典、6 工具 MCP 契约与 `CITEFLOW_*` 环境变量全表
- [前端控制台与二次开发手册（FRONTEND_GUIDE.md）](docs/FRONTEND_GUIDE.md)：零构建原生 ESM 模块拆分、`cell_trace` 单元格坐标协议与扩展指引
- [部署、CLI、评测与运维手册（DEPLOYMENT_AND_OPS.md）](docs/DEPLOYMENT_AND_OPS.md)：50 MB 极简核心到全量 GPU 分级安装、多阶段瘦身 Docker、远程 OpenAI 兼容向量/精排 API 与排障速查

---

## 一、v3.0 实时控制台与引用复核台预览

- **决策台与引用复核台（实时 SSE 进度条 + 单元格高亮 + 知识污染隔离 + HITL 行内复核）**
  ![决策与引用复核台](docs/v3-workbench-review.png)
- **多格式知识库文档管理与跨版本 Diff（PDF / DOCX / XLSX / CSV / MD / TXT 热入库与受影响规则告警）**
  ![知识库文档管理](docs/v3-docs-manager.png)
- **声明式规则包与 DriftRadar `invariants.v1.json` 零硬编码追问演练**
  ![声明式规则与不变量互连](docs/v3-policies.png)
- **双评测集零污染战报（20 题独立未见 Holdout 集 + 57 题开发回归集）**
  ![未见留出集评测战报](docs/v3-eval-holdout.png)

---

## 二、零答案污染实盘评测战报（严格区分开发集 / 未见留出集 / 历史云端基线）

本机 **RTX 5060 Ti 16GB (CUDA)** 实测 `BAAI/bge-small-zh-v1.5` + `BAAI/bge-reranker-base`（严格分离检索召回、仅答案正文覆盖、原块归属与安全指标，汇总快照归档于 `results/runs/`）：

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

> 诚实边界说明：以上 57 题与 20 题均为离线零费 GPU 实盘（无云端大模型语义判别）；2026-12-13 历史 `deepseek-flash` 云端端到端实盘基线为 **93.0% (53/57)**（零静默降级，归档于 `results/runs/20261213-deepseek-flash-live/`）。

---

## 三、架构亮点与跨工具互连

- **四轨向量与精排加速（`citeflow/embedder.py` + `store_backend.py`）**：支持本地 GPU/CPU PyTorch、轻量 ONNX（FastEmbed，零 PyTorch）、远程 OpenAI 兼容 `/v1/embeddings` 与 Cohere/SiliconFlow/vLLM `/v1/rerank` API、以及零依赖 Stub；内置 SQLite 内存向量快照缓存（写变更自动失效）、线程安全 Query/Rerank LRU 缓存与推理并发信号量。
- **文档版本生命周期与规则联动（`document_versions` Schema v2）**：每次覆写同名文档自动归档快照，通过 `GET /api/documents/{id}/diff` 或 `citeflow diff` 查看统一 Diff、数值变更与受影响的声明式规则告警。
- **企业 AI 可靠性五件套互连**：
  - **DriftRadar → CiteFlow**：热导入 `invariants.v1.json`，Stage 8 在线强制拦截越界声明（`invariant_violation`），文档变更 Diff 自动提示关联规则同步。
  - **CiteFlow → ContextMRI**：导出脱敏 `OpenAI Chat + _chaos` JSONL 直通 `context_mri scan`；6 工具原生 MCP Server（兼容 `mcp 1.x / 2.x`，全列表接口含 `limit` 截断）通过 `ContextMRI audit-mcp` **100/100** 满分门禁（Schema 税 825 tokens/轮，0 碰撞）。

---

## 四、分级安装、统一 CLI 与部署

```bash
git clone https://github.com/Ansel-Poiesis/citeflow-rag-agent.git
cd citeflow-rag-agent

# 极简核心 (~50 MB，零 PyTorch，适配远程 Embedding/Rerank API 或 Stub)
pip install -e .

# 推荐轻生产：含 PDF / DOCX / XLSX 全格式解析 (~120 MB，CI 同款)
pip install -e ".[office]"

# 本地全离线 GPU 神经模型（含 BGE Embedding + Cross-Encoder Reranker）
pip install -e ".[all]"
```

1. **统一 CLI（`citeflow`）**：
   ```bash
   citeflow status                                         # 查看运行时配置、语料与规则统计
   citeflow serve                                          # 启动工作台 http://127.0.0.1:8790
   citeflow serve --lexical-stub                           # 零 GPU 快速体验
   citeflow ingest ./company_docs --tenant acme --level L2 # 批量导入多格式企业文档
   citeflow diff <doc_id> --from-version 1 --to-version 2  # 对比文档版本变更与受影响规则
   citeflow eval --pipelines v1_naive_dense,v2_hybrid_rrf,v3_agent_rerank
   citeflow mcp                                            # 启动 6 工具原生 MCP stdio 服务端
   ```
   Windows 亦可直接双击或运行 `.\run_demo.cmd`。
2. **运行全量 51 项单元测试、对抗与工程回归（无需 GPU，CI 同款）**：
   ```bash
   python -m unittest discover -s tests -v
   ```
3. **多阶段瘦身容器部署（默认 `CITEFLOW_EXTRAS=office` 约 300 MB）**：
   ```bash
   docker build -t citeflow:3.0-slim .
   # 或使用 docker compose（需在 .env 中设置 >=16 字节随机 CITEFLOW_JWT_SECRET）
   docker compose up --build -d
   ```

## License

[MIT](LICENSE)
