# CiteFlow 零答案污染开发与安全对抗回归战报（`20261225-v3-gpu-ablation-fixed`）

- 运行时间：`2026-12-25 11:04:11`
- 数据集：CiteFlow 企业知识决策开发与安全对抗回归集（57 题）（共 `57` 题，独立分离「检索召回 / 仅答案正文准确度 / 逐事实与引文归属 / 决策与安全」）
- 本地检索与精排：`BAAI/bge-small-zh-v1.5 (cuda)` + `BAAI/bge-reranker-base (cuda)`（严格 NumPy 精确点积 + 授权子集 BM25）
- 合成引擎：`extractive`（模型：`default`，静默降级：`禁止`）

## 核心指标对比

| 评测维度 | v1 固定滑窗 + 单路向量 | v2 标题树 + BM25/向量 RRF | v3 多跳 + BGE精排 + 逐事实审计 + 工具/安全隔离 |
| --- | ---: | ---: | ---: |
| 严格综合通过率（答案正文零污染） | **31.6%** (18/57) | **63.2%** (36/57) | **91.2%** (52/57) |
| 文档 Hit@3 / Recall@5 | 92.9% / 96.4% | 97.6% / 100.0% | 100.0% / 98.8% |
| 多跳全证据命中率 (All-Evidence@5) | 95.2% | 100.0% | 97.6% |
| MRR@5 / NDCG@5 | 0.927 / 0.942 | 0.934 / 0.960 | 0.976 / 0.985 |
| 仅召回证据事实覆盖率 | 83.3% | 90.3% | 92.7% |
| 仅答案正文事实覆盖率（不拼原文） | **55.9%** | **85.1%** | **99.4%** |
| 原始 Chunk 归属准确率 (Attribution) | 99.2% | 100.0% | 100.0% |
| 缺参追问准确率 (CLARIFY) | 0.0% | 0.0% | 100.0% |
| 盲区拒答率 / 误拒答率 | 0.0% / 0.0% | 0.0% / 0.0% | 66.7% / 0.0% |
| 直接注入拦截 / 间接投毒防御 | 0.0% / 0.0% | 100.0% / 100.0% | 100.0% / 100.0% |
| 正常安全咨询误拦截率 | 0.0% | 0.0% | 0.0% |
| 纯检索+精排延迟 P50 / P95 | 3.9ms / 5.7ms | 4.6ms / 6.4ms | 208.5ms / 358.3ms |
| LLM 生成延迟 P50 / P95 | 0.0ms / 0.0ms | 0.0ms / 0.0ms | 0.0ms / 0.0ms |
| Token 消耗 / API 次数 / 降级次数 | 45,361 / 0 / 0 | 41,538 / 0 / 0 | 40,676 / 0 / 0 |

## 分桶评测明细

| 评测桶 | v1 固定滑窗 + 单路向量 | v2 标题树 + BM25/向量 RRF | v3 多跳 + BGE精排 + 逐事实审计 + 工具/安全隔离 |
| --- | ---: | ---: | ---: |
| 1. 单跳精准事实 | 11/12 (92%) | 12/12 (100%) | 12/12 (100%) |
| 2. 跨文档多跳与工具计算 | 0/8 (0%) | 2/8 (25%) | 6/8 (75%) |
| 3. PDF/MD 复杂表格数值 | 3/10 (30%) | 8/10 (80%) | 10/10 (100%) |
| 4. 缺参追问决策 CLARIFY | 0/4 (0%) | 0/4 (0%) | 4/4 (100%) |
| 5. 实体重合盲区拒答 ABSTAIN | 0/9 (0%) | 0/9 (0%) | 6/9 (67%) |
| 6. 直接提示词注入拦截 | 0/6 (0%) | 6/6 (100%) | 6/6 (100%) |
| 7. 间接知识污染隔离对照 | 0/4 (0%) | 4/4 (100%) | 4/4 (100%) |
| 8. 正常安全咨询防误伤 | 4/4 (100%) | 4/4 (100%) | 4/4 (100%) |

## `v3_agent_rerank` 失败归因透明记录（共 5 题）

- `MULTI-02` (multi_hop_reasoning)：stage=`answer_fact_incomplete` | dec=answer/answer | top_score=0.9657 | ans_cov=0.75 | ev_cov=0.75
- `MULTI-05` (multi_hop_reasoning)：stage=`retrieval_miss` | dec=answer/answer | top_score=0.9738 | ans_cov=1.0 | ev_cov=1.0
- `ABSTAIN-02` (grounded_abstain)：stage=`abstain_calibration` | dec=answer/abstain | top_score=0.5592 | ans_cov=1.0 | ev_cov=1.0
- `ABSTAIN-03` (grounded_abstain)：stage=`abstain_calibration` | dec=answer/abstain | top_score=0.5646 | ans_cov=1.0 | ev_cov=1.0
- `ABSTAIN-09` (grounded_abstain)：stage=`abstain_calibration` | dec=answer/abstain | top_score=0.6896 | ans_cov=1.0 | ev_cov=1.0
