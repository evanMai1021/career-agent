"""功能首页／跨端口顶层导航；只有公开虚构配置和资料，不调用模型。"""

import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from career_agent.paths import PROJECT_ROOT
from career_agent.services.api_app import create_app
from career_agent.services.file_import_server import create_import_app
from career_agent.services.managed_worker import build_app
from career_agent.services.private_case_runner import load_private_case
from career_agent.services.private_case_server import create_private_app
from career_agent.services.workspace import WorkspaceConfig, install_workspace, render_navigation


NAV = {"Sec-Fetch-Site": "same-site", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"}


class WorkspaceTests(unittest.TestCase):
    def config(self, private=False, model=False):
        return WorkspaceConfig(8130, 8132, 8131 if private else None, model)

    def client(self, key, *, private=False, model=False):
        config = self.config(private=private or key == "private", model=model)
        if key == "demo":
            app = create_app()
        elif key == "import":
            app = create_import_app(port=config.import_port, enable_model_format=model)
        else:
            case = load_private_case(PROJECT_ROOT / "examples/careeragent_v1_7_private_case_template.json")
            app = create_private_app(case, port=config.private_port)
        install_workspace(app, config, key)
        return TestClient(app, base_url=f"http://127.0.0.1:{config.port(key)}", client=("127.0.0.1", 40000))

    def test_configuration_roundtrip_and_no_private_path(self):
        config = self.config(private=True, model=True)
        self.assertEqual(WorkspaceConfig.decode(config.encode()), config)
        self.assertEqual(set(json.loads(config.encode())), {"demo_port", "import_port", "private_port", "model_enabled"})
        self.assertNotIn("case_file", config.encode())
        wb = WorkspaceConfig(8130, 8132, None, False, workbench_enabled=True)
        self.assertEqual(WorkspaceConfig.decode(wb.encode()), wb)
        self.assertEqual(set(json.loads(wb.encode())), {"demo_port", "import_port", "private_port", "model_enabled", "workbench_enabled"})

    def test_invalid_configuration_rejected(self):
        for change in [{"demo_port": True}, {"import_port": 0}, {"private_port": 65536},
                       {"private_port": 8130}, {"model_enabled": 1}, {"demo_port": "8130"}, {"workbench_enabled": 1}]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                WorkspaceConfig(**(dict(demo_port=8130, import_port=8132) | change))
        for raw in ['null', '[]', '{}', '"private-value"', self.config().encode()[:-1]+',"path":"secret"}', 'x'*257]:
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                WorkspaceConfig.decode(raw)

    def test_default_home_disables_private_and_does_not_load_case(self):
        with patch("career_agent.services.private_case_runner.load_private_case") as load:
            response = self.client("demo").get("/")
        load.assert_not_called()
        self.assertEqual(response.status_code, 200)
        self.assertIn("本次启动未配置", response.text)
        self.assertIn("--case-file", response.text)
        self.assertNotIn('href="http://127.0.0.1:8131/private"', response.text)
        self.assertNotIn("/workspace/chat", response.text)
        self.assertIn("不是实时健康监测", response.text)
        self.assertIn("关闭：", response.text)
        self.assertNotIn("<script", response.text)
        self.assertEqual(response.headers["Cache-Control"], "no-store")

    def test_explicit_private_and_model_are_configured_not_verified(self):
        response = self.client("demo", private=True, model=True).get("/")
        self.assertIn('href="http://127.0.0.1:8131/private"', response.text)
        self.assertIn("已允许：仍须", response.text)
        self.assertIn("可能产生费用", response.text)
        self.assertNotIn("synthetic_template", response.text)
        self.assertNotIn("evidence_id", response.text)

    def test_all_pages_have_home_and_custom_port_navigation(self):
        for key, route in [("demo", "/demo"), ("import", "/import"), ("private", "/private")]:
            with self.subTest(key=key), self.client(key, private=True) as client:
                response = client.get(route, headers=NAV)
                self.assertEqual(response.status_code, 200)
                self.assertIn('aria-label="功能导航"', response.text)
                self.assertIn('href="/"', response.text)
                self.assertIn('aria-current="page"', response.text)
                self.assertIn("http://127.0.0.1:813", response.text)
                self.assertEqual(client.get("/", headers=NAV).status_code, 200)

    def test_same_site_fetch_iframe_and_cross_site_navigation_rejected(self):
        for key, route in [("demo", "/demo"), ("import", "/import"), ("private", "/private")]:
            with self.client(key) as client:
                for headers in [{"Sec-Fetch-Site": "same-site"},
                                NAV | {"Sec-Fetch-Dest": "iframe"}, NAV | {"Sec-Fetch-Mode": "cors"},
                                NAV | {"Sec-Fetch-Site": "cross-site"}]:
                    for path in ["/", route]:
                        self.assertEqual(client.get(path, headers=headers).status_code, 403)

    def test_home_host_origin_query_and_proxy_boundary(self):
        with self.client("demo") as client:
            for headers in [{"Host": "localhost:8130"}, {"Origin": "https://invalid.example"},
                            {"Forwarded": "secret"}, {"X-Forwarded-For": "127.0.0.1"}]:
                self.assertEqual(client.get("/", headers=headers).status_code, 403)
            response = client.get("/?path=private-value")
            self.assertEqual(response.status_code, 422)
            self.assertNotIn("private-value", response.text)

    def test_remote_client_home_rejected(self):
        config = self.config()
        app = create_app()
        install_workspace(app, config, "demo")
        with TestClient(app, base_url="http://127.0.0.1:8130", client=("192.0.2.1", 40000)) as client:
            self.assertEqual(client.get("/").status_code, 403)

    def test_navigation_exception_never_allows_data_api_or_post(self):
        with self.client("import") as client:
            for path in ["/imports/text", "/imports/validate-json", "/imports/format-json", "/imports/analyses", "/import", "/"]:
                response = client.post(path, headers=NAV | {"X-CareerAgent-Import": "local-preview"}, json={})
                self.assertEqual(response.status_code, 403)
        with self.client("private") as client:
            self.assertEqual(client.get("/private/case", headers=NAV | {"X-CareerAgent-Private": "local-readonly"}).status_code, 403)
            self.assertEqual(client.post("/private/analyses", headers=NAV | {"X-CareerAgent-Private": "local-readonly"}, json={}).status_code, 403)

    def test_private_and_import_remain_separate(self):
        with self.client("private") as client:
            self.assertEqual(client.get("/private/case", headers={"X-CareerAgent-Private": "local-readonly"}).status_code, 200)
            self.assertEqual(client.post("/imports/analyses", json={}).status_code, 404)
        with self.client("import") as client:
            self.assertEqual(client.get("/private/case").status_code, 404)
            self.assertEqual(client.post("/imports/format-json", headers={"X-CareerAgent-Import": "local-preview", "Content-Type": "application/json"}, json={}).status_code, 403)

    def test_standalone_pages_do_not_infer_other_services(self):
        app = create_import_app()
        with TestClient(app, base_url="http://127.0.0.1:8002", client=("127.0.0.1", 40000)) as client:
            self.assertEqual(client.get("/").status_code, 404)
            self.assertNotIn('aria-label="功能导航"', client.get("/import").text)
            self.assertEqual(client.get("/import", headers=NAV).status_code, 403)
        self.assertEqual(render_navigation("unchanged", None, "import"), "unchanged")

    def test_home_resource_error_is_fixed(self):
        with self.client("demo") as client, patch("pathlib.Path.read_text", side_effect=OSError("private-value")):
            response = client.get("/")
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("private-value", response.text)

    def test_worker_checks_port_and_model_configuration_before_building(self):
        args = SimpleNamespace(service="import", port=8132, enable_model_format=False,
                               workspace_config=self.config(model=True).encode())
        with patch("career_agent.services.file_import_server.create_import_app") as factory, self.assertRaises(ValueError):
            build_app(args)
        factory.assert_not_called()
        mismatch = SimpleNamespace(service="import", port=8132, enable_model_format=False, workspace=False,
                                   workspace_config=WorkspaceConfig(8130, 8132, workbench_enabled=True).encode())
        with patch("career_agent.services.file_import_server.create_import_app") as factory, self.assertRaises(ValueError):
            build_app(mismatch)
        factory.assert_not_called()
        args.workspace_config = self.config().encode()
        app = build_app(args)
        self.assertEqual(app.state.workspace, self.config())

    def test_workbench_enabled_home_and_navigation_expose_workspace_routes(self):
        config = WorkspaceConfig(8130, 8132, None, False, workbench_enabled=True)
        app = create_app()
        install_workspace(app, config, "demo")
        with TestClient(app, base_url="http://127.0.0.1:8130", client=("127.0.0.1", 40000)) as client:
            home = client.get("/").text
            for route in ("/workspace", "/workspace/chat", "/workspace/study", "/workspace/retention"):
                self.assertIn(f"http://127.0.0.1:8132{route}", home)
            demo = client.get("/demo", headers=NAV).text
            self.assertIn("http://127.0.0.1:8132/workspace", demo)
            self.assertIn("http://127.0.0.1:8132/workspace/chat", demo)


if __name__ == "__main__":
    unittest.main()
