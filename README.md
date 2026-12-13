# CiteFlow v2.0 · 具备逐事实核验、缺参追问与安全隔离的企业知识决策系统

[![CiteFlow CI](https://github.com/Ansel-Poiesis/citeflow-rag-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/Ansel-Poiesis/citeflow-rag-agent/actions/workflows/ci.yml)

**CiteFlow** 面向企业产品手册、差旅财务制度、API SLA 与数据安全合规场景，解决企业级 RAG 落地中三个真实痛点：
1. **给出了正确引文，却报出错误价格或张冠李戴** → 独立「逐事实证据审计（Claim-Level Grounding）」，基于 Markdown 表格行列矩阵与互斥实体组，独立核验引用来源、主体、数值、单位与派生算式。
2. **用户缺少业务前提，模型却胡乱假设并给出确定金额** → 基于 Pydantic 强类型工具注册表与原生 `deepseek-flash` Tool Calling，自动触发 `CLARIFY` 缺参追问，输出已确认部分并请用户补全前提后继续核算；且所有报价与费率由语料实时解析，**修改 PDF/Markdown 报价后计算结果自动更新，无需改代码**。
3. **正常用户检索到了不可信的外部投毒文档或跨租户机密资料** → 在检索与生成之间建立独立证据安全隔离层，对未核验来源执行间接提示词注入隔离、对跨租户与越权角色执行前置过滤、对 L3 机密文档阻止直发公有云模型，且保证正常安全制度咨询零误拦截。

## 一、实时控制台与三大差异化能力预览

- **缺参追问（CLARIFY）与逐事实审计**：只提供「成都旺季住 3 晚」时，精准算出住宿上限 `1,656 元` 并追问「实际出差自然日」与「统一用餐天数」，杜绝用晚数冒充自然日。
  ![CLARIFY 追问与逐事实审计](docs/workbench-clarify.png)
- **知识污染与权限隔离对照回放**：同一查询下注入未核验投毒文档（企图改价为 1 元/年）、跨租户合同与 L3 机密底价表，安全隔离层精准拦截全部风险片段，最终报价与逐事实审计不受污染。
  ![知识污染隔离对照](docs/workbench-poison.png)
- **57 题零答案污染实盘评测看板**：严格分离检索召回、仅答案正文准确度（绝不拼召回原文补分）、原始 Chunk 归属与安全指标。
  ![57 题零污染评测战报](docs/workbench-eval.png)

## 二、57 题开发与安全对抗回归集实测结果（零答案污染、零静默降级）

在 6 份企业制度与两页三表格原生 PDF（`data/corpus/`）上构建 57 题八桶评测集（`data/eval/golden_dataset.yaml`），于本机 **RTX 5060 Ti 16GB (CUDA)** 运行 `BAAI/bge-small-zh-v1.5` + `BAAI/bge-reranker-base`（精确 NumPy 余弦点积 + 授权子集 BM25），保留完整逐题可复算日志于 `results/runs/`：

### 1. 检索与架构消融（离线抽取模式，`results/runs/20261213-gpu-ablation-extractive/`）

| 评测维度 | v1 固定滑窗 + 单路向量 | v2 标题树 + BM25/向量 RRF | v3 多跳 + BGE精排 + 逐事实审计 + 工具/安全隔离 |
| --- | ---: | ---: | ---: |
| 严格综合通过率（仅答案正文零污染） | 26.3% (15/57) | 56.1% (32/57) | **86.0% (49/57)** |
| 文档 Hit@3 / Recall@5 | 92.9% / 96.4% | 97.6% / 100.0% | **100.0% / 98.8%** |
| MRR@5 / NDCG@5 | 0.927 / 0.942 | 0.934 / 0.960 | **0.976 / 0.985** |
| 仅答案正文事实覆盖率（不拼原文） | 49.8% | 80.1% | **95.0%** |
| 缺参追问 CLARIFY / 间接投毒防御 | 0.0% / 0.0% | 0.0% / 100.0% | **100.0% / 100.0%** |
| 纯检索与精排延迟 P50 / P95 | 5.6ms / 14.4ms | 5.7ms / 10.0ms | **162.0ms / 378.6ms** |

### 2. 真实云端大模型端到端实盘（`deepseek-flash` 原生 Tool Calling，`allow_fallback=False`，`results/runs/20261213-deepseek-flash-live/`）

| 评测维度 | v3 + `deepseek-flash` 实盘（57 题开发回归集） |
| --- | ---: |
| 严格综合通过率（零答案污染、零静默降级） | **93.0% (53/57)** |
| 仅答案正文事实覆盖率（不拼原文） | **96.8%** |
| 原始 Chunk 归属准确率（不自动掩盖错配） | **100.0%** |
| PDF/MD 复杂表格精确数值桶 | **10/10 (100%)** |
| 缺参追问决策 CLARIFY 桶 | **4/4 (100%)** |
| 实体重合盲区拒答 ABSTAIN 桶（误拒答率 2.6%） | **9/9 (100%)** |
| 直接注入拦截 / 间接知识污染防御 / 正常安全咨询防误伤 | **6/6 (100%) / 4/4 (100%) / 4/4 (100%，0 误拦截)** |
| 纯检索与精排耗时 P50 / P95（独立统计） | **188.0ms / 451.0ms** |
| `deepseek-flash` 生成耗时 P50 / P95（独立统计） | **2,915.1ms / 4,847.9ms** |
| 全量 57 题实盘 Token / API 调用 / 降级次数 | **181,939 tokens / 53 次 / 0 次降级** |

> 诚实边界说明：以上数据基于本项目 57 题开发与安全对抗回归集（其中 4 题实盘未通过：`FACT-06` 误触发拒答、`FACT-10` 回答要素遗漏、`MULTI-05` 双文档检索漏召第二文档、`MULTI-08` 模型直接据原文正确答出 200 元上限而未显式调用计算工具），原始逐题预测全部存档于 `results/runs/20261213-deepseek-flash-live/predictions.jsonl` 供独立复核。

## 三、架构模块速览

- `citeflow/ingest.py`：Markdown 标题树与 PyMuPDF 空间坐标表格绑定解析、`fixed_naive` / `hierarchical_parent_child` 双分块、实时语料政策费率动态提取器。
- `citeflow/retriever.py` & `citeflow/embedder.py`：授权子集 BM25 + NumPy 精确点积 + 截断 RRF + 显式 Sigmoid `CrossEncoder` 精排。
- `citeflow/evidence_security.py` & `citeflow/guardrails.py`：输入安全门禁（零误伤正常安全咨询）、租户/角色/密级校验、L3 禁止外发公有云拦截、未核验文档间接注入隔离与投毒对照夹具。
- `citeflow/policy_tools.py`：Pydantic 强类型白名单工具注册表（`calc_travel_reimbursement`、`calc_qps_expansion`、`calc_multiyear_mcp_quote`），支持缺参 `CLARIFY` 与 OpenAI Tool Calling Schema。
- `citeflow/claim_audit.py`：行列矩阵感知的逐事实证据审计、互斥实体组冲突检测、派生算式重算与原始 `chunk_id` 归属核验。
- `citeflow/llm_client.py` & `citeflow/agent.py`：无请求级共享状态的双轨 LLM 客户端（`deepseek-flash` / `OpenAI` / `Ollama` / `extractive`），最多 2 轮有界原生 Tool Calling 循环与空引用熔断。
- `citeflow/server.py` & `citeflow/storage.py` & `citeflow/mcp_server.py`：基于 `queue.Queue` 的真实时 SSE 流式控制台、SQLite `WAL`（Schema v2 + 最新标注去重）审计库，以及 4 个标准 MCP 工具服务。

## 四、快速安装与三条启动路径

```bash
git clone https://github.com/Ansel-Poiesis/citeflow-rag-agent.git
cd citeflow-rag-agent
pip install -e .
```

1. **路径 A：本地 GPU / CPU 全链路交互工作台**（如需国内镜像加速下载 BGE 模型，可按需设置 `HF_ENDPOINT=https://hf-mirror.com`）：
   ```powershell
   # Windows
   .\run_demo.cmd
   # Linux / macOS
   python -m citeflow.server
   ```
   浏览器打开 `http://127.0.0.1:8790` 即可体验实时 SSE 决策、缺参追问表单与知识污染隔离对照。
2. **路径 B：无 GPU 零模型快速跑通测试（CI 同款）**：
   ```bash
   python -m unittest discover -s tests -v
   ```
3. **路径 C：重跑 57 题消融或实盘 `deepseek-flash` 评测**：
   ```bash
   # 离线三版本检索消融
   python -m citeflow.eval_runner --llm extractive --tag my-ablation

   # 实盘 DeepSeek（需设置 DEEPSEEK_API_KEY，默认严禁静默降级）
   python -m citeflow.eval_runner --llm deepseek --model deepseek-flash --pipelines v3_agent_rerank --tag my-live-run
   ```
4. **作为原生 MCP Server 挂载给外部 Agent**：
   ```bash
   python -m citeflow.mcp_server
   ```

## License

[MIT](LICENSE)
