"""Simulator selection and dispatch, without a hypervisor or network."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from embedded_workbench import openvmm
from embedded_workbench.__main__ import main


class SimulatorTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.workspace = Path(temp.name).resolve()
        self.home = self.workspace / "openvmm-test"
        env = patch.dict("os.environ", EVV_OPENVMM_HOME=str(self.home))
        env.start()
        self.addCleanup(env.stop)
        self.blink = self.product("EvvBlink-RPI5", "blink")

    def product(self, name, profile=None):
        root = self.workspace / name
        root.mkdir()
        components = {"application": "app", "board": "board"}
        for directory in components.values():
            (root / directory).mkdir()
            (root / directory / "input").touch()
        (root / "simulate.py").touch()
        evv = {"simulator": {"run": "simulate.py", "test": ["simulate.py", "test"]}}
        if profile:
            evv["simulators"] = {"openvmm": {"profile": profile}}
        data = {"schema_version": 1, "components": components, "evv": evv}
        (root / "product.json").write_text(json.dumps(data))
        return root

    def cli(self, *args, root=None, expected=0, group="product"):
        output = StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            code = main([group, "--root", str(root or self.blink), *args])
        self.assertEqual(code, expected, output.getvalue())
        return output.getvalue()

    def sim(self, *args, **kwargs):
        return self.cli(*args, group="sim", **kwargs)

    def configure(self, **settings):
        path = self.blink / "product.json"
        manifest = json.loads(path.read_text())
        manifest["evv"].update(settings)
        path.write_text(json.dumps(manifest))

    @patch("subprocess.run")
    def test_sim_build_does_not_use_target_recipe(self, run):
        run.return_value.returncode = 0
        self.configure(target_build=["simulate.py", "compile"])
        self.assertIn("No simulation build", self.sim("build", expected=2))
        run.assert_not_called()
        self.configure(simulation_build=["simulate.py", "verify"])
        self.cli("build")
        self.assertEqual(run.call_args.args[0][-1], "compile")
        self.sim("build")
        self.assertEqual(run.call_args.args[0][-1], "verify")
        self.cli("build", "--for", "simulation")
        self.assertEqual(run.call_args_list[-1], run.call_args_list[-2])
        self.assertEqual(self.sim("list"), self.cli("sim", "list"))
        self.sim("build", "--simulator", "unknown", expected=2)
        self.assertEqual(run.call_count, 3)

    @patch("embedded_workbench.openvmm.manage", return_value=7)
    def test_sim_openvmm_build_and_forwarding(self, manage):
        for args in (["build", "--simulator=openvmm"], ["--simulator", "openvmm", "build"]):
            self.sim(*args, expected=7)
            manage.assert_called_with(self.blink, {"profile": "blink"}, "build", [])
        self.sim("test", "--simulator", "openvmm", "--", "--interrupt", expected=7)
        manage.assert_called_with(self.blink, {"profile": "blink"}, "test", ["--interrupt"])

    @patch("subprocess.run")
    def test_device_commands_require_explicit_hooks(self, run):
        actions = ("deploy", "start", "stop", "status", "logs", "test")
        for action in actions:
            self.assertIn("evv.device.", self.cli(action, expected=2))
        run.assert_not_called()
        self.configure(device={a: ["simulate.py", "device", a] for a in actions})
        run.return_value.returncode = 3
        for action in actions:
            self.cli(action, "--", "--port", "example", expected=3)
            self.assertEqual(run.call_args.args[0][-4:], ["device", action, "--port", "example"])
            self.assertEqual(run.call_args.kwargs["cwd"], self.blink)
        self.sim("test", expected=3)
        self.assertEqual(run.call_args.args[0][-1], "test")
        self.assertNotIn("device", run.call_args.args[0])

    @patch("embedded_workbench.simulation.manage", return_value=0)
    def test_managed_sim_commands(self, manage):
        for action in ("start", "status", "logs", "stop"):
            self.sim(action)
            self.assertEqual(manage.call_args.args[:2], (self.blink, action))
        self.sim("logs", "--", "--bad", expected=2)
        self.assertEqual(manage.call_count, 4)

    def test_log_tail_works_after_stop(self):
        from embedded_workbench.simulation import show_logs

        log = self.workspace / "session.log"
        with self.assertRaisesRegex(ValueError, "No simulator logs"):
            show_logs([log])
        log.write_bytes(b"omitted\n" + b"more\n" * 99 + b"last\n")
        output = StringIO()
        with redirect_stdout(output):
            self.assertEqual(show_logs([log]), 0)
        self.assertNotIn("omitted", output.getvalue())
        self.assertIn("last", output.getvalue())

    @patch("platform.machine", return_value="ARM64")
    @patch("sys.platform", "win32")
    def test_openvmm_logs(self, machine):
        folder = self.home / "blink"
        session = folder / "logs" / "20261220-004752-742205"
        session.mkdir(parents=True)
        (session / "serial.log").write_text("guest output")
        marker = folder / "current.txt"
        marker.write_text(session.name)
        self.assertIn("guest output", self.sim("logs", "--simulator", "openvmm"))
        marker.write_text("../bad")
        self.sim("logs", "--simulator", "openvmm", expected=2)

    @patch("subprocess.run")
    def test_discovery_does_not_require_windows_or_boot_a_vm(self, run):
        self.assertIn("local (default)", self.cli("sim", "list"))
        self.assertIn("openvmm", self.cli("sim", "list"))
        other = self.product("Other")
        self.assertNotIn("openvmm", self.cli("sim", "list", root=other))
        for name in ("openvmm", "invalid"):
            self.assertIn("not available", self.cli("sim", "start", "--simulator", name,
                                                    root=other, expected=2))
        run.assert_not_called()

    @patch("embedded_workbench.__main__.run_command", return_value=0)
    def test_local_is_default_and_forwards_hook_arguments(self, run):
        for choice in ([], ["--simulator", "local"]):
            self.cli("sim", "test", *choice, "--", "--simulator", "custom")
            self.assertEqual(run.call_args.args[0][-3:], ["test", "--simulator", "custom"])

    @patch("embedded_workbench.openvmm.manage", return_value=1)
    def test_selector_position_and_exit_status(self, manage):
        self.cli("sim", "--simulator", "openvmm", "status", expected=1)
        manage.assert_called_once_with(self.blink, {"profile": "blink"}, "status", [])
        self.cli("sim", "start", "--simulator=openvmm", expected=1)
        manage.assert_called_with(self.blink, {"profile": "blink"}, "start", [])
        self.cli("build", "--simulator", "openvmm", expected=2)
        self.assertEqual(manage.call_count, 2)
        self.cli("build", "--for", "simulation", "--simulator", "openvmm", expected=1)
        manage.assert_called_with(self.blink, {"profile": "blink"}, "build", [])

    @patch("subprocess.run")
    def test_wrong_host_and_unknown_profile_are_rejected(self, run):
        with patch("sys.platform", "linux"):
            self.assertIn("Windows ARM64", self.cli("sim", "start", "--simulator", "openvmm", expected=2))
        invalid = self.product("Other", "../unknown")
        self.assertIn("Unknown OpenVMM", self.cli("sim", "list", root=invalid, expected=2))
        run.assert_not_called()

    @patch("sys.platform", "win32")
    @patch("platform.machine", return_value="ARM64")
    @patch("subprocess.run")
    def test_stream_uses_one_session_and_requires_peer_to_start(self, run, machine):
        run.return_value.returncode = 0
        (self.home / "stream").mkdir(parents=True)
        tx = self.product("EvvStreamTx-RPI5", "stream-tx")
        self.assertIn("both VMs", self.cli("sim", "list", root=tx))
        self.assertIn("both Product", self.cli("sim", "start", "--simulator", "openvmm",
                                               root=tx, expected=2))
        run.assert_not_called()
        rx = self.product("EvvStreamRx-Lyra", "stream-rx")
        for root in (tx, rx):
            self.cli("sim", "stop", "--simulator", "openvmm", root=root)
            self.assertEqual(run.call_args.args[0][-2:], [str(openvmm.PACKAGE / "stream.py"), "stop"])
            self.assertEqual(run.call_args.kwargs["env"]["EVV_OPENVMM_HOME"], str(self.home))
            self.cli("sim", "test", "--simulator", "openvmm", "--", "--interrupt", root=root)
            self.assertEqual(run.call_args.args[0][-2:],
                             [str(openvmm.PACKAGE / "verify_stream.py"), "--interrupt"])
        self.cli("sim", "test", "--simulator", "openvmm", "--", "--interrupt", expected=2)
        self.assertEqual(run.call_count, 4)

    @patch("sys.platform", "win32")
    @patch("platform.machine", return_value="arm64")
    @patch("subprocess.run")
    def test_missing_image_and_idempotent_stop(self, run, machine):
        self.assertIn("openvmm.exe", self.cli("sim", "start", "--simulator", "openvmm", expected=2))
        self.assertIn("Stopped", self.cli("sim", "stop", "--simulator", "openvmm"))
        run.assert_not_called()

    @patch("embedded_workbench.openvmm.build_lock")
    @patch("subprocess.run")
    def test_builder_uses_installed_script_and_workspace_data(self, run, lock):
        run.return_value.stdout = b"/mnt/c/evv tools/build_blink.py\n"
        run.return_value.returncode = 0
        with patch.dict("os.environ", EVV_WSL_DISTRO="Debian-Test"):
            self.assertEqual(openvmm.build(self.home, "blink"), 0)
        lock.assert_called_once_with(self.home / "blink", "blink")
        lookup, build = run.call_args_list
        self.assertEqual(lookup.args[0][-1], str(openvmm.PACKAGE / "build_blink.py"))
        self.assertEqual(build.args[0], ["wsl.exe", "-d", "Debian-Test", "--exec",
                                         "python3", "-B", "/mnt/c/evv tools/build_blink.py"])
        self.assertEqual(build.kwargs["cwd"], self.home)

    @patch("embedded_workbench.openvmm.build_lock")
    @patch("subprocess.run")
    def test_builder_reports_windows_startup_errors(self, run, lock):
        run.return_value.returncode = 1
        run.return_value.stdout = "WSL の起動に失敗 ERROR_TIMEOUT".encode("utf-16-le")
        run.return_value.stderr = b""
        with self.assertRaisesRegex(RuntimeError, "ERROR_TIMEOUT"):
            openvmm.build(self.home, "stream")
        run.assert_called_once()

    @patch("embedded_workbench.openvmm.build_lock")
    @patch("subprocess.run")
    def test_builder_passes_profile_for_extended_products(self, run, lock):
        run.return_value.stdout = b"/mnt/c/evv/build_myfriend.py\n"
        run.return_value.returncode = 0
        self.assertEqual(openvmm.build(self.home, "myfriend", "myfriend-orangepi-zero2w"), 0)
        lock.assert_called_once_with(self.home / "myfriend-orangepi-zero2w", "myfriend-orangepi-zero2w")
        lookup, build = run.call_args_list
        self.assertEqual(lookup.args[0][-1], str(openvmm.PACKAGE / "build_myfriend.py"))
        self.assertEqual(build.args[0][-2:], ["--profile", "myfriend-orangepi-zero2w"])

    @patch("sys.platform", "win32")
    @patch("platform.machine", return_value="ARM64")
    @patch("subprocess.run")
    def test_extended_sbc_profiles_dispatch_with_profile_flag(self, run, machine):
        run.return_value.returncode = 0
        cases = [
            ("EvvBlink-OrangePiZero2W", "blink-orangepi-zero2w", "blink.py", "8802"),
            ("EvvBlink-OrangePiZero3W", "blink-orangepi-zero3w", "blink.py", "8803"),
            ("EvvBlink-LyraPlus", "blink-lyra-plus", "blink.py", "8812"),
            ("EvvServoPet-IMX91S", "servopet-imx91s", "servopet.py", "8768"),
            ("EvvServoPet-Lyra", "servopet-lyra", "servopet.py", "8767"),
            ("EvvMyFriend-OrangePiZero2W", "myfriend-orangepi-zero2w", "myfriend.py", "8793"),
            ("EvvMyFriend-LyraZeroW", "myfriend-lyra-zero-w", "myfriend.py", "8794"),
        ]
        for dir_name, profile_name, script_name, port in cases:
            root = self.product(dir_name, profile_name)
            self.assertIn(port, self.cli("sim", "list", root=root))
            (self.home / profile_name).mkdir(parents=True)
            self.cli("sim", "stop", "--simulator", "openvmm", root=root)
            self.assertEqual(
                run.call_args.args[0][-4:],
                [str(openvmm.PACKAGE / script_name), "--profile", profile_name, "stop"],
            )
            self.assertEqual(run.call_args.kwargs["env"]["EVV_OPENVMM_HOME"], str(self.home))

    @patch("embedded_workbench.__main__.run_command", return_value=0)
    def test_renode_simulator_declaration_and_dispatch(self, run):
        root = self.product("EvvKoyori-M5StickS3")
        manifest = json.loads((root / "product.json").read_text(encoding="utf-8"))
        manifest["evv"]["simulators"] = {"renode": {"profile": "esp32s3"}}
        (root / "product.json").write_text(json.dumps(manifest), encoding="utf-8")
        self.assertIn("renode  esp32s3", self.cli("sim", "list", root=root))
        self.cli("sim", "test", "--simulator", "renode", root=root)
        self.assertEqual(run.call_args.args[0][-1], "test")

        other = self.product("Other")
        self.assertNotIn("renode", self.cli("sim", "list", root=other))
        self.assertIn("not available", self.cli("sim", "start", "--simulator", "renode",
                                                root=other, expected=2))

        bad = self.product("BadRenode")
        bad_manifest = json.loads((bad / "product.json").read_text(encoding="utf-8"))
        bad_manifest["evv"]["simulators"] = {"renode": {}}
        (bad / "product.json").write_text(json.dumps(bad_manifest), encoding="utf-8")
        self.assertIn("Invalid Renode", self.cli("sim", "list", root=bad, expected=2))
