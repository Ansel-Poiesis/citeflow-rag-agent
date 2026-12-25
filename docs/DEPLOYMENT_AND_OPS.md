# CiteFlow v3.0 部署、CLI、评测与运维手册

本文档面向工程部署与日常运维，覆盖分级安装、标准 CLI、多阶段轻量 Docker、远程向量 API、MCP 客户端配置与跨工具联调。

---

## 一、分级安装策略（按需控体积）

CiteFlow v3.0 将依赖拆为极简核心包与按需可选扩展，避免在无 GPU 或仅调远程 API 的环境中拉入数 GB PyTorch：

| 安装档位 | 命令 | 典型体量 | 适用场景 |
| --- | --- | --- | --- |
| **Core（极简核心）** | `pip install .` | ~50 MB | MD/TXT/CSV 语料 + SQLite FTS5 + 远程 Embedding/Rerank API 或 `--lexical-stub` |
| **Office（推荐轻生产）** | `pip install ".[office]"` | ~120 MB | 在 Core 基础上增加 PDF / DOCX / XLSX 全格式解析（CI 默认档位） |
| **ONNX（本地无 PyTorch）** | `pip install ".[office,onnx]"` | ~260 MB | 无 PyTorch，使用 FastEmbed ONNX 在 CPU 上本地计算向量（设 `CITEFLOW_EMBED_BACKEND=onnx`） |
| **Full Neural（本地 GPU/CUDA）** | `pip install ".[all]"` | ~2.5–4 GB | 本机 GPU 跑 `BAAI/bge-small-zh-v1.5` + `BAAI/bge-reranker-base` 全离线闭环 |

---

## 二、统一 CLI 速查（`citeflow`）

安装后直接提供全局命令 `citeflow`（亦可运行 `python -m citeflow.cli`）：

```bash
# 1. 查看运行时配置、语料库与规则包状态
citeflow status

# 2. 启动本机开发控制台（SQLite FTS5 持久化，默认 http://127.0.0.1:8790）
citeflow serve

# 3. 无模型快速启动演示（零 GPU / CI 验真）
citeflow serve --lexical-stub

# 4. 零信任生产模式启动（强校验 HS256 Bearer JWT）
citeflow serve --host 0.0.0.0 --port 8790 --auth-mode required --jwt-secret "<STRONG_SECRET>"

# 5. 批量导入企业文档目录到指定租户与密级
citeflow ingest ./company_policies --tenant acme --level L2 --roles "employee,admin"

# 6. 命令行查看文档跨版本 Diff 与受影响声明式规则
citeflow diff <doc_id> --tenant default --from-version 1 --to-version 2

# 7. 运行离线或留出集基准消融评测（输出四段耗时画像）
citeflow eval --pipelines v1_naive_dense,v2_hybrid_rrf,v3_agent_rerank
citeflow eval --dataset data/eval/holdout_dataset.yaml --corpus data/corpus_holdout --persistent --no-update-latest

# 8. 启动原生 MCP stdio 服务端
citeflow mcp
```

---

## 三、四种典型部署方式

### 1. 多阶段瘦身 Docker（推荐生产）

默认以 `CITEFLOW_EXTRAS=office` 构建多阶段精简镜像（~300 MB，非 root 用户 `citeflow` 运行，内置 `/healthz` 探针）：

```bash
# 构建轻量生产镜像（配合远程 Embedding/Rerank API 或词项/ONNX）
docker build -t citeflow:3.0-slim .

# 如需容器内置 PyTorch 本地神经模型：
docker build --build-arg CITEFLOW_EXTRAS=all -t citeflow:3.0-neural .

# 运行（挂载持久化 SQLite 目录并注入零信任 JWT 密钥）
docker run -d --name citeflow \
  -p 8790:8790 \
  -v $(pwd)/.runtime:/app/.runtime \
  -e CITEFLOW_AUTH_MODE=required \
  -e CITEFLOW_JWT_SECRET="replace-with-32byte-random-secret" \
  -e CITEFLOW_EMBEDDING_API_BASE="https://api.siliconflow.cn/v1" \
  -e CITEFLOW_EMBEDDING_API_KEY="sk-..." \
  -e CITEFLOW_EMBEDDING_API_MODEL="BAAI/bge-m3" \
  -e CITEFLOW_RERANK_API_BASE="https://api.siliconflow.cn/v1" \
  -e CITEFLOW_RERANK_API_KEY="sk-..." \
  -e CITEFLOW_RERANK_API_MODEL="BAAI/bge-reranker-v2-m3" \
  citeflow:3.0-slim
```

### 2. 接入远程 OpenAI 兼容 Embedding / Rerank API（零本地 GPU）

只需配置以下环境变量，无需修改任何业务代码：
- Embedding：`CITEFLOW_EMBEDDING_API_BASE`、`CITEFLOW_EMBEDDING_API_KEY`、`CITEFLOW_EMBEDDING_API_MODEL`（兼容 OpenAI `/v1/embeddings`、vLLM、SiliconFlow、DashScope 等，返回向量自动 L2 归一化并进 LRU 缓存）。
- Rerank：`CITEFLOW_RERANK_API_BASE`、`CITEFLOW_RERANK_API_KEY`、`CITEFLOW_RERANK_API_MODEL`（兼容 Cohere / SiliconFlow / Jina / vLLM `/v1/rerank`，logits 自动 Sigmoid 映射到 `[0, 1]`）。

### 3. 接入桌面 MCP 客户端（Claude Desktop / Cursor / Antigravity）

```json
{
  "mcpServers": {
    "citeflow": {
      "command": "citeflow",
      "args": ["mcp"],
      "env": {
        "CITEFLOW_USE_PERSISTENT_STORE": "1"
      }
    }
  }
}
```
若客户端环境未安装 GPU 模型，可在 `args` 中追加 `"--lexical-stub"` 或在 `env` 中配置远程 Embedding/Rerank API。

### 4. 五件套联调（DriftRadar + ContextMRI）

- **接入 DriftRadar 不变量**：将 `DriftRadar` 导出的 `invariants.v1.json` 通过前端“声明式规则”页或 `POST /api/policy-packs/import` 热导入；后续所有回答都会在 Stage 8 自动与权威不变量交叉审计，越界声明即刻以 `invariant_violation` 阻断；文档更新后 Diff 也会自动告警受影响的关联规则。
- **导出到 ContextMRI 深度诊断**：在“评测战报与轨迹”页点击任意记录的 `导出 MRI`（或调 `GET /api/traces/{id}/export-mri`），将得到的脱敏 `.v1.jsonl` 直接交给 `python -m context_mri scan <file>`；同时可用 `context_mri audit-mcp` 校验 CiteFlow 6 个 MCP 工具的上下文税与截断边界（当前满分 100/100）。

---

## 四、运维备份与排障速查

### 1. SQLite 热备份（WAL 安全）
请勿在服务写入期间直接复制 `.db` 裸文件，推荐使用 SQLite Online Backup API 一致性快照：
```bash
python -c "import sqlite3; src=sqlite3.connect('.runtime/citeflow_corpus.db'); dst=sqlite3.connect('backup_corpus.db'); src.backup(dst); dst.close(); src.close()"
```

### 2. 常见问题定位

| 现象 | 原因 | 处置方式 |
| --- | --- | --- |
| 上传文件返 `413` | 超过 15 MB 流式上限 | 拆分超大文档或在 `citeflow/parsers.py` 调整 `MAX_UPLOAD_BYTES` |
| 上传 Office/PDF 返 `400` | 文件损坏、加密或未装 `[office]` 扩展 | 核查文件完整性，执行 `pip install ".[office]"` |
| 查询返 `409 Conflict` | Stage 8.5 发现证据在请求期间被改版或撤权 | 正常安全阻断，重新发起一次查询即可命中新版本 |
| 切换 Stub/BGE 后重启异常 | 历史 SQLite 中存在异构维度向量 | v3.0 已自动降级重算，建议对全量语料重跑 `citeflow ingest` 刷新持久化向量以恢复全速缓存命中 |
| 访问 `/api/*` 返 `401` | 启用了 `CITEFLOW_AUTH_MODE=required` | 点击控制台右上角“凭据”填入有效 HS256 JWT，或本地调试改 `CITEFLOW_AUTH_MODE=dev_local` |
