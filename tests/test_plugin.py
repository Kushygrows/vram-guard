from threading import Event
import unittest
from unittest.mock import patch

import yaml

from support import ROOT, module, plugin


class Context:
    def __init__(self, **values):
        self.get_config = values.get
        self.hooks = {}
        self.command = None
        self.cleanup = None

    def register_hook(self, name, callback):
        self.hooks[name] = callback
        return callback

    def on_unload(self, callback):
        self.cleanup = callback
        return callback

    def register_command(self, name, handler, **kwargs):
        self.name = name
        self.command = handler
        return handler

    def call(self, text):
        return self.command(text, platform="cli")


class PluginTests(unittest.TestCase):
    def load(self, **values):
        ctx = Context(**values)
        self.assertTrue(callable(getattr(plugin, "register", None)))
        plugin.register(ctx)
        if ctx.cleanup:
            self.addCleanup(ctx.cleanup)
        self.assertEqual(ctx.name, "vram-guard")
        return ctx

    def test_manifest_and_registrations_match(self):
        ctx = self.load()
        data = yaml.safe_load((ROOT / "plugin.yaml").read_text(encoding="utf-8"))
        self.assertEqual(data["name"], ctx.name)
        self.assertEqual(set(data["provides_hooks"]), set(ctx.hooks))
        self.assertEqual(set(ctx.hooks), {"pre_api_request", "post_api_request", "api_request_error",
                                         "pre_auxiliary_call", "post_auxiliary_call"})
        settings = {key: rule["default"] for key, rule in data["config_schema"].items()}
        cls = module("settings").Settings
        self.assertEqual(cls.load(settings.get), cls())
        self.assertEqual(set(settings), set(cls.__dataclass_fields__))
        self.assertIn("OFF", ctx.call("status"))

    def test_commands_are_runtime_only(self):
        runtime = module("runtime")
        with patch.object(runtime.Router, "inspect", return_value=runtime.Reading("no resident")), \
                patch.object(module("sensors").Detector, "sample",
                             return_value=module("sensors").Sample("sysfs", 9000, "OK")):
            ctx = self.load()
            self.assertIn("Added", ctx.call("add Custom Editor.exe"))
            self.assertIn("already", ctx.call("add custom editor"))
            self.assertIn("Custom Editor.exe", ctx.call("status"))
            self.assertIn("ON", ctx.call("on"))
            self.assertIn("OFF", ctx.call("off"))
            self.assertIn("no resident", ctx.call("doctor"))
            ctx.cleanup()
            self.assertIn("stopped", ctx.call("status"))
            self.assertNotIn("Custom Editor.exe", self.load().call("status"))

    def test_invalid_args_are_not_echoed_or_executed(self):
        ctx = self.load()
        original = ctx.call("status")
        for arg in ("add", "add ../../x", "add x;whoami", "add x|z", "add a\nb", "on now", "off!",
                    "add a*", "add a\\b", "on\x00", "add " + "y" * 2048, None):
            result = ctx.call(arg)
            self.assertIn("Usage:", result)
            self.assertEqual(ctx.call("status"), original)

    def test_remote_or_unknown_platform_denied(self):
        ctx = self.load()
        for platform in ("", None, "discord", "telegram", "slack", "api"):
            for arg in ("on", "off", "add X.exe", "doctor", "status"):
                self.assertIn("local", ctx.command(arg, platform=platform))
        self.assertIn("OFF", ctx.call("status"))
        self.assertNotIn("X.exe", ctx.call("status"))

    def test_invalid_config_cannot_arm_guard(self):
        with self.assertLogs("vram-guard", level="ERROR"):
            ctx = self.load(enabled="yes", processes=["x"])
        self.assertIn("invalid", ctx.call("on").lower())
        self.assertNotIn(" ON", ctx.call("status"))

    def test_enabled_discovery_and_hook_gate(self):
        seen = Event()
        sensors = module("sensors")
        runtime = module("runtime")
        def sample(*args, **kwargs):
            seen.set()
            return sensors.Sample("amd-smi", 4096, "OK")
        with patch.object(sensors.Detector, "sample", side_effect=sample), \
                patch.object(runtime.Router, "inspect", return_value=runtime.Reading("no resident")):
            ctx = self.load(enabled=True, check_interval_seconds=60)
            try:
                self.assertTrue(seen.wait(2))
                for start, finish in [("pre_api_request", "post_api_request"),
                                      ("pre_api_request", "api_request_error"),
                                      ("pre_auxiliary_call", "post_auxiliary_call")]:
                    ctx.hooks[start](provider="llamacpp", api_request_id="req")
                    ctx.hooks[finish](api_request_id="req")
                self.assertIn("ON", ctx.call("status"))
            finally:
                ctx.cleanup()
