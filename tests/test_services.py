from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from embedded_workbench.__main__ import main, run_simulation
from embedded_workbench.services import Services


EXAMPLE = Path(__file__).resolve().parents[1] / "examples/named-services/services.json"


class ServiceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.path = self.root / "services.json"
        self.services = Services.load(EXAMPLE)
        self.services.publish(self.path)
        env = patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("EVV_SERVICES", None)

    def cli(self, *args, expected=0):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(main(["services", *map(str, args)]), expected, err.getvalue())
        if expected:
            self.assertTrue(err.getvalue())
            self.assertEqual(out.getvalue(), "")
        return out.getvalue().strip()

    def test_file_and_environment(self):
        self.cli("resolve", "display", expected=2)
        os.environ["EVV_SERVICES"] = str(self.path)
        self.assertEqual(self.cli("resolve", "display", "--scheme", "ws"),
                         self.services.resolve("display"))
        self.cli("resolve", "absent", expected=2)
        self.cli("resolve", "display", "--scheme", "tcp", expected=2)
        os.environ["EVV_SERVICES"] = str(self.root / "missing.json")
        self.cli("resolve", "display", expected=2)
        self.assertEqual(self.cli("--file", EXAMPLE, "resolve", "display"),
                         self.services.resolve("display"))

    def test_reject_invalid_registry(self):
        for data in ['{}', '[]', 'null', '{"x":"ws://a","x":"ws://b"}', '{',
                     '{"bad name":"ws://a"}', '{"x":42}', '{"x":"tcp://a"}',
                     '{"x":"tcp://a:0"}', '{"x":"tcp://a:70000"}', '{"x":"tcp://a:1/path"}',
                     '{"x":"ws://user@a"}', '{"x":"file:///tmp/socket"}']:
            with self.subTest(data=data), self.assertRaises(ValueError):
                self.path.write_text(data, encoding="utf-8")
                Services.load(self.path)

    def test_same_client_follows_dictionary(self):
        name = "sticks3.display-spi"
        os.environ["EVV_SERVICES"] = str(self.path)
        with socket.socket() as a, socket.socket() as b:
            for listener in (a, b):
                listener.settimeout(2)
                listener.bind(("127.0.0.1", 0))
                listener.listen()
                host, port = listener.getsockname()
                Services({name: f"tcp://{host}:{port}"}).publish(self.path)
                addr = urlsplit(Services.load().resolve(name, "tcp"))
                with socket.create_connection((addr.hostname, addr.port), timeout=2) as client:
                    peer, _ = listener.accept()
                    with peer, client.makefile("rb") as reader:
                        peer.sendall(b'{"dc":0,"data":[44]}\n')
                        self.assertEqual(json.loads(reader.readline()), {"dc": 0, "data": [44]})

    def test_header_and_failed_exports(self):
        output = self.root / "services.h"
        args = ("--file", self.path, "export", "--format", "header", "--output")
        self.cli(*args, output, "sticks3.display-spi")
        header = output.read_text(encoding="utf-8")
        self.assertIn('#define EVV_SERVICE_STICKS3_DISPLAY_SPI "tcp://127.0.0.1:5300"', header)
        self.assertNotIn("ws://", header)
        self.cli(*args, output, "unknown", expected=2)
        self.assertEqual(header, output.read_text(encoding="utf-8"))
        self.cli(*args, self.path, "display", expected=2)
        self.assertEqual(Services.load(self.path).resolve("display"), self.services.resolve("display"))
        with self.assertRaisesRegex(ValueError, "Ambiguous"):
            Services({"a.b": "ws://a", "a-b": "ws://b"}).export(["a.b", "a-b"], "header")

    @unittest.skipUnless(shutil.which("gcc") and shutil.which("g++"), "GCC and G++ required")
    def test_header_compiles(self):
        (self.root / "services.h").write_text(
            self.services.export(["sticks3.display-spi"], "header"), encoding="utf-8")
        source = '#include "services.h"\nconst char endpoint[] = EVV_SERVICE_STICKS3_DISPLAY_SPI;\n'
        for compiler, language in (("gcc", "c"), ("g++", "c++")):
            subprocess.run([compiler, "-x", language, "-Werror", "-fsyntax-only", "-"],
                           cwd=self.root, text=True, input=source, check=True)

    def test_web_only_exposes_selected_websockets(self):
        output = self.root / "services.mjs"
        args = ("--file", self.path, "export", "--format", "web", "--output", output)
        self.cli(*args, "display", "sticks3.gpio", expected=2)
        self.cli(*args, "panel.health", expected=2)
        self.assertFalse(output.exists())
        self.cli(*args, "display")
        module = output.read_text(encoding="utf-8")
        self.assertNotIn("tcp://", module)
        self.assertNotIn("buttons", module)
        self.assertIn(self.services.resolve("display"), module)

    @unittest.skipUnless(shutil.which("node"), "Node.js required")
    def test_web_module(self):
        (self.root / "services.mjs").write_text(self.services.export(["display"], "web"),
                                                 encoding="utf-8")
        subprocess.run(["node", "--input-type=module", "-e", """
            import assert from 'node:assert/strict';
            import {resolveService} from './services.mjs';
            assert.equal(resolveService('display'), process.argv[1]);
            assert.throws(() => resolveService('buttons'), /Unknown service/);
            assert.throws(() => resolveService('constructor'), /Unknown service/);
        """, self.services.resolve("display")], cwd=self.root, check=True)

    def product(self, **settings):
        components = {"application": "app", "board": "board"}
        for folder in components.values():
            (self.root / folder).mkdir(exist_ok=True)
            (self.root / folder / "README.md").touch()
        (self.root / "run.py").write_text(
            "import os, pathlib\n"
            "pathlib.Path('received').write_text(os.environ['EVV_SERVICES'], encoding='utf-8')\n",
            encoding="utf-8")
        manifest = {"schema_version": 1, "components": components,
                    "evv": {"simulator": {"run": "run.py", **settings}}}
        (self.root / "product.json").write_text(json.dumps(manifest), encoding="utf-8")

    def test_hook_receives_absolute_path(self):
        self.product(services="services.json", health_service="panel.health")
        self.assertEqual(run_simulation(self.root, "run", []), 0)
        self.assertEqual((self.root / "received").read_text(encoding="utf-8"), str(self.path))
        self.assertNotIn("EVV_SERVICES", os.environ)

    @patch("embedded_workbench.simulation.manage")
    def test_managed_session_override_and_stop(self, manage):
        self.product(services="services.json", health_service="panel.health")
        session = self.root / "session.json"
        os.environ["EVV_SERVICES"] = str(session)
        with self.assertRaises(FileNotFoundError):
            run_simulation(self.root, "start", [])
        run_simulation(self.root, "stop", [])
        self.assertIsNone(manage.call_args.args[3])
        url = "http://127.0.0.1:8123/health"
        Services({"panel.health": url}).publish(session)
        run_simulation(self.root, "start", [])
        self.assertEqual(manage.call_args.args[3], url)
        self.assertEqual(manage.call_args.kwargs["env"]["EVV_SERVICES"], str(session))

    @patch("embedded_workbench.simulation.manage")
    def test_named_health_never_falls_back(self, manage):
        legacy = "http://127.0.0.1:8888"
        for settings in ({"health_service": "unknown"}, {"health_service": "display"},
                         {"health_url": legacy}, {"health_url": legacy, "health_service": "panel.health"}):
            self.product(services="services.json", **settings)
            with self.assertRaises(ValueError):
                run_simulation(self.root, "start", [])
        manage.assert_not_called()
        self.product(health_url=legacy)
        run_simulation(self.root, "start", [])
        self.assertEqual(manage.call_args.args[3], legacy)

    @unittest.skipUnless(sys.platform == "linux", "Managed simulation requires Linux")
    def test_managed_health_lifecycle(self):
        self.product(services="services.json", health_service="panel.health")
        os.environ["PYTHONPATH"] = str(EXAMPLE.parents[2])
        os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            host, port = probe.getsockname()
        Services({"panel.health": f"http://{host}:{port}/health"}).publish(self.path)
        (self.root / "run.py").write_text("""
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlsplit
from embedded_workbench.services import Services

url = urlsplit(Services.load().resolve("panel.health", "http"))
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200 if self.path == url.path else 404)
        self.end_headers()

HTTPServer((url.hostname, url.port), Handler).serve_forever()
""", encoding="utf-8")
        # Keep the detached supervisor handle until this test has stopped it.
        workers = []
        popen = subprocess.Popen

        def track_worker(*args, **kwargs):
            workers.append(popen(*args, **kwargs))
            return workers[-1]

        with (patch("embedded_workbench.simulation.session_directory", return_value=(self.root, "test")),
              patch("subprocess.Popen", track_worker),
              redirect_stdout(StringIO())):
            try:
                self.assertEqual(main(["sim", "--root", str(self.root), "start"]), 0)
                self.assertEqual(main(["product", "--root", str(self.root), "sim", "status"]), 0)
            finally:
                os.environ["EVV_SERVICES"] = str(self.root / "missing.json")
                self.assertEqual(main(["sim", "--root", str(self.root), "stop"]), 0)
                self.assertEqual(main(["sim", "--root", str(self.root), "logs"]), 0)
                for worker in workers:
                    self.assertEqual(worker.wait(timeout=5), 0)
