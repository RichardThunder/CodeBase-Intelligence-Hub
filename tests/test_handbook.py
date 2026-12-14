"""Build the offline reader against small disposable source trees."""

import re
import shutil
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.build_handbook import ASSETS, build


class ReaderTests(unittest.TestCase):
    def setUp(self):
        workspace = TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name).resolve()
        self.docs = self.root / "docs" / "handbook"
        self.docs.mkdir(parents=True)
        self.first = self.docs / "01-data.md"
        self.second = self.docs / "02-tools.md"

    def test_deterministic_offline_build_and_navigation(self):
        self.second.write_text(
            "# 工具\n\n## 调用方法\n\n[返回](01-data.md)", encoding="utf-8"
        )
        self.first.write_text(
            """# 检索

[源码](../../main.py#L23) · [下一章](02-tools.md#调用方法)

## 对照

同一段文字

同一段文字

## 对照

<details><summary>展开答案</summary>
**答案**
</details>

|文件|名次|
|---|---|
|a.py|1|

<!-- rrf -->

<!-- recall -->

```python
print('value')
```
""",
            encoding="utf-8",
        )
        (self.root / "main.py").touch()
        result = build(self.root)
        self.assertEqual(result, self.root / "static/handbook/index.html")
        html = result.read_text(encoding="utf-8")
        self.assertEqual(build(self.root).read_text(encoding="utf-8"), html)
        self.assertLess(
            html.index('<article id="ch-01"'), html.index('<article id="ch-02"')
        )
        self.assertIn('data-local="../../main.py#L23"', html)
        self.assertIn('data-source="main.py#L23"', html)
        self.assertIn('href="#ch-02-调用方法"', html)
        self.assertIn("<details><summary>展开答案</summary>", html)
        self.assertIn("<strong>答案</strong>", html)
        self.assertIn('<section class="rrf"', html)
        self.assertIn('class="rrf recall-lab"', html)
        self.assertEqual(html.count('class="table-wrap"'), 2)
        self.assertIn('class="language-python"', html)
        self.assertNotRegex(html, r"<(?:script|link|img) [^>]*(?:src|href)=")
        ids = re.findall(r' id="([^"]+)"', html.split("<script>")[0])
        self.assertEqual(len(ids), len(set(ids)))
        self.assertIn("ch-01-对照-1", ids)
        self.assertEqual(len([item for item in ids if item.startswith("ch-01-p-")]), 4)

    def test_code_examples_are_inert(self):
        self.first.write_text(
            "# Examples\n<script>alert(1)</script>\n\n```\n<!-- rrf -->\n<details>\n```",
            encoding="utf-8",
        )
        html = build(self.root).read_text(encoding="utf-8")
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertNotIn('<section class="rrf"', html)
        self.assertIn("&lt;details&gt;", html)

    def test_refuses_broken_or_escaping_links_and_invalid_chapters(self):
        for source in (
            "# Title\n\n[broken](../../missing.py)",
            "# Title\n\n[escape](../../../outside)",
            "# Title\n\n[jump](#missing)",
            "# Title\n\n![remote](https://example.org/image.jpg)",
            "# Title\n\n<details>",
            "No heading",
        ):
            with self.subTest(source=source):
                self.first.write_text(source, encoding="utf-8")
                with self.assertRaises((ValueError, FileNotFoundError)):
                    build(self.root)

    @unittest.skipUnless(
        shutil.which("node"), "Optional JavaScript syntax check needs Node"
    )
    def test_reader_syntax(self):
        subprocess.run(["node", "--check", ASSETS / "reader.js"], check=True)


if __name__ == "__main__":
    unittest.main()
