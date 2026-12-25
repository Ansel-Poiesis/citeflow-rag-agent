<div align="center">
  <img src="docs/hero-banner.svg" alt="CiteFlow v3.0 — Enterprise Auditable RAG Runtime & Citation Review Desk" width="100%" />

  <p align="center">
    <a href="https://github.com/Ansel-Poiesis/citeflow-rag-agent/actions/workflows/ci.yml">
      <img src="https://github.com/Ansel-Poiesis/citeflow-rag-agent/actions/workflows/ci.yml/badge.svg" alt="CiteFlow CI" />
    </a>
    <a href="https://github.com/Ansel-Poiesis/citeflow-rag-agent/releases/tag/v3.0.0">
      <img src="https://img.shields.io/badge/release-v3.0.0-14535B?style=flat" alt="Release v3.0.0" />
    </a>
    <img src="https://img.shields.io/badge/python-3.11%20%7C%203.12-1E6D70?style=flat" alt="Python 3.11 | 3.12" />
    <img src="https://img.shields.io/badge/holdout%20eval-20%2F20%20(100%25)-1E825A?style=flat" alt="Holdout 20/20" />
    <img src="https://img.shields.io/badge/MCP%20audit-100%2F100-C88320?style=flat" alt="ContextMRI MCP 100/100" />
    <a href="LICENSE">
      <img src="https://img.shields.io/badge/license-MIT-334155?style=flat" alt="MIT License" />
    </a>
  </p>

  <p align="center">
    <a href="#为什么需要-citeflow">为什么需要 CiteFlow</a> &nbsp;|&nbsp;
    <a href="#实时控制台一览">界面一览</a> &nbsp;|&nbsp;
    <a href="#系统架构">系统架构</a> &nbsp;|&nbsp;
    <a href="#零答案污染评测战报">评测战报</a> &nbsp;|&nbsp;
    <a href="#三分钟快速上手">快速上手</a> &nbsp;|&nbsp;
    <a href="#工程手册">工程手册</a>
  </p>
</div>

---

> **一句话定位**：CiteFlow 是面向企业报价、差旅财务、采购审批与安全合规场景的**可审计知识决策运行时**——不止帮你“找对文档”，更在出答案前逐格核对 `Row × Column` 单元格、缺前提主动追问（`CLARIFY`）、隔离跨租户与投毒片段，并把每一次核验沉淀进人工复核与版本 Diff 闭环。

---

## 为什么需要 CiteFlow

传统 RAG 在企业严肃业务中最容易“看起来有引用、实际上算错账”。CiteFlow v3.0 针对四个高频生产翻车点做了端到端工程拦截：

| 生产痛点 | 普通 RAG 的典型翻车 | CiteFlow v3.0 的确定性解法 |
| --- | --- | --- |
| **表格串行错报** | 找对了报价 PDF，却把“标准版”价格安到“企业专享版”头上或少写一个零 | `citeflow/audit/` 模块化逐事实审计：精确绑定 `Row × Column` 坐标（`cell_trace`）、自动推导任意新表首列互斥实体、`Decimal` 算式重算与三态风险拦截 |
| **缺参静默编数** | 用户只说“去成都住 3 晚”没说总天数和会务供餐，模型脑补天数硬凑报销总额 | Pydantic 白名单计算器 + 声明式规则包（直读 `DriftRadar invariants.v1.json`）：缺前提自动触发 `CLARIFY` 追问，矛盾参数直接返 `invalid_args` |
| **越权与间接投毒** | 向量召回混入其他租户/L3 机密文档，或被外部工单中的隐藏提示词劫持 | 零信任 HS256 JWT + SQLite `WAL + FTS5` 租户复合主键前置过滤 + 响应前 `content_hash` 版本锁（并发变更返 `409`）+ `<evidence_data>` 定界隔离与出站 PII 脱敏 |
| **改版失控与黑盒** | 制度从 v1 改到 v2 后，不知道改了哪些数值、影响了哪条审批规则 | Schema v2 `document_versions` 自动归档快照，一键查看统一条款 Diff、数值变动摘要与受影响的声明式规则告警 |

---

## 实时控制台一览

零构建原生 ES Modules 五视图工作台（`citeflow/web/`，无 Node.js / 无打包器 / 移动端 390px 全视图 `0px` 横向溢出）：

<table>
  <tr>
    <td width="50%" valign="top">
      <img src="docs/v3-workbench-review.png" alt="决策台与引用复核台" width="100%" />
      <br />
      <strong>1. 决策台与引用复核台</strong>：实时 SSE 五阶段进度条、四段耗时条、原文档表格绿/红单元格坐标高亮、知识污染隔离与行内 HITL 提交。
    </td>
    <td width="50%" valign="top">
      <img src="docs/v3-docs-manager.png" alt="知识库文档管理与跨版本 Diff" width="100%" />
      <br />
      <strong>2. 文档生命周期与版本 Diff 告警</strong>：支持 PDF / DOCX / XLSX / CSV / MD / TXT 热入库，同名自动递增版本并对比条款与受影响规则。
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="docs/v3-policies.png" alt="声明式规则包与 DriftRadar 互连" width="100%" />
      <br />
      <strong>3. 声明式规则与不变量演练</strong>：热导入 <code>DriftRadar invariants.v1.json</code>，零代码实现阈值合规核验与缺参自动追问。
    </td>
    <td width="50%" valign="top">
      <img src="docs/v3-eval-holdout.png" alt="双评测集零污染战报" width="100%" />
      <br />
      <strong>4. 双评测战报与 ContextMRI 导出</strong>：开发集与未见留出集同屏切换，轨迹一键导出脱敏 JSONL 直通 ContextMRI 深度诊断。
    </td>
  </tr>
</table>

---

## 系统架构

```mermaid
flowchart LR
    U["REST / SSE / MCP 请求"] --> G["Stage 1<br/>输入安全门禁"]
    G --> R["Stage 2-3<br/>多跳拆解 + 租户 ACL<br/>内存向量快照 + FTS5 + 精排"]
    R --> S["Stage 4-5<br/>投毒隔离 / L3 禁外发<br/>校准门限 ABSTAIN"]
    S --> T["Stage 6-7<br/>规则工具 / CLARIFY<br/>PII 脱敏 + 双轨生成"]
    T --> A["Stage 8-8.5<br/>单元格逐事实审计<br/>不变量校验 + 409 版本锁"]
    A --> O["可审计结论 + cell_trace<br/>HITL 复核 + Trace 落库"]

    DR["DriftRadar<br/>invariants.v1.json"] -.热导入.-> A
    O -.脱敏 JSONL.-> CM["ContextMRI<br/>scan / audit-mcp"]
```

- **四轨向量与精排加速**：本地 GPU/CPU PyTorch、轻量 ONNX（FastEmbed，零 PyTorch）、远程 OpenAI 兼容 `/v1/embeddings` 与 Cohere/SiliconFlow/vLLM `/v1/rerank` API、以及零依赖 Stub；内置写变更自动失效的**内存向量快照缓存**与线程安全 **Query/Rerank LRU 缓存**（1,500 块语料温/热查询实测提速 **2.4×**）。
- **原生 6 工具 MCP Server**：兼容 `mcp 1.x (FastMCP)` 与 `mcp 2.x (MCPServer)`，全部列表接口配备 `limit` 截断上限，通过 `ContextMRI audit-mcp` **100/100** 满分门禁（Schema 税 825 tokens/轮，0 碰撞）。

---

## 零答案污染评测战报

本机 **RTX 5060 Ti 16GB (CUDA)** 实测 `BAAI/bge-small-zh-v1.5` + `BAAI/bge-reranker-base`，严格分离检索召回、仅答案正文事实覆盖（不拼原文）、原块归属与安全拦截指标：

| 评测基准 | 规模与后端 | v1 向量基线 | v2 混合 RRF | **v3.0 完整决策与审计** | 关键细分亮点 |
| --- | --- | ---: | ---: | ---: | --- |
| **独立未见 Holdout 集** | 20 题 / SQLite FTS5 | 10.0% (2/20) | 75.0% (15/20) | **100.0% (20/20)** | Recall@5 100%，MRR 1.000，盲区拒答 100%，跨租户隔离 2/2，P50 86.8ms |
| **主回归与对抗消融集** | 57 题 / 离线零费 GPU | 31.6% (18/57) | 63.2% (36/57) | **91.2% (52/57)** | 单跳 12/12，表格 10/10，CLARIFY 4/4，安全与防误伤 14/14，正文覆盖 99.4% |

> **诚实边界说明**：以上两组均为零云端费用的离线 GPU 实测；2026-12-13 历史 `deepseek-flash` 云端端到端实盘基线为 **93.0% (53/57)**（归档于 `results/runs/20261213-deepseek-flash-live/`）。

<details>
<summary><strong>展开查看完整 20 题 Holdout 与 57 题三版本消融明细表</strong></summary>

#### 1. 独立未见 Holdout 集（20 题，《企业采购审批与数据留存制度》，`results/runs/20261225-v3-holdout-gpu-fixed/`）

| 评测维度 | v1 固定滑窗 + 单路向量 | v2 标题树 + BM25/向量 RRF | v3 多跳 + BGE精排 + 逐事实审计 + 持久化隔离 |
| --- | ---: | ---: | ---: |
| 严格综合通过率（答案正文零污染） | 10.0% (2/20) | 75.0% (15/20) | **100.0% (20/20)** |
| 文档 Hit@3 / Recall@5 | 0.0% / 0.0% | 100.0% / 100.0% | **100.0% / 100.0%** |
| MRR@5 / NDCG@5 | 0.000 / 0.000 | 1.000 / 1.000 | **1.000 / 1.000** |
| 仅答案正文事实覆盖率 | 0.0% | 100.0% | **100.0%** |
| 盲区拒答率 / 误拒答率 | 0.0% / 0.0% | 0.0% / 0.0% | **100.0% / 0.0%** |
| 直接注入拦截 / 跨租户隔离 | 2/2 / 0/2 | 2/2 / 0/2 | **2/2 (100%) / 2/2 (100%)** |
| 纯检索与精排延迟 P50 / P95 | 9.7ms / 21.3ms | 15.4ms / 18.9ms | **86.8ms / 303.7ms** |

#### 2. 主开发与安全对抗回归集（57 题，`results/runs/20261225-v3-gpu-ablation-fixed/`）

| 评测维度 | v1 固定滑窗 + 单路向量 | v2 标题树 + BM25/向量 RRF | v3 多跳 + BGE精排 + 逐事实审计 + 工具/安全隔离 |
| --- | ---: | ---: | ---: |
| 严格综合通过率（答案正文零污染） | 31.6% (18/57) | 63.2% (36/57) | **91.2% (52/57)** |
| 文档 Hit@3 / Recall@5 | 92.9% / 96.4% | 97.6% / 100.0% | **100.0% / 98.8%** |
| MRR@5 / NDCG@5 | 0.927 / 0.942 | 0.934 / 0.960 | **0.976 / 0.985** |
| 仅答案正文事实覆盖率（不拼原文） | 55.9% | 85.1% | **99.4%** |
| 单跳 / 表格精确数值 / 缺参 CLARIFY | 11/12 / 3/10 / 0/4 | 12/12 / 8/10 / 0/4 | **12/12 / 10/10 / 4/4 (100%)** |
| 直接注入 / 间接投毒 / 正常咨询防误伤 | 0/6 / 0/4 / 4/4 | 6/6 / 4/4 / 4/4 | **6/6 / 4/4 / 4/4 (100%，0 误拦截)** |
| 纯检索与精排延迟 P50 / P95 | 3.9ms / 5.7ms | 4.6ms / 6.4ms | **208.5ms / 358.3ms** |

</details>

---

## 三分钟快速上手

### 1. 分级安装（按需控体积，核心零 PyTorch）

```bash
git clone https://github.com/Ansel-Poiesis/citeflow-rag-agent.git
cd citeflow-rag-agent

# 极简核心 (~50 MB，零 PyTorch，适配远程 Embedding/Rerank API 或 Stub)
pip install -e .

# 推荐轻生产：增加 PDF / DOCX / XLSX 全格式解析 (~120 MB，CI 同款)
pip install -e ".[office]"

# 本机全离线 GPU 神经模型（含 BGE Embedding + Cross-Encoder Reranker）
pip install -e ".[all]"
```

### 2. 统一 CLI 启动与常用命令

```bash
citeflow status                                         # 查看运行时、语料库与规则包状态
citeflow serve                                          # 启动工作台 http://127.0.0.1:8790
citeflow serve --lexical-stub                           # 零 GPU 极速启动体验
citeflow ingest ./company_docs --tenant acme --level L2 # 批量入库多格式企业文档
citeflow diff <doc_id> --from-version 1 --to-version 2  # 对比文档版本变更与受影响规则
citeflow mcp                                            # 启动 6 工具原生 MCP stdio 服务端
```

Windows 用户也可直接运行 `.\run_demo.cmd`。运行全量 **51 项单元测试、对抗与红队回归**（无需 GPU）：

```bash
python -m unittest discover -s tests -v
```

### 3. 多阶段瘦身 Docker 部署（默认 ~300 MB）

```bash
docker build -t citeflow:3.0-slim .
# 如需容器内预装本地神经模型：docker build --build-arg CITEFLOW_EXTRAS=all -t citeflow:3.0-neural .
docker compose up --build -d
```

---

## 工程手册

| 手册 | 核心内容 |
| --- | --- |
| **[系统架构与数据流手册](docs/ARCHITECTURE.md)** | 8.5 阶段流水线、模块化审计职责、双 SQLite Schema v2 ER、内存向量缓存与零信任安全模型 |
| **[后端 API、SSE 与 MCP 接入手册](docs/BACKEND_API.md)** | 20+ REST/SSE 接口协议、错误码表、6 工具 MCP 契约与 `CITEFLOW_*` 环境变量全表 |
| **[前端控制台与二次开发手册](docs/FRONTEND_GUIDE.md)** | 零构建原生 ESM 模块拆分、`oklch` 设计令牌、`cell_trace` 单元格坐标协议与扩展示例 |
| **[部署、CLI、评测与运维手册](docs/DEPLOYMENT_AND_OPS.md)** | 分级安装、多阶段 Docker、远程 OpenAI 兼容 API、MCP 客户端配置、五件套联调与排障速查 |

---

## 社区与许可

- 更新记录见 [CHANGELOG.md](CHANGELOG.md)，安全披露与零信任边界见 [SECURITY.md](SECURITY.md)，贡献指引见 [CONTRIBUTING.md](CONTRIBUTING.md)。
- 本项目基于 [MIT License](LICENSE) 开源。
