"""Graph and LCEL integration tests without an API key, database or network."""

import asyncio
import unittest

from langchain_core.documents import Document
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.retrievers import BaseRetriever
from pydantic import Field, ValidationError

from chains.rag import (
    NO_EVIDENCE,
    build_rag_chain,
    build_rag_chain_with_source,
    build_search_tool,
    generation_input,
    lookup_symbol,
)
from config.settings import Settings
from graph.builder import build_graph


def doc(text, path="src/main.py", **metadata):
    return Document(page_content=text, metadata={"source": path, **metadata})


class Lookup(BaseRetriever):
    rows: dict[str, list[Document]]
    calls: list[str] = Field(default_factory=list)

    def _get_relevant_documents(self, query, *, run_manager):
        self.calls.append(query)
        if query == "timeout":
            raise TimeoutError("private provider failure details")
        return self.rows.get(query, [])


class RecordingChat(FakeListChatModel):
    prompts: list[str] = Field(default_factory=list)

    def _call(self, messages, **kwargs):
        self.prompts.append(messages[-1].content)
        return super()._call(messages, **kwargs)


class GraphTests(unittest.TestCase):
    def setUp(self):
        self.lookup = Lookup(rows={})
        self.llm = RecordingChat(responses=["generated"])
        self.graph = build_graph(self.lookup, self.llm, Settings(_env_file=None))

    def invoke(self, query, **state):
        return self.graph.invoke(
            {"user_query": query, **state},
            config={"configurable": {"thread_id": "same-session"}},
        )

    def test_explanations_and_bugs_retrieve_then_generate_once(self):
        for query, intent in [
            ("How does {memory} work?", "explanation"),
            ("如何排查超时？", "bug_analysis"),
            ("Where is parse defined and how does it work?", "explanation"),
        ]:
            with self.subTest(query=query):
                self.lookup.rows[query] = [doc('return {"value": 3}')]
                result = self.invoke(query)
                self.assertEqual(result["intent"], intent)
                self.assertEqual(result["answer_mode"], "generation")
                self.assertEqual(result["final_answer"], "generated")
                self.assertEqual(result["tool_trace"]["tool"], "search_code")
                self.assertEqual(result["tool_trace"]["count"], 1)
                self.assertIn(query, self.llm.prompts[-1])
                self.assertIn('return {"value": 3}', self.llm.prompts[-1])
                self.assertIn("src/main.py", self.llm.prompts[-1])
        self.assertEqual(len(self.llm.prompts), 3)
        self.assertEqual(len(self.lookup.calls), 3)

    def test_question_length_and_explicit_request_for_depth_are_separate(self):
        docs = [{"file_path": "app.py", "content": "x" * 980, "metadata": {}}]
        for query in [
            "为什么有这个开关？",
            "为什么超时后没有重试？",
            "Given a class " + "A" * 181,
        ]:
            packet = generation_input(query, docs)
            self.assertIn(docs[0]["content"], packet["context"])
            self.assertIn("three short sentences", packet["style"])
        packet = generation_input("请逐步分析为什么有这个开关？", docs)
        self.assertIn("verification step", packet["style"])

    def test_session_and_user_state_cannot_supply_old_evidence(self):
        self.lookup.rows["first"] = [doc("first answer", "old.py")]
        self.lookup.rows["second"] = [doc("second answer", "new.py")]
        first = self.invoke("first")
        second = self.invoke(
            "second",
            next_agent="code",
            intent="bug_analysis",
            retrieved_chunks=first["retrieved_chunks"],
            final_answer="stale",
            iteration_count=90,
        )
        self.assertEqual(self.lookup.calls, ["first", "second"])
        self.assertNotIn("old.py", self.llm.prompts[-1])
        self.assertEqual(second["retrieved_chunks"][0]["file_path"], "new.py")
        self.assertEqual(second["iteration_count"], 1)
        self.assertEqual(
            [event["node"] for event in second["timestamps"]],
            ["orchestrator", "retrieval", "synthesizer"],
        )
        self.assertEqual(self.invoke("third")["answer_mode"], "abstain")
        self.assertEqual(len(self.llm.prompts), 2)

    def test_no_model_calls_on_invalid_empty_or_failure(self):
        for question, status, mode in [
            ("  ", "invalid", "error"),
            ("a" * 4097, "invalid", "error"),
            ("timeout", "error", "error"),
            ("missing", "empty", "abstain"),
        ]:
            with self.subTest(status=status):
                result = self.invoke(question)
                self.assertEqual(result["tool_trace"]["status"], status)
                self.assertEqual(result["answer_mode"], mode)
                self.assertEqual(result["retrieved_chunks"], [])
                self.assertNotIn("private provider", str(result))
        self.assertEqual(self.lookup.calls, ["timeout", "missing"])
        self.assertEqual(self.llm.prompts, [])

    def test_tool_rejects_parameters_and_bounds_results(self):
        self.lookup.rows["test"] = [doc("x" * 5000, token="secret")] * 12
        tool = build_search_tool(self.lookup)
        with self.assertRaises(ValidationError):
            tool.invoke({"query": "test", "path": "/tmp", "k": 300})
        self.assertFalse(self.lookup.calls)
        results = tool.invoke({"query": " test "})
        self.assertEqual(len(results), 5)
        self.assertEqual(len(results[0]["content"]), 1200)
        self.assertNotIn("secret", str(results))

    def test_exact_lookups_preserve_case_and_reject_compound_questions(self):
        for query in [
            "Where is ReadStream defined?",
            "Where can I find the definition of ReadStream?",
            "Which file contains the implementation of ReadStream?",
            "我想看 ReadStream 类的定义，应该打开哪个源文件？",
            "模块顶层的 ReadStream 函数定义在哪里？",
            "Where is the ReadStream class defined?",
            "In which module is the ReadStream function implemented?",
            "ReadStream 这个类在哪个文件里定义的？",
            "Which module implements ReadStream?",
            "ReadStream 类在哪个文件里？",
            "ReadStream 方法是在哪实现的？",
            "ReadStream 的定义在哪里？",
            "在哪能找到 ReadStream 的实现？",
            "ReadStream()函数定义在哪个文件？",
        ]:
            with self.subTest(query=query):
                self.assertEqual(lookup_symbol(query), "ReadStream")
        for query in [
            "Where is ReadStream defined and why?",
            "Which file defines the input and the output?",
            "ReadStream 在哪定义？又在哪里调用？",
        ]:
            self.assertIsNone(lookup_symbol(query))

    def test_factual_error_questions_do_not_force_a_walkthrough(self):
        for question, intent, detailed in [
            ("超时会重试几次？", "bug_analysis", False),
            ("一个任务抛出异常，其他任务还会继续吗？", "bug_analysis", False),
            ("是否会打印完整请求？", "general_qa", False),
            ("提供完整的调用示例", "general_qa", True),
            ("What exception does the loader raise?", "bug_analysis", False),
            ("Which example uses the parser?", "general_qa", False),
            ("示例代码用了哪个模型？", "general_qa", False),
            ("写入时抛出异常", "bug_analysis", True),
            ("为什么超时后没有重试？", "bug_analysis", False),
            ("How can I fix this error when writing?", "bug_analysis", True),
            ("Show an example of calling the loader", "general_qa", True),
        ]:
            with self.subTest(question=question):
                prompt = generation_input(question, [], intent)
                self.assertEqual("Explain the reasoning" in prompt["style"], detailed)

    def test_ast_metadata_resolves_ambiguous_repositories_and_indexes(self):
        self.lookup.rows["Writer"] = [
            doc(
                "class Writer:",
                path=f"/server/{root}/src/io.py",
                repo_root=f"/server/{root}",
                relative_path="src/io.py",
                symbols='{"Writer": 12}',
                start_line=12,
            )
            for root in ("alpha", "beta")
        ]
        result = self.invoke("Writer 在哪里定义？")
        self.assertEqual(self.lookup.calls, ["Writer"])
        self.assertEqual(result["answer_mode"], "definition")
        self.assertEqual(result["final_answer"].count("`src/io.py` 第 12 行"), 2)
        self.assertIn("alpha", result["final_answer"])
        self.assertIn("beta", result["final_answer"])
        self.assertNotIn("/server", str(result["retrieved_chunks"]))
        self.assertEqual(self.llm.prompts, [])

    def test_exact_lookup_requires_a_definition_and_does_not_guess_lines(self):
        self.lookup.rows["open_file"] = [
            doc("open_file()", "consumer.py"),
            doc("def open_file(): pass", "example.md"),
            doc('"""def open_file(): pass"""'),
            doc("def open_file(): pass", symbols="{}"),
            doc("def open_file(): pass", parse_error=True),
        ]
        query = "Where is open_file defined?"
        result = self.invoke(query)
        self.assertEqual(result["answer_mode"], "abstain")
        self.assertEqual(result["final_answer"], NO_EVIDENCE)
        self.lookup.rows["open_file"] = [doc("async def open_file(): pass")]
        result = self.invoke(query)
        self.assertEqual(result["answer_mode"], "definition")
        self.assertIn("src/main.py", result["final_answer"])
        self.assertNotIn("第", result["final_answer"])
        self.assertFalse(self.llm.prompts)

    def test_langserve_chains_accept_string_and_object_and_retrieve_once(self):
        self.lookup.rows["explain"] = [doc("x = {1}")]
        chain = build_rag_chain(self.lookup, self.llm)
        sourced = build_rag_chain_with_source(self.lookup, self.llm)
        self.assertEqual(chain.invoke("explain"), "generated")
        self.assertEqual(chain.invoke({"question": "explain"}), "generated")
        result = sourced.invoke({"question": "explain"})
        self.assertEqual(result["answer"], "generated")
        self.assertEqual(result["sources"][0]["content_preview"], "x = {1}")
        self.assertEqual(self.lookup.calls, ["explain"] * 3)
        self.assertEqual(
            sourced.invoke("unknown"), {"answer": NO_EVIDENCE, "sources": []}
        )
        self.assertEqual(len(self.llm.prompts), 3)

    def test_stream_emits_only_the_final_model(self):
        async def collect():
            self.lookup.rows["explain"] = [doc("data")]
            tokens = []
            async for mode, payload in self.graph.astream(
                {"user_query": "explain"}, stream_mode=["messages", "updates"]
            ):
                if mode == "messages":
                    chunk, metadata = payload
                    self.assertEqual(metadata["langgraph_node"], "synthesizer")
                    tokens.append(chunk.content)
                elif "synthesizer" in payload:
                    self.assertEqual(
                        payload["synthesizer"]["final_answer"], "generated"
                    )
            return "".join(tokens)

        self.assertEqual(asyncio.run(collect()), "generated")


if __name__ == "__main__":
    unittest.main()
