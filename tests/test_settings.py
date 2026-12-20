import unittest

from support import module


class SettingsTests(unittest.TestCase):
    def test_default_policy_and_engine_names(self):
        s = module("settings").Settings.load({}.get)
        self.assertFalse(s.enabled)
        self.assertEqual(s.mode, "auto")
        self.assertEqual(s.processes, ("UnrealEditor.exe", "Unity.exe", "Godot.exe",
                                       "sbox-dev.exe", "blender.exe"))
        for name in ("unrealeditor", "UNITY.EXE", "godot", "sbox-dev", "blender"):
            self.assertTrue(s.matches(name))
        for name in ("unity-hub", "unity.exe.exe", "C:/Games/Unity.exe", "unity.dll"):
            self.assertFalse(s.matches(name))

    def test_closed_schema_and_invalid_values(self):
        for key, bad in {
            "enabled": [1, "false"], "notify": [None, 0], "mode": ["both", []],
            "check_interval_seconds": [0, -1, True, 999999],
            "cooldown_minutes": [-1, float("nan"), 1441],
            "vram_free_threshold_mb": [-1, True, "128"],
            "processes": [None, [], "unity", ["../bad"], ["x&y"], ["a\nb"],
                          ["--bad"], ["a" * 256], [42], ["x"] * 129],
        }.items():
            for value in bad:
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    module("settings").Settings.load({key: value}.get)

    def test_add_is_exact_bounded_and_immutable(self):
        s = module("settings").Settings.load({"processes": ["tool"]}.get)
        self.assertIs(s.add("TOOL.exe"), s)
        new = s.add("Godot_v4.5-stable_win64.exe")
        self.assertTrue(new.matches("godot_v4.5-stable_win64"))
        self.assertFalse(s.matches("Godot_v4.5-stable_win64"))
        with self.assertRaises(ValueError):
            s.add("$(command)")
