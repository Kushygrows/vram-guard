from dataclasses import replace
from threading import Event
import unittest
from unittest.mock import Mock

from support import module


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.guards = module("guard")
        self.settings = module("settings").Settings(enabled=True, cooldown_minutes=1)
        self.reading = module("runtime").Reading
        self.sample = module("sensors").Sample
        self.scan = Mock(return_value=("Unity.exe",))
        self.detector = Mock()
        self.detector.sample.return_value = self.sample("nvidia-smi", 4096, "OK")
        self.now = 10.0
        self.router = Mock()
        self.router.inspect.return_value = self.reading("idle", "sample", 2222)
        self.post = Mock(return_value="unloaded")
        self.router.release.side_effect = lambda prior, commit: commit(self.post)
        self.g = self.make()

    def make(self, **opts):
        return self.guards.Guard(replace(self.settings, **opts), router=self.router,
                                 detector=self.detector, scan=self.scan, clock=lambda: self.now)

    def twice(self, guard):
        guard.poll()
        self.now += 10
        guard.poll()

    def test_auto_waits_for_two_idle_reads_and_honors_cooldown(self):
        self.g.poll()
        self.post.assert_not_called()
        self.now += 10
        self.g.poll()
        self.post.assert_called_once()
        self.twice(self.g)
        self.post.assert_called_once()
        self.now += 60
        self.twice(self.g)
        self.assertEqual(self.post.call_count, 2)
        self.scan.return_value = ()
        self.now += 100
        self.twice(self.g)
        self.assertEqual(self.post.call_count, 2)
        self.assertIn("clear", self.g.status())

    def test_disabled_does_not_poll(self):
        self.twice(self.make(enabled=False))
        self.scan.assert_not_called()
        self.detector.sample.assert_not_called()
        self.router.inspect.assert_not_called()

    def test_process_only_does_not_query_gpu(self):
        self.twice(self.make(mode="process_only"))
        self.detector.sample.assert_not_called()
        self.post.assert_called_once()

    def test_auto_without_gpu_uses_process(self):
        self.detector.sample.return_value = self.sample("process_only", None, "none")
        self.twice(self.g)
        self.post.assert_called_once()
        self.assertIn("process_only", self.g.status())

    def test_vram_only_never_uses_process_or_unknown_measurement(self):
        g = self.make(mode="vram_only")
        with self.assertLogs("vram-guard", level="WARNING"):
            for free in (None, 2048, 2049):
                self.detector.sample.return_value = self.sample("amd-smi", free, "sample")
                self.twice(g)
        self.post.assert_not_called()
        self.detector.sample.return_value = self.sample("amd-smi", 0, "OK")
        self.twice(g)
        self.post.assert_called_once()
        self.scan.assert_not_called()

    def test_auto_responds_to_pressure_without_editor(self):
        self.scan.return_value = ()
        self.detector.sample.return_value = self.sample("sysfs", 100, "OK")
        self.twice(self.g)
        self.post.assert_called_once()

    def test_inflight_includes_auxiliary_and_failed_requests(self):
        for req in ("main", "vision"):
            self.g.begin(provider="llamacpp", api_request_id=req)
        self.twice(self.g)
        self.g.end(api_request_id="main")
        self.twice(self.g)
        self.post.assert_not_called()
        self.g.end(api_request_id="vision", error="test")
        self.twice(self.g)
        self.post.assert_called_once()

    def test_intervening_local_generation_invalidates_first_sample(self):
        self.g.poll()
        self.g.begin(api_request_id="x", base_url="http://127.0.0.1:7777/v1")
        self.g.end(api_request_id="x")
        self.now += 10
        self.g.poll()
        self.post.assert_not_called()
        self.now += 10
        self.g.poll()
        self.post.assert_called_once()

    def test_unpaired_local_start_blocks_until_reload(self):
        self.g.begin(provider="llama.cpp")
        with self.assertLogs("vram-guard", level="WARNING"):
            self.twice(self.g)
        self.post.assert_not_called()
        self.assertIn("request", self.g.status())

    def test_do_not_unload_during_transition_or_on_changed_counters(self):
        with self.assertLogs("vram-guard", level="WARNING"):
            for value in ("busy", "invalid", "no resident", "loading"):
                self.router.inspect.return_value = self.reading(value)
                self.twice(self.g)
        for count in (10, 20, 30):
            self.router.inspect.return_value = self.reading("idle", "sample", 3333, (count,))
            self.g.poll()
            self.now += 10
        self.post.assert_not_called()

    def test_stop_and_new_request_cancel_at_last_boundary(self):
        for event in ("disable", "close", "request"):
            g = self.make()
            def intervene(prior, commit):
                if event == "close":
                    g.close()
                elif event == "disable":
                    g.set_enabled(False)
                else:
                    g.begin(provider="llama-cpp", api_request_id="turn")
                return commit(self.post)
            self.router.release.side_effect = intervene
            self.twice(g)
        self.post.assert_not_called()

    def test_editor_exit_during_recheck_cancels(self):
        def exit_editor(prior, commit):
            self.scan.return_value = ()
            return commit(self.post)
        self.router.release.side_effect = exit_editor
        self.twice(self.g)
        self.post.assert_not_called()

    def test_sensor_failure_does_not_kill_guard_or_leak_error(self):
        self.scan.side_effect = OSError("private marker")
        with self.assertLogs("vram-guard", level="WARNING") as logs:
            self.twice(self.g)
        self.assertNotIn("private marker", str(logs.output) + self.g.status())
        self.post.assert_not_called()
        self.scan.side_effect = None
        self.twice(self.g)
        self.post.assert_called_once()

    def test_doctor_is_read_only_even_while_off(self):
        g = self.make(enabled=False)
        self.assertIn("nvidia-smi", g.doctor())
        self.assertIn("idle", g.doctor())
        self.router.release.assert_not_called()

    def test_thread_lifecycle_and_off_during_blocked_probe(self):
        entered, resume = Event(), Event()
        def wait_for_sensor(*args, **kwargs):
            entered.set()
            resume.wait(2)
            return self.sample("amd-smi", 200, "OK")
        self.detector.sample.side_effect = wait_for_sensor
        self.g.start()
        try:
            self.assertTrue(entered.wait(2))
            self.g.start()
            self.g.set_enabled(False)
        finally:
            resume.set()
            self.g.close()
        self.assertEqual(self.detector.sample.call_count, 1)
        self.post.assert_not_called()
        self.assertIn("stopped", self.g.status())

    def test_do_not_act_on_stale_low_reading(self):
        self.scan.return_value = ()
        low = self.sample("rocm-smi", 200, "OK")
        high = self.sample("rocm-smi", 5000, "OK")
        self.detector.sample.side_effect = [low, low, high]
        self.twice(self.g)
        self.post.assert_not_called()

    def test_pressure_clears_if_sensor_is_lost_before_commit(self):
        self.scan.return_value = ()
        low = self.sample("amd-smi", 200, "OK")
        self.detector.sample.side_effect = [low, low, self.sample("process_only", None, "missing")]
        self.twice(self.g)
        self.post.assert_not_called()

    def test_notify_false_silences_normal_transitions(self):
        with self.assertNoLogs("vram-guard", level="INFO"):
            self.twice(self.make(notify=False))
        self.post.assert_called_once()

    def test_pending_does_not_claim_success_until_readback(self):
        self.post.return_value = "pending"
        self.twice(self.g)
        self.assertIn("last unload=pending", self.g.status())
        self.router.inspect.return_value = self.reading("no resident")
        self.g.poll()
        self.assertIn("last unload=confirmed no resident", self.g.status())
        self.post.assert_called_once()

    def test_unrelated_cloud_requests_do_not_pin_local_model(self):
        self.g.begin(provider="cloud", api_request_id="remote")
        self.twice(self.g)
        self.post.assert_called_once()
