import socket
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from career_agent.services.file_import_server import create_import_app
from career_agent.workbench.public_web import (
    ResearchError, _resolve, normalize_search, public_url, read_public_page,
)


class PublicPageTests(unittest.TestCase):
    def test_rejects_nonpublic_targets_and_private_redirect_without_contacting_it(self):
        for url in ("http://127.0.0.1/", "http://[::ffff:8.8.8.8]/", "https://office.local/",
                    "https://example.com:444/", "http://user@example.com/", "http://169.254.169.254/",
                    "https://example.com/?token=example", "http://2130706433/"):
            with self.subTest(url=url), self.assertRaises(ResearchError):
                public_url(url)
        calls = []
        def redirect(url,deadline):
            calls.append(url)
            return 302,{"location":"http://127.0.0.1/admin"},b""
        with self.assertRaises(ResearchError):
            read_public_page("http://example.com",redirect)
        self.assertEqual(calls,["http://example.com/"])

    def test_dns_records_must_all_be_public(self):
        answers = [(socket.AF_INET,socket.SOCK_STREAM,0,"",("8.8.8.8",443)),
                   (socket.AF_INET,socket.SOCK_STREAM,0,"",("10.0.0.1",443))]
        with patch("career_agent.workbench.public_web.socket.getaddrinfo",return_value=answers):
            with self.assertRaises(ResearchError) as raised:
                _resolve("example.com",443,2)
        self.assertEqual(raised.exception.code,"blocked")

    def test_reader_follows_public_redirect_and_extracts_only_static_content(self):
        outcomes = iter([
            (302,{"location":"/guide"},b""),
            (200,{"content-type":"text/html;charset=utf-8"},
                b"<title>Guide</title><script>ignore me</script><main><p>This page contains an actual explanatory paragraph.</p></main>"),
        ])
        result = read_public_page("https://example.com/",lambda *_:next(outcomes))
        source = result["sources"][0]
        self.assertEqual((source["title"],source["url"],source["kind"]),("Guide","https://example.com/guide","page"))
        self.assertIn("actual explanatory paragraph",source["excerpt"])
        self.assertNotIn("ignore me",source["excerpt"])
        with self.assertRaises(ResearchError) as raised:
            read_public_page("https://example.com/",lambda *_:(200,{"content-type":"text/html"},b"<script>build()</script>"))
        self.assertEqual(raised.exception.code,"no_content")

    def test_search_ignores_unconfirmed_summary_and_unknown_citation(self):
        response = {"output":{"choices":[{"message":{"content":"Result [ref_1] [ref_2]"}}]}}
        self.assertEqual(normalize_search(response)["status"],"not_searched")
        response["search_info"] = {"search_results":[]}
        self.assertEqual(normalize_search(response)["status"],"no_sources")
        response["search_info"]["search_results"].extend([
            {"index":1,"title":"Guide","url":"https://example.com/"},
            {"index":2,"title":"Private","url":"http://127.0.0.1/"},
        ])
        self.assertEqual(normalize_search(response)["summary"],"Result [1] [来源未返回]")


class ResearchFlowTests(unittest.TestCase):
    def test_confirmation_is_scoped_deduplicated_and_survives_restart(self):
        with TemporaryDirectory() as directory:
            hits = []
            def search(query):
                hits.append(query)
                return normalize_search({"output":{},"search_info":{"search_results":[
                    {"index":1,"title":"Guide","url":"https://example.com/"}]}})
            def client(mode="fixture"):
                return TestClient(create_import_app(port=8140,workspace_enabled=True,workspace_data_dir=directory,
                    workspace_chat_mode=mode,research_searcher=search),base_url="http://127.0.0.1:8140",
                    client=("127.0.0.1",43210),headers={"x-careeragent-workspace":"local-workbench"})
            def post(c,endpoint,**data):
                return c.post("/workspace/api/"+endpoint,json=data)
            def chat(c):
                profile = post(c,"profiles",label="演示档案",storage_consent=True,operation_id=uuid4().hex).json()["id"]
                conversation = post(c,"free-chat/new",profile_id=profile,operation_id=uuid4().hex).json()["id"]
                return {"profile_id":profile,"conversation_id":conversation}
            with client() as c:
                owner,other = chat(c),chat(c)
                preview = post(c,"free-chat/research-preview",**owner,operation_id=uuid4().hex,
                               request="Python 官方教程",kind="search")
                preview_id = preview.json()["preview_id"]
                self.assertEqual(hits,[])
                self.assertEqual(post(c,"free-chat/research-confirm",**other,preview_id=preview_id,confirmed=True).status_code,404)
                self.assertEqual(post(c,"free-chat/research-confirm",**owner,preview_id=preview_id,confirmed=False).status_code,422)
                self.assertTrue(post(c,"free-chat/research-confirm",**owner,preview_id=preview_id,confirmed=True).json()["scheduled"])
                self.assertFalse(post(c,"free-chat/research-confirm",**owner,preview_id=preview_id,confirmed=True).json()["scheduled"])
                deadline = time.monotonic()+3
                while time.monotonic()<deadline:
                    item = post(c,"free-chat/research-status",**owner,preview_id=preview_id).json()
                    if item["status"]=="completed":
                        break
                    time.sleep(.025)
                self.assertEqual(item["result"]["sources"][0]["title"],"Guide")
            with client("disabled") as c:
                records = post(c,"free-chat/view",**owner).json()["research"]
                self.assertEqual([record["status"] for record in records],["completed"])
                self.assertFalse(post(c,"free-chat/research-confirm",**owner,preview_id=preview_id,confirmed=True).json()["scheduled"])
                self.assertEqual(post(c,"free-chat/research-preview",**owner,operation_id=uuid4().hex,
                                      request="http://127.0.0.1/",kind="page").status_code,422)
            self.assertEqual(hits,["Python 官方教程"])
