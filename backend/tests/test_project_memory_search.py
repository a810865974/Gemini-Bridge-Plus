"""Project memory search through the desktop read-only store."""
import json
from pathlib import Path
import tempfile
import unittest

from gemini_bridge.gembridge_ext import hud_card_marks, project_memory_ops
from gemini_bridge.gembridge_ext.project_memory_search import (
    build_recall, extract_fields, fallback_bigrams, score_candidate, split_query,
)
from gemini_bridge.gembridge_ext.project_memory_store import ProjectMemoryStore


class MemorySearchTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.state = Path(directory.name)
        registry = {"projects": {"A": {"root": str(self.state)}}}
        (self.state / "projects.json").write_text(json.dumps(registry), encoding="utf-8")
        self.store = ProjectMemoryStore(self.state, "A")
        self.reader = project_memory_ops._MemoryReader(self.state, "A")

    def add(self, cid, text, at=1, *, digest=None, status="ready", card=None, shared=False, path=None):
        source = dict(type="job", id=cid, at=at, changed_files=[path] if path else [])
        fact = dict(project_id="A", cycle_id=cid, card_key=card or cid, chat_id="chat",
                    started_at=at, occurred_at=at, time_source="job", kind_flags=["job"],
                    excerpt=text, boundary="job", shared=shared, sources=[source])
        with self.store.connection(write=True) as db:
            self.store.write_cycle(db, fact)
            if digest is not None:
                db.execute("INSERT INTO cycle_digests(cycle_id,status,digest_json) VALUES(?,?,?)",
                           (cid, status, json.dumps(digest, ensure_ascii=False)))
                self.store._index(db, cid)

    def ids(self, query, **kwargs):
        return [r["cycle_id"] for r in self.reader.search_memory(query, **kwargs)]

    def test_summary_scope_and_ready_index(self):
        self.add("ready", "excerptnoise", digest={"title": "摘要命中"})
        self.add("raw", "excerptnoise", at=2)
        self.assertEqual(self.ids("excerptnoise", search_scope="summary"), [])
        self.assertEqual(self.ids("excerptnoise", summarized_only=True), [])
        self.assertEqual(self.ids("excerptnoise", search_scope="all"), ["raw", "ready"])
        self.assertEqual(self.ids("excerptnoise", summarized_only=True, search_scope="all",
                                  include_excerpt=False), ["ready"])
        for query in ("", "摘要"):
            row, = self.reader.search_memory(query, summarized_only=True, include_excerpt=False, hydrate=False)
            self.assertEqual(row["cycle_id"], "ready")
            self.assertFalse({"excerpt", "changed_files", "module_ids", "digest_json"} & row.keys())
            self.assertFalse(any(key.startswith("_d_") for key in row))
        with self.assertRaises(ValueError):
            self.reader.search_memory(search_scope="invalid")
        with self.reader.connection() as db:
            indexes = {row["name"]: row["partial"] for row in db.execute("PRAGMA index_list(cycle_digests)")}
        self.assertEqual(indexes["idx_digest_ready"], 1)

    def test_split(self):
        self.assertEqual(split_query(" \t　").terms, [])
        self.assertEqual(split_query("防闪１５０ms、WebView2加载，防闪 150MS").terms,
                         ["防闪", "150ms", "webview2", "加载"])
        self.assertEqual(split_query("《foo.py》|project_memory/C++ (C#) foo-bar.").terms,
                         ["foo.py", "project_memory", "c++", "c#", "foo-bar"])
        self.assertEqual(split_query("a A b c d e f g h i j").terms, list("abcdefgh"))

    def test_union_and_coverage(self):
        query = "动画 防闪 加载 150ms"
        self.add("all", "动画 防闪150ms加载", 1)
        self.add("three", "动画防闪加载", 2)
        self.add("two", "动画加载", 3)
        self.add("one", "150ms", 4)
        self.assertEqual(self.ids(query), ["all", "three", "two"])
        self.assertEqual(self.ids(query, offset=1, limit=1), ["three"])
        self.assertEqual(self.ids("  "), ["one", "two", "three", "all"])
        self.assertEqual(self.reader.search_memory(query)[0].keys(), self.reader.search_memory("")[0].keys())
        sql, args = build_recall(["150ms", "webview2", "动画"], has_trigram=True)
        self.assertIn("MATCH ?", sql)
        self.assertEqual(args, ['"150ms" OR "webview2"', "%动画%"])

    def test_fields(self):
        self.add("title", "", digest={"title": "防闪", "summary": "防闪", "tags": ["防闪"]})
        self.add("decision", "", 2, digest={"decisions": ["防闪"]})
        self.add("body", "防闪" * 50, 3)
        self.add("pending", "", 4, digest={"title": "防闪"}, status="pending")
        self.assertEqual(self.ids("防闪"), ["title", "decision", "body"])
        for key in ("title", "summary", "tags"):
            self.assertEqual(self.ids(key), [])
        fields = extract_fields("防闪", "{")
        self.assertEqual(score_candidate(["防闪"], fields), (1, 2))
        digest = {"discussion": {"summary": "加载"}, "conclusion": "动画",
                  "modules": ["界面"], "other": ["滚动"]}
        self.assertEqual(score_candidate(["加载", "动画", "界面", "滚动"],
                                         extract_fields("", json.dumps(digest))), (4, 14))

    def test_invalid_digest_keeps_excerpt_in_desktop_results(self):
        self.add("bad", "动画", digest={})
        with self.store.connection(write=True) as db:
            db.execute("UPDATE cycle_digests SET digest_json='{' WHERE cycle_id='bad'")
            self.store._index(db, "bad")
        items = project_memory_ops._read("search", self.state, self.reader, {"query": "动画"})["items"]
        self.assertEqual(items[0]["cycle_id"], "bad")
        self.assertIsNone(items[0]["digest"]["digest"])

    def test_boundary_and_single_character(self):
        self.add("a", "修复UI动画")
        self.add("b", "build require ui_state")
        self.assertEqual(self.ids("ui"), ["a"])
        self.assertEqual(self.ids("动 测试"), [])
        self.assertEqual(self.ids("动"), ["a"])

    def test_relaxation_and_stars_before_pagination(self):
        query = "动画 加载 防闪"
        for i in range(7):
            self.add(str(i), "动画", i)
        self.assertEqual(self.ids(query), ["6", "5", "4", "3", "2"])
        self.add("full", query, 10)
        self.add("shared", query, 11, shared=True)
        self.assertEqual(self.ids(query, offset=2), [])
        for key in ("shared", "0", "1"):
            hud_card_marks.set_card_starred(self.state, card_key=key, starred=True)
        self.assertEqual(self.ids(query, starred_only=True, offset=1, limit=1), ["0"])

    def test_bigrams_after_filter_only(self):
        query = "动画加载防闪"
        self.add("partial", "加载、动画、防闪")
        self.add("weak", "加载和动画")
        self.assertEqual(self.ids(query), ["partial"])
        self.add("exact", query)
        self.assertEqual(self.ids(query), ["exact"])
        self.assertEqual(self.ids(query, offset=1), [])
        hud_card_marks.set_card_starred(self.state, card_key="partial", starred=True)
        self.assertEqual(self.ids(query, starred_only=True), ["partial"])
        self.assertEqual(self.ids("动画测试"), [])
        for word in ("动画加", "动" * 4, "动画" * 9, "动画UI"):
            self.assertEqual(fallback_bigrams([word]), [])
        self.assertEqual(fallback_bigrams(["动画" * 8]), ["动画", "画动"])
        self.assertEqual(fallback_bigrams([query], literal_only=True), [])

    def test_literals(self):
        self.add("noise", "OR 动画")
        for query in ('" OR *', "%", "_", "\\", "！？", "动画 %"):
            self.assertTrue(split_query(query).literal_only)
            self.assertEqual(self.ids(query), [])
        self.add("symbols", "100%_\\")
        for query in ("%", "_", "\\"):
            self.assertEqual(self.ids(query), ["symbols"])

    def test_without_trigram(self):
        with self.store.connection(write=True) as db:
            db.execute("DROP TABLE memory_fts")
            db.execute("CREATE VIRTUAL TABLE memory_fts USING fts5(cycle_id UNINDEXED,body)")
        self.add("a", "WebView2加载")
        self.add("b", "加载")
        self.assertEqual(self.ids("WebView2加载"), ["a", "b"])
        self.assertEqual(self.ids("view2"), ["a"])

    def test_grouped_filtered_pages(self):
        mid = self.store.create_module("界面")
        for cid, card, text, path, digest in [
            ("best", "one", "加载 动画", "src/a", {}),
            ("newer", "one", "加载", "src/b", {}),
            ("second", "two", "动画", "src/c", {}),
            ("outside", "one", "加载 动画", "docs/d", {}),
            ("missing", "two", "加载 动画", "src/e", None),
            ("unassigned", "three", "加载 动画", "src/f", {}),
        ]:
            self.add(cid, text, 1 if cid == "best" else 2, digest=digest, card=card, path=path)
        for card in ("one", "two"):
            self.store.assign_card(card, [mid])
        req = dict(query="动画 加载", groupByCard=True, moduleId=mid, pathPrefix="src/",
                   summarizedOnly=True, searchScope="all", limit=1)
        first = project_memory_ops._read("search", self.state, self.reader, req)["items"]
        self.assertEqual([item["cycle_id"] for item in first], ["best"])
        self.assertEqual(first[0]["changed_files"], ["src/a", "src/b"])
        self.assertEqual(first[0]["module_ids"], [mid])
        second = project_memory_ops._read("search", self.state, self.reader, dict(req, offset=1))["items"]
        self.assertEqual([item["cycle_id"] for item in second], ["second"])

    def test_include_excerpt_false_limit_zero_and_single_conn_annotate(self):
        self.add("ready", "excerptnoise", digest={"title": "摘要命中"})
        for hydrate in (False, True):
            rows = self.reader.search_memory("excerptnoise", search_scope="all",
                                             include_excerpt=False, hydrate=hydrate)
            self.assertEqual([r["cycle_id"] for r in rows], ["ready"])
            self.assertNotIn("excerpt", rows[0])
        for grouped in (False, True):
            res = project_memory_ops._read("search", self.state, self.reader,
                                           {"query": "excerptnoise", "groupByCard": grouped, "limit": 0})
            self.assertEqual(res["items"], [])
            self.assertFalse(res["hasMore"])
            self.assertIsNone(res["nextOffset"])
        orphan = [{"cycle_id": "ready", "card_key": "ready", "module_ids": ["missing_module_id"]}]
        project_memory_ops._annotate(self.reader, orphan)
        self.assertEqual(orphan[0]["moduleNames"], [])
        conn_calls = 0
        orig_conn = self.reader.connection

        def counted_conn():
            nonlocal conn_calls
            conn_calls += 1
            return orig_conn()

        self.reader.connection = counted_conn
        completed = project_memory_ops._complete_page(
            self.reader, [[{"cycle_id": "ready", "card_key": "ready", "chat_id": "chat"}]], "full"
        )
        self.assertEqual(conn_calls, 1)
        self.assertEqual(completed[0]["moduleNames"], [])
