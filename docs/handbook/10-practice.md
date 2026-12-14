# 综合实验，从一条回答到一次技术答辩

本章安排三项练习。前两项只需本地 Python 环境，第三项从真实测试记录出发。每一项先写下你的预测，再运行，再解释预测和结果之间的差距。回头只看预测错误的地方，通常比重复阅读更能暴露知识空白。

## 实验一 · 追到一段上下文是怎样消失的

有人问“请求失败会重试几次”和“为什么请求失败后没有重试，如何排查”。两题都提到失败。第一题需要一个有依据的值，第二题需要解释触发条件和检查方法。请先猜它们应获得相同的输出预算吗？

在仓库根目录使用 `uv run --no-sync python -B` 进入交互环境，直接执行下面代码。示例中的源文件是人为构造的，只用于观察输入组装。

```python
from chains.rag import generation_input
from graph.nodes import orchestrator_node

body = "def request():\n" + "    # unrelated note\n" * 70 + "    return retry(limit=3)"
chunks = [{"file_path": "demo.py", "content": body, "metadata": {}}]
for question in ["请求失败会重试几次？", "为什么请求失败后没有重试，如何排查？"]:
    state = orchestrator_node({"user_query": question})
    packet = generation_input(question, chunks, state["intent"])
    print(state["intent"], packet["style"])
    print(len(packet["context"]), "limit=3" in packet["context"])
```

<details>
<summary>实验解读 · 两次都会被归为 bug_analysis，接下来呢？</summary>

两个输入的意图相同。第一题希望得到事实，打包器给出短答指示，裁剪时优先保留声明和返回行。第二题明确要求分析，保留传入的完整正文和验证步骤提示。两次都能看到 `limit=3`。注意这段代码绕过了工具的 1200 字符截断，实际接入检索时还要检查这个参数是否落在下一块。

再追问一句，`limit=3` 究竟表示三次重试，还是包含首次在内最多三次尝试？只看这里不能确定。你还需要 `retry` 的实现或契约。这一步训练的是识别缺少什么证据，而非把数字直接复述出来。

</details>

## 实验二 · 写一条能抓住错误的测试

打开 [第一章实验](../../scripts/trace_query.py)，找到删除文件之前的两个断言。试着在临时练习副本里添加一个问题，“twice 在哪里定义，又是怎样计算的？”预期它会走生成，因为还有解释任务。只验证回答出现 `numbers.py` 还不够，定位直答和生成解释都可能包含这个词。

```python
data = ask("twice 在哪里定义，又是怎样计算的？")
assert data["metadata"]["answer_mode"] == "generation"
assert data["metadata"]["tool_trace"]["status"] == "ok"
assert data["sources"]
```

紧接着，想象一个旧版错误。新问题沿用了上一次的来源，恰好也包含正确文件。上面的断言能发现它吗？打开 [请求隔离测试](../../tests/test_graph.py)，看它如何让两个查询命中不同文件，再主动向第二次调用传入上轮证据。

<details>
<summary>实验解读 · 怎样设计一对必然能区分行为的输入？</summary>

给问题甲只返回 `old.py`，问题乙只返回 `new.py`，并共用会话号。要求实际调用顺序恰好为甲、乙，第二个提示必须出现新文件且不能出现旧文件。再让第三题返回空结果，检查模型调用数没有继续增长。这样分别验证了取证、隔离和拒答，测试失败时容易定位。

</details>

## 实验三 · 不调用模型也能复算整份报告

先关掉报告，只看原始记录。下面的脚本用相同的 34 个问题，先计算整组均值提速，再去掉纯定位和负例。运行前先预测哪一个数字更大。

```python
from pathlib import Path
from json import loads

folder = Path("reports/data")
def rows(name):
    return loads((folder / f"chat-{name}.json").read_text())["rows"]

old, new = rows("baseline"), rows("current")
assert [r["id"] for r in old] == [r["id"] for r in new]
for group in [{"symbol", "natural", "multi", "negative"}, {"natural", "multi"}]:
    def seconds(records):
        return sum(r["latency_ms"] for r in records if r["category"] in group) / 1000
    print(round(seconds(old), 2), round(seconds(new), 2),
          round(seconds(old) / seconds(new), 2))
```

<details>
<summary>实验解读 · 为什么两种口径都值得报告？</summary>

第一组约 465.27 秒和 37.83 秒，平均提速 12.30 倍。只看自然语言与跨文件题，约 270.90 秒和 37.79 秒，平均提速 7.17 倍。新版在纯定义题上省掉了生成，这些题在旧版很耗时，在新版只花几毫秒。不同团队的问题构成不同，所以必须明确分母。

把 `folder` 改成 `Path("reports/data/blind")`，再比较 20 道扩展题。核对 [题目参考](../../evaluation/blind_cases.json) 与 [判分记录](../../reports/data/blind/chat-judgments.json)。找出一道“正确文件已经出现，但回答仍漏事实”的题，按第八章的顺序诊断。若没有这种题，可回到开发集 m02。

</details>

## 用九十秒把项目讲给面试官

> 我做了一个面向 Python 仓库的代码问答服务。一个常见问题是，用户问函数定义在哪，普通语义检索可能先找到调用它的地方。所以入库时我把顶层定义和原始行号写进代码块。在线搜索先看符号和词法证据，不够明确时再查向量，用排名融合拿到候选。
>
> 我把检索封装成只读工具，输入只接受问题。工作流确保先检索再作答。明确的定义问题由程序验证，解释和排错才交给模型。原版在 34 道开发题里用了 68 次模型调用，新版用了 18 次。为防止更新后仍读到旧结果，我用稳定块标识做增量写入，并让查询缓存跟随索引版本失效。
>
> 我用相同的本地模型、仓库提交和问题回放真实聊天路由。开发题平均从 13.68 秒降到 1.11 秒，核心任务从 22 题答对到 31 题。只看需要组织解释的两类题，平均约快七倍。换到 20 道更难的扩展题，平均耗时缩短到原来的约十二分之一，核心正确率却只有 50%。这两组都参与过调试。在最后 16 道未参与调整的题目上，平均提速 7.56 倍，核心任务正确数从 9 道增至 10 道。主要短板是缺标识符的口语提问、跨文件条件和证据裁剪。我会先标注必要证据行，确定信息在哪一步消失，再决定优化排序还是生成。

## 三次复习，把结论变成自己的判断

| 时间 | 关掉书要完成的动作 | 检查自己有没有说清楚 |
|---|---|---|
| 今天 | 画出从目录到回答的两条数据流 | 能分别指出嵌入、倒排、验证、工具和模型出现在哪里 |
| 明天 | 用纸笔手算一题，两个正确文件只找回一个，排在第二 | Recall@5 为 1/2，Precision@5 为 1/5，倒数排名为 1/2，首位错误 |
| 一周后 | 任选一道工程题，再换一个限制条件 | 例如把单机换成多进程，能解释哪些锁、缓存与任务状态会失效，并给出验收方案 |

最后做一次反向练习。如果面试官只记住“十倍”两个字，你能否马上补充测量入口、模型、题目分布和未达十倍的部分？做到这一点，再去看 [性能报告](../../reports/performance.md) 中的原始数据，你就能判断哪些数字可以引用，哪些还需要新实验。
