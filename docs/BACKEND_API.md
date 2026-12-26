# CiteFlow v3.0 后端 API、SSE 协议与 MCP 接入手册

本文档列出 CiteFlow v3.0 全部 HTTP REST / SSE 接口、MCP 工具契约、错误码约定及环境变量全表。服务启动后亦可直接访问 FastAPI 自动生成的 `/docs`（OpenAPI Swagger）与 `/openapi.json`。

---

## 一、鉴权约定与通用响应头

- 当 `CITEFLOW_AUTH_MODE=required` 时，除 `/healthz`、`/readyz`、`/` 与 `/assets/*` 外，所有 `/api/*` 均需携带：
  ```http
  Authorization: Bearer <HS256_JWT>
  ```
- JWT Payload 必填字段：`sub`（主体）、`tenant_id`（租户）、`roles`（角色数组，如 `["employee", "admin"]`）、`max_security_level`（`L1`/`L2`/`L3`/`L4`）、`iss`、`aud`、`exp`、`jti`。
- 写操作（文档上传/删除、规则包热导入、全局评测报告查看、`simulate_poison=true`）在零信任模式下仅限 `admin` 角色调用。
- 每个 HTTP 响应自动附带 `X-Request-ID`，服务端访问日志仅记录 `request_id / method / path / status / elapsed_ms`，零原始查询与 PII 落盘。

---

## 二、HTTP REST 接口总览

### 1. 健康探针与系统遥测

| 方法 | 路径 | 鉴权 | 说明 |
| --- | --- | --- | --- |
| `GET` | `/healthz` | 无 | 存活探针，返回 `{"status": "ok", "service": "citeflow", "version": "3.0"}` |
| `GET` | `/readyz` | 无 | 就绪探针，探测两张 SQLite 可用性与 `schema_version`；不可用返 `503` |
| `GET` | `/api/system` | 普通用户 | 返回当前租户可见切块数、向量/精排引擎、`cache_stats`、`vector_cache_stats` 与轨迹统计 |

### 2. 决策问答与实时 SSE 流

| 方法 | 路径 | 鉴权 | 说明 |
| --- | --- | --- | --- |
| `POST` | `/api/query` | 普通用户 | 同步执行完整 8.5 阶段决策并返回 JSON 结果 |
| `POST` | `/api/query/stream` | 普通用户 | Server-Sent Events 实时推送阶段轨迹与最终决策 |

**请求体（`QueryRequest`）**：
```json
{
  "query": "云枢企业专享版的年度软件费和一次性实施交付费分别是多少？",
  "pipeline_mode": "v3_agent_rerank",
  "top_k": 5,
  "llm_provider": "extractive",
  "llm_model": "",
  "simulate_poison": false,
  "clarify_overrides": null
}
```
- `pipeline_mode`：`v1_naive_dense` | `v2_hybrid_rrf` | `v3_agent_rerank`
- `llm_provider`：`extractive`（离线零费）| `deepseek` | `openai` | `ollama`
- `clarify_overrides`：首轮返回 `decision="clarify"` 后，前端回传用户补全的参数字典（如 `{"travel_days": 4, "covered_meal_days": 1}`）。

**响应核心字段**：
- `decision`：`answer` | `clarify` | `abstain` | `block`
- `stage_timings_ms`：`{"retrieval_ms": 18.2, "rerank_ms": 62.5, "generation_ms": 1.1, "audit_ms": 4.3, "total_ms": 86.8}`
- `claim_audit`：含 `verdict`（`pass`/`needs_review`/`block`）、`claims[]`（含表格坐标 `cell_trace` 与 `risk_flags`）、`derivations[]`、`invariant_audit`
- `citations[]`、`hits[]`、`security_audit`、`clarify_fields[]`、`trace_id`

**SSE `/api/query/stream` 帧协议**：
```text
event: start
data: {"query": "...", "pipeline_mode": "v3_agent_rerank"}

event: step
data: {"step": 1, "type": "guardrail_pass", "title": "输入安全校验通过", "elapsed_ms": 0.4, "detail": {...}}

event: result
data: { ...完整 AgentRunResult JSON... }

event: done
data: {}
```
遇到并发权限撤销或文档覆写冲突时，推送 `event: error`（`{"status": 409, "detail": "..."}`）后立即终止流。

### 3. 租户隔离文档生命周期与版本 Diff

| 方法 | 路径 | 鉴权 | 说明 |
| --- | --- | --- | --- |
| `GET` | `/api/documents` | 普通用户 | 列出当前租户且符合角色/密级权限的活跃文档（含 `version`、`chunk_count`、`table_chunks`） |
| `GET` | `/api/documents/{doc_id}/chunks` | 普通用户 | 按顺序返回文档切块明细与 `content_hash` |
| `GET` | `/api/documents/{doc_id}/versions` | 普通用户 | 返回该文档的归档版本列表（需 SQLite 持久化模式） |
| `GET` | `/api/documents/{doc_id}/diff` | 普通用户 | 对比两个归档版本（可选参数 `from_version`、`to_version`，默认对比最新相邻两版），返回统一 Diff、数值变更列表 `numeric_changes` 与受影响声明式规则 `impacted_rules` |
| `POST` | `/api/documents` | 管理员 | `multipart/form-data` 上传文件（`.md/.txt/.pdf/.docx/.xlsx/.csv`，1 MB 流式读取，超 15 MB 返 `413`） |
| `POST` | `/api/documents/text` | 管理员 | JSON 直接写入 Markdown / CSV 文本，同名自动递增版本号并归档快照 |
| `DELETE` | `/api/documents/{doc_id}` | 管理员 | 软删除文档、清理 FTS5 索引并刷新内存向量快照与 `live_policy` |

### 4. 声明式规则包与 DriftRadar 互连

| 方法 | 路径 | 鉴权 | 说明 |
| --- | --- | --- | --- |
| `GET` | `/api/policy-packs` | 普通用户 | 返回已加载规则包与规则列表 |
| `POST` | `/api/policy-packs/import` | 管理员 | 热导入 `DriftRadar invariants.v1` JSON 或自定义 YAML/JSON 规则包 |
| `POST` | `/api/policy-packs/evaluate` | 普通用户 | 执行零硬编码规则评估，缺参自动返回 `status="clarify"` 与 `missing_fields` |

### 5. 轨迹回流、人工复核（HITL）与评测战报

| 方法 | 路径 | 鉴权 | 说明 |
| --- | --- | --- | --- |
| `POST` | `/api/feedback` | 普通用户 | 给指定 `trace_id` 打标签（`good`/`retrieval_miss`/`hallucination`/`wrong_abstain`/`wrong_clarify`） |
| `GET` | `/api/traces?limit=15` | 普通用户 | 列出当前租户近期审计轨迹（上限 50） |
| `GET` | `/api/traces/{trace_id}/export-mri` | 普通用户 | 导出脱敏后的 `OpenAI Chat + _chaos` JSONL，可直接喂给 `ContextMRI scan` |
| `GET` | `/api/quote-history` | 管理员 + 可见报价政策 | 只读返回当前租户已通过核验、可独立复算的企业版 QPS 扩容历史回执（`rows` 仅含编号/时间/包数/原包价/扩容年费，不含原始问句与原文；`skipped` 统计未纳入条目） |
| `POST` | `/api/reviews` | 普通用户 | 提交逐条声明的人工复核结论（`approved`/`corrected`/`rejected`/`needs_policy_update`） |
| `GET` | `/api/reviews?limit=50&resolution=` | 普通用户 | 查询人工复核队列 |
| `GET` | `/api/reviews/export-yaml` | 普通用户 | 导出复核沉淀的黄金回归测试集 YAML |
| `GET` | `/api/eval-report?dataset=main\|holdout` | 默认租户管理员 | 读取主回归集（57 题）或未见留出集（20 题）评测战报快照 |

---

## 三、常见错误码字典

| HTTP 状态码 | 含义与触发场景 |
| --- | --- |
| `400 Bad Request` | 空查询、无效密级/流水线、损坏的 PDF/DOCX/XLSX、无法识别的规则清单格式、内存模式下调用版本 Diff |
| `401 Unauthorized` | 零信任模式下缺失/重复 `Authorization` 头、签名无效、Token 过期 |
| `403 Forbidden` | 非管理员调用上传/删除/规则导入/`simulate_poison`/全局评测报告/历史报价，或当前身份无可见报价政策 |
| `404 Not Found` | 文档、版本或轨迹不存在，或属于其他租户/超出当前角色与密级（统一隐藏存在性） |
| `409 Conflict` | Stage 8.5 响应前复验发现证据块已被并发修改或撤权 |
| `413 Request Entity Too Large` | 上传文件超过 15 MB 上限（流式读取阶段即中止） |
| `503 Service Unavailable` | `/readyz` 检测到 SQLite 存储异常 |

---

## 四、原生 MCP Server（6 工具契约）

通过 `citeflow mcp`（或 `python -m citeflow.mcp_server`）启动 stdio MCP 服务端，已通过 `ContextMRI audit-mcp` 满分门禁（Health 100/100，Schema 税 825 tokens/轮，0 碰撞、0 无界列表）：

| 工具名 | 参数 | 说明 |
| --- | --- | --- |
| `list_kb_documents` | `tenant_id="default"`, `limit=50` (1..200) | 列出租户已入库文档清单、版本与密级，带 `truncated` 截断标记 |
| `search_enterprise_kb` | `query`, `mode="v3_hybrid_rerank"`, `top_k=5` (1..10), `tenant_id="default"` | 执行受控范围三阶段混合检索 |
| `ask_citeflow_agent` | `query`, `pipeline_mode="v3_agent_rerank"`, `llm_provider="extractive"`, `tenant_id="default"` | 运行完整可审计知识决策 Agent |
| `run_policy_calculator` | `tool_name`, `arguments_json` | 调用白名单只读业务计算器 |
| `list_policy_packs` | `limit=50` (1..200) | 列出已加载声明式规则包与 `DriftRadar` 不变量摘要，带 `truncated` 标记 |
| `evaluate_declarative_policy` | `concept_key_or_query`, `inputs_json="{}"` | 零硬编码阈值合规校验与缺参 `CLARIFY` |

---

## 五、环境变量全表（`CITEFLOW_*`）

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `CITEFLOW_HOST` / `CITEFLOW_PORT` | `127.0.0.1` / `8790` | HTTP 服务监听地址与端口 |
| `CITEFLOW_AUTH_MODE` | `dev_local` | `dev_local` 或 `required`（零信任强鉴权） |
| `CITEFLOW_JWT_SECRET` / `KID` / `ISSUER` / `AUDIENCE` | 空 / `k1` / `citeflow-auth` / `citeflow-api` | `required` 模式 HS256 JWT 校验参数 |
| `CITEFLOW_USE_PERSISTENT_STORE` | `1` | `1` 开启 SQLite WAL + FTS5 持久化与版本 Diff；`0` 退回内存索引 |
| `CITEFLOW_USE_LEXICAL_STUB` | `0` | `1` 开启零模型确定性哈希向量（CI / 超轻容器） |
| `CITEFLOW_EMBED_BACKEND` | `auto` | `auto` \| `sentence_transformers` \| `onnx`（FastEmbed 无 PyTorch） |
| `CITEFLOW_EMBED_MODEL` / `CITEFLOW_RERANK_MODEL` | `BAAI/bge-small-zh-v1.5` / `BAAI/bge-reranker-base` | 本地向量与精排模型名 |
| `CITEFLOW_DEVICE` | `auto` | `auto` \| `cuda` \| `cpu` |
| `CITEFLOW_EMBEDDING_API_BASE` / `KEY` / `MODEL` | 空 | 远程 OpenAI 兼容 `/v1/embeddings` 适配器（SiliconFlow / vLLM / DashScope 等） |
| `CITEFLOW_RERANK_API_BASE` / `KEY` / `MODEL` | 空 | 远程 Cohere / SiliconFlow / vLLM `/v1/rerank` 适配器 |
| `CITEFLOW_CACHE_SIZE` | `512` | Query Embedding LRU 容量（Rerank 缓存为 2 倍；设 `0` 关闭） |
| `CITEFLOW_INFERENCE_CONCURRENCY` | `2` | 本地推理并发信号量上限 |
| `CITEFLOW_ABSTAIN_THRESHOLD` / `FALLBACK_THRESHOLD` | `0.55` / `0.35` | 校准精排拒答门限 |
| `CITEFLOW_LLM_PROVIDER` / `MODEL` / `BASE_URL` | `extractive` / 空 / 空 | 生成轨默认提供商（`DEEPSEEK_API_KEY` / `OPENAI_API_KEY` 按需配置） |
