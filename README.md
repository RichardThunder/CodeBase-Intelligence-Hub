# CodeBase Intelligence Hub

给 Python 与 Markdown 仓库做带源码证据的问答。定位顶层定义时核对语法树，解释行为时把检索证据交给模型。FastAPI 聊天、流式聊天和 LangServe 共用同一检索器。适用于**可信的本地单进程开发环境**。

- [离线互动教程](static/handbook/index.html) 可直接在浏览器打开。支持全文搜索、章节导航、折叠练习、排名融合、召回率实验与打印。也可从 [Markdown 第一章](docs/handbook/01-first-request.md) 开始。
- [面试实战与参考回答](docs/handbook/09-interviews.md) 和 [综合实验](docs/handbook/10-practice.md) 适合复习。
- [重构思路与性能报告](reports/performance.md) 给出基准提交、逐题判分、完整回答耗时、检索和增量入库结果。本机 98 题混合均值提速 11.19 倍，包含 82 道开发与回归题。另看其中 16 道未参与调整的题，平均提速 7.56 倍。见[合并数据](reports/data/overall.json)与[预留题原始回答](reports/data/reserve/chat-current.json)。
- [原分阶段教程](docs/phased-tutorial/00-总览与阶段索引.md) 记录早期学习过程。并行工作流和部分实验检索器是学习示例。根目录 [main.py](main.py) 是带自动重载的本地开发启动脚本，服务入口在 [api/main.py](api/main.py)。

## 不用密钥，先做一次实验

安装 Python 3.11 和 uv，在仓库根目录执行。安装依赖需要软件源或已有缓存。实验使用临时 Chroma 与模型替身，检查插行、删除、版本刷新、检索缓存和拒答，不接触已有数据库。性能报告另用真实本地模型评测。

```bash
uv sync --locked --extra handbook
uv run --no-sync python -B -m scripts.trace_query
uv run --no-sync python -B -m unittest discover -s tests -v
uv run --no-sync python -B scripts/build_handbook.py
```

## 连接自己的代码库

在本地 `.env` 中配置与模型匹配的地址、密钥和名称，参考 [.env.example](.env.example)。不要提交密钥。若用本地 MiniLM 做向量，首次使用需下载权重。解释题仍需可用的聊天模型。远程嵌入可能发送待索引文本，远程聊天会发送问题和相关代码，请先确认授权范围。

```dotenv
OPENAI_API_KEY=replace-with-your-key
OPENAI_API_BASE=https://open.bigmodel.cn/api/paas/v4
LLM_MODEL=GLM-4.7
EMBEDDING_MODEL=local:all-MiniLM-L6-v2
CHROMA_COLLECTION=codebase_minilm_v2
CHROMA_PERSIST_DIR=./chroma_db
RETRIEVAL_MODE=adaptive
RETRIEVAL_K=5
RETRIEVAL_CACHE_SIZE=256
MODEL_TIMEOUT_SECONDS=60
```

使用与服务端实际支持相符的模型名。`EMBEDDING_MODEL` 也可使用同一兼容端点的远程嵌入模型。默认持久化在本地，设置 `CHROMA_HOST` 和 `CHROMA_PORT` 时连接远程 Chroma。换编码器或迁移没有归属标记的旧索引时，先建新集合，验证后切换。旧无标记数据不会被自动删除。

```bash
# 将路径换成被允许读取的代码库。用命令行同步时先停止读服务。
uv run --no-sync python -B -m scripts.ingest --repo-path /absolute/path/to/repo
uv run --no-sync uvicorn api.main:app --host 127.0.0.1 --port 8000
```

浏览器访问 [问答页面](http://127.0.0.1:8000/)、[教材](http://127.0.0.1:8000/static/handbook/) 或 [接口说明](http://127.0.0.1:8000/docs)。问答页面从 CDN 加载 Markdown 渲染依赖，教材为独立离线页面。服务运行中用页面或入库接口刷新，同步完成时自动更新词法索引。外部进程写库后需要重新启动读进程。

```bash
curl -sS http://127.0.0.1:8000/api/chat \
  -H 'Content-Type: application/json' \
  -d '{"query":"get_embeddings 在哪里定义？","session_id":"demo","include_sources":true}'
```

| 接口 | 行为 |
|---|---|
| `POST /api/chat` | 返回回答、来源和工具状态。设 `include_sources=false` 只隐藏来源数组 |
| `GET /api/chat/stream?query=...` | 返回 SSE 文本事件，以 `[DONE]` 结束。查询参数可能留在访问日志中 |
| `POST /api/ingest` | 发送 `{"repo_path":"/path/to/repo"}`，202 表示已受理，同一进程同时只跑一个任务 |
| `GET /api/ingest/{job_id}` | 返回 `running`、`complete` 或 `failed`。最近 100 个任务保存在内存 |
| `GET /api/health` | 检索版本、缓存和路径累计计数。未主动探测所有上游 |
| `GET /api/sessions/{session_id}/history` | 每个会话最近五条消息。历史不自动作为下一题的证据 |
| `POST /rag/invoke` | LangServe，示例输入为 `{"input":{"question":"如何分块？"}}` |

## 如何继续开发

阅读 [入库](retrieval/ingestion.py) → [词法索引](retrieval/lexical.py) → [在线检索](retrieval/runtime.py) → [工具与生成](chains/rag.py) → [状态图](graph/builder.py) → [路由](api/routes.py)。可选 `vector`、`hybrid` 和 `adaptive` 三种检索模式。`RETRIEVAL_CACHE_SIZE=0` 关闭候选结果缓存。更新文稿后运行上面的构建命令，提交 Markdown 与生成的 HTML。

当前没有登录、仓库访问控制、持久化任务队列或跨进程索引一致性。入库可读取服务账户可访问的目录，禁止直接暴露到不可信网络。多人使用前应加访问控制、根目录限制、版本化集合与审计。
