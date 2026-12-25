# CiteFlow v3.0 系统架构与数据流手册

本文档说明 CiteFlow v3.0 的核心流水线、模块化代码职责、双 SQLite 存储架构、向量缓存机制与零信任安全模型，面向架构评审与二次研发人员。

---

## 一、8.5 阶段可审计决策流水线

```mermaid
flowchart TD
    Q["用户请求 (REST / SSE / MCP)"] --> S1["Stage 1 输入安全门禁 guardrail"]
    S1 -- "命中直接注入/越权提取" --> BLK["BLOCK 安全拦截并落库审计"]
    S1 -- "通过" --> S2["Stage 2 无答案泄漏多跳拆解 + 自动路由"]
    S2 --> S3["Stage 3 租户/密级/ACL 预过滤 + 内存向量矩阵快照 + SQLite FTS5 + RRF + 精排"]
    S3 --> S4["Stage 4 证据安全隔离 (间接投毒隔离 / L3 禁外发公有云)"]
    S4 --> S5{"Stage 5 校准精排门限校验"}
    S5 -- "证据不足" --> ABS["ABSTAIN 强引证拒答"]
    S5 -- "证据充分" --> S6["Stage 6 白名单业务计算工具 / 缺参 CLARIFY"]
    S6 --> S65["Stage 6.5 出站 PII 脱敏网关 (仅外部 LLM)"]
    S65 --> S7["Stage 7 双轨生成 (离线零费抽取 / 云端或 Ollama 原生 Tool Calling)"]
    S7 --> S8["Stage 8 单元格逐事实核验 + DriftRadar 不变量交叉审计"]
    S8 --> S85{"Stage 8.5 响应前 ACL & content_hash 版本锁复验"}
    S85 -- "并发撤销或版本漂移" --> C409["409 Conflict 阻断防脏读"]
    S85 -- "一致" --> OUT["输出 ANSWER / CLARIFY + cell_trace + stage_timings_ms + Trace 落库"]
```

---

## 二、包与模块职责图

| 路径 | 职责 | 关键不变量 |
| --- | --- | --- |
| `citeflow/cli.py` | 统一 CLI 入口（`citeflow serve/ingest/diff/eval/mcp/status`） | 无 PyTorch 也能运行核心命令 |
| `citeflow/config.py` | 集中式环境变量与运行参数加载 | 所有外部路径/凭据通过 `CITEFLOW_*` 注入 |
| `citeflow/embedder.py` | 四轨向量与精排引擎（远程 OpenAI 兼容 API / ONNX FastEmbed / 本地 GPU PyTorch / 离线 Stub） | 线程安全 LRU 缓存 + 推理并发信号量 + `torch.inference_mode()` |
| `citeflow/parsers.py` | 多格式文档解析（PDF / DOCX / XLSX / CSV / MD / TXT） | 15 MB 上限、文件名净洗、DOCX 横向合并单元格 `_tc` 去重、PyMuPDF `try/finally` 释放句柄 |
| `citeflow/ingest.py` | 标题树父子块切分、表格结构保留与动态费率抽取 | 任意新上传表格自动参与检索与 `live_policy` 刷新 |
| `citeflow/store_backend.py` | SQLite WAL + FTS5 持久化语料库（Schema v2）与 `PersistentHybridRetriever` | 租户复合主键、fail-closed 空权限集拦截、内存向量快照缓存自动失效、版本历史与条款 Diff |
| `citeflow/retriever.py` | 内存版混合检索器（`HybridRetriever`） | `RLock` 并发写锁保护 + 截断 RRF + `rerank_ms` 分段计时 |
| `citeflow/audit/` | 模块化逐事实核验引擎（6 个子模块） | `claim_audit.py` 保留 100% 向后兼容门面 |
| ├─ `audit/numeric.py` | 中文大额/折扣/百分比/Unicode 负号归一化与严格数值边界 | 杜绝“200% 匹配 2 年”等伪等值穿透 |
| ├─ `audit/cohorts.py` | 实体互斥群组加载（`data/exclusive_cohorts.yaml`）+ 任意表格首列零配置自动推断 | 自动防范同表跨行张冠李戴 |
| ├─ `audit/table_grounder.py` | 表格行列坐标精定位与 `cell_trace` 构造 | 为引用复核台提供 `target_row/col` 与 `actual_row/col` |
| ├─ `audit/risk.py` | 三态风险标记（阈值否定、条件省略、方向性反义词冲突） | 拦截“含税/不含税”“提前/延期”等静默语义反转 |
| └─ `audit/engine.py` | 逐条声明与派生算式总控调度与裁决聚合 | 产出 `pass` / `needs_review` / `block` 裁决 |
| `citeflow/policy_pack.py` | 声明式规则包注册中心、`DriftRadar invariants.v1` 直读适配器与 `ContextMRI` JSONL 导出 | 零硬编码阈值评估与缺参自动生成 `CLARIFY` |
| `citeflow/agent.py` | 8.5 阶段决策编排与四段耗时采集（`stage_timings_ms`） | 空引用熔断、逐事实冲突熔断、不变量越界拦截 |
| `citeflow/server.py` | FastAPI 零信任 REST / SSE 服务与 `/assets` 原生 ESM 静态托管 | 1 MB 流式上传防 OOM、零 PII 访问日志、`X-Request-ID` |
| `citeflow/mcp_server.py` | 6 工具原生 stdio MCP 服务端 | 兼容 `mcp 1.x (FastMCP)` 与 `mcp 2.x (MCPServer)`，全列表接口带 `limit` 截断 |
| `citeflow/storage.py` | 审计轨迹、标注反馈与人工复核（HITL）SQLite 持久库 | 支持一键导出 YAML 回归测试集 |

---

## 三、双 SQLite 存储架构（WAL + Foreign Keys + Schema Version）

两张库均强制开启 `PRAGMA journal_mode=WAL`、`PRAGMA busy_timeout=5000`、`PRAGMA foreign_keys=ON`，并在启动时校验 `meta.schema_version`（高于当前代码支持版本即拒绝启动以防向下破坏）。

### 1. 语料与版本库（`.runtime/citeflow_corpus.db`，Schema v2）

```mermaid
erDiagram
    documents ||--o{ chunks : "tenant_id + doc_id (CASCADE)"
    documents ||--o{ document_versions : "tenant_id + doc_id"
    documents {
        TEXT tenant_id PK
        TEXT doc_id PK
        TEXT doc_name
        TEXT doc_code
        TEXT acl_roles_json
        TEXT security_level
        TEXT source_type
        TEXT trust_level
        TEXT content_hash
        INTEGER version
        INTEGER deleted
        TEXT updated_at
    }
    document_versions {
        TEXT tenant_id PK
        TEXT doc_id PK
        INTEGER version PK
        TEXT doc_name
        TEXT doc_code
        TEXT security_level
        TEXT content_hash
        INTEGER chunk_count
        TEXT snapshot_text
        TEXT created_at
    }
    chunks {
        TEXT tenant_id PK
        TEXT chunk_id PK
        TEXT doc_id FK
        TEXT parent_id
        TEXT section_path
        INTEGER page
        TEXT content
        TEXT parent_content
        INTEGER is_table
        TEXT content_hash
        BLOB embedding_blob
    }
```

- 同步维护 FTS5 虚表 `chunks_fts(tenant_id UNINDEXED, chunk_id UNINDEXED, tokenized_content)`，中英文分词后写入。
- 从 Schema v1 升级到 v2 为无感在线迁移：启动时自动建表 `document_versions` 并为现存活跃文档回填基线快照。

### 2. 审计与复核库（`.runtime/citeflow_traces.db`）

- `traces`：每次查询的决策、精排顶分、耗时、引用、审计结果、安全隔离计数（按 `tenant_id` 隔离，禁止落盘原始 PII）。
- `feedback`：人工回流标注（`good` / `retrieval_miss` / `hallucination` / `wrong_abstain` / `wrong_clarify`）。
- `claim_reviews`：引用复核台提交的逐条人工复核裁决（`approved` / `corrected` / `rejected` / `needs_policy_update`），可导出为黄金回归集 YAML。

---

## 四、检索性能与缓存一致性设计

1. **内存向量快照缓存（`PersistentHybridRetriever`）**：
   - 读请求不再全表扫描 SQLite 或逐行 `json.loads` / `np.frombuffer`。
   - 缓存签名由 `(mutation_seq, db_mtime_ns ^ wal_mtime_ns, db_size + wal_size)` 组成：
     - 进程内任意 `upsert_document` / `soft_delete_document` 立即递增 `mutation_seq` 触发重建；
     - 外部 CLI 进程（如 `citeflow ingest`）修改同一 SQLite 库时，文件/WAL 指纹变化同样自动失效刷新。
   - 缓存命中时仅在内存中按租户/角色/密级生成布尔下标切片，执行单次 BLAS 矩阵向量乘 `mat_slice @ q_vec`。
   - 若历史库中混入不同维度的向量（例如 stub 128 维与 BGE 512 维），自动降级重算防 `np.vstack` 崩溃。
2. **Query Embedding 与 Rerank LRU 缓存（`LocalNeuralModels`）**：
   - 线程安全 `OrderedDict` 有限容量 LRU（默认 `CITEFLOW_CACHE_SIZE=512`，设为 `0` 关闭）。
   - 精排缓存按 `(query, blake2b(passage))` 细粒度命中，仅把未命中片段送往 Cross-Encoder 或远程 Rerank API。
3. **并发推理护栏**：
   - 通过 `threading.BoundedSemaphore(CITEFLOW_INFERENCE_CONCURRENCY)`（默认 2）限制本地模型并发推理数，配合 `torch.inference_mode()` 防止高并发下显存抖动。

---

## 五、零信任与安全边界设计

- **双模式鉴权**：`dev_local`（本机快速演示）与 `required`（生产强校验 HS256 Bearer JWT，拒绝缺失或重复 `Authorization` 请求头）。
- **Fail-Closed 权限过滤**：显式空 `roles=set()` 或空 `allowed_levels=set()` 一律返回空集合，绝不回退为全量可见。
- **响应前版本锁（Stage 8.5）**：在最终输出答案前复核全部证据块的 `content_hash`、软删状态与租户 ACL；若处理期间文档被撤权或覆写，HTTP 返回 `409 Conflict` 阻断脏读。
- **跨租户隔离**：所有文档 CRUD、切块查看、版本 Diff、轨迹查询、HITL 复核与 ContextMRI 导出均绑定 `principal.tenant_id`，跨租户越权访问统一返 `404`（不泄露存在性）。
