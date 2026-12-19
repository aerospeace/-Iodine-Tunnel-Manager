import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

import iodine_gui as gui


VALID = {
    "TUNNEL_DOMAIN": "tunnel.example.org",
    "TUNNEL_SERVER": "192.0.2.1",
    "TUNNEL_PORT": "53",
    "TUNNEL_GATEWAY": "10.0.0.1",
    "DNS_SERVER": "1.1.1.1",
    "IODINE_EXE": r"C:\iodine\iodine.exe",
    "TUNNEL_PASSWORD": "password",
}


class ConfigurationTests(unittest.TestCase):
    def test_round_trip_unicode_and_equals(self):
        values = {**VALID, "TUNNEL_PASSWORD": "é=secret"}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.env"
            gui.write_config(path, values)
            self.assertEqual(gui.parse_config(path.read_text(encoding="utf-8-sig")), values)
            self.assertFalse(path.with_suffix(".env.tmp").exists())

    def test_invalid_configuration_is_not_silently_discarded(self):
        text = gui.serialize_config(VALID)
        for suffix in ("TUNNEL_PORT=53\n", "UNKNOWN=value\n", "not a setting\n"):
            with self.subTest(suffix=suffix), self.assertRaises(ValueError):
                gui.parse_config(text + suffix)
        with self.assertRaises(ValueError):
            gui.parse_config(text.replace("TUNNEL_PORT=53\n", ""))
        with self.assertRaises(ValueError):
            gui.serialize_config({**VALID, "TUNNEL_PASSWORD": "abc\nDNS_SERVER=8.8.8.8"})

    def test_connection_validation(self):
        gui.validate_config(VALID)
        cases = (
            {"TUNNEL_SERVER": "::1"},
            {"TUNNEL_DOMAIN": "invalid"},
            {"TUNNEL_PORT": "5353"},
            {"DNS_SERVER": VALID["TUNNEL_SERVER"]},
            {"TUNNEL_PASSWORD": ""},
            {"TUNNEL_PASSWORD": "é" * 17},
        )
        for changed in cases:
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                gui.validate_config({**VALID, **changed})

    def test_existing_default_iodine_path_migrates_to_bundled_client(self):
        with tempfile.TemporaryDirectory() as temporary:
            bundled = Path(temporary) / "iodine" / "iodine.exe"
            bundled.parent.mkdir()
            bundled.touch()
            with mock.patch.object(gui, "BUNDLED_IODINE", bundled):
                migrated = gui.prefer_bundled_iodine({**VALID, "IODINE_EXE": gui.LEGACY_IODINE})
                custom = gui.prefer_bundled_iodine({**VALID, "IODINE_EXE": r"C:\custom\iodine.exe"})
        self.assertEqual(migrated["IODINE_EXE"], str(bundled))
        self.assertEqual(custom["IODINE_EXE"], r"C:\custom\iodine.exe")

    def test_frozen_build_defaults_to_bundled_iodine_only_when_present(self):
        with tempfile.TemporaryDirectory() as temporary:
            bundled = Path(temporary) / "iodine" / "iodine.exe"
            bundled.parent.mkdir()
            with mock.patch.object(gui, "BUNDLED_IODINE", bundled), mock.patch.object(gui.sys, "frozen", True, create=True):
                self.assertEqual(gui.default_iodine_exe(), gui.LEGACY_IODINE)
                bundled.touch()
                self.assertEqual(gui.default_iodine_exe(), str(bundled))


class BackendTests(unittest.TestCase):
    @mock.patch("iodine_gui.subprocess.run")
    def test_backend_passes_paths_as_arguments_and_reports_errors(self, run):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary) / "path with spaces"
            directory.mkdir()
            config = directory / "another config.env"
            cancel = directory / ".iodine-cancel"

            def write_error(command, **kwargs):
                kwargs["stdout"].write("specific failure\n")
                return subprocess.CompletedProcess(command, 1)

            run.side_effect = write_error
            with self.assertRaisesRegex(RuntimeError, "specific failure"):
                gui.backend("Connect", directory, config, cancel)
            command = run.call_args.args[0]
            self.assertIn(str(directory), command)
            self.assertIn(str(config), command)
            self.assertIn(str(cancel), command)
            self.assertNotIn(VALID["TUNNEL_PASSWORD"], command)
            self.assertNotIn("capture_output", run.call_args.kwargs)
            self.assertEqual(run.call_args.kwargs["stderr"], subprocess.STDOUT)

            def write_success(command, **kwargs):
                kwargs["stdout"].write("Tunnel connected\n")
                return subprocess.CompletedProcess(command, 0)

            run.side_effect = write_success
            self.assertEqual(gui.backend("Connect", directory, config, cancel), "Tunnel connected")

    @mock.patch("iodine_gui.subprocess.run")
    def test_connection_timeout_attempts_backend_cleanup(self, run):
        run.side_effect = [
            subprocess.TimeoutExpired(["powershell"], 180),
            subprocess.CompletedProcess([], 0, "", ""),
        ]
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            with self.assertRaisesRegex(RuntimeError, "Cleanup was attempted"):
                gui.backend("Connect", directory, directory / "config.env", directory / ".iodine-cancel")
        self.assertEqual(run.call_count, 2)
        cleanup_command = run.call_args.args[0]
        self.assertEqual(cleanup_command[cleanup_command.index("-Action") + 1], "Disconnect")


class StatusTests(unittest.TestCase):
    def test_rates_use_elapsed_time_and_handle_counter_reset(self):
        self.assertIsNone(gui.traffic_rates(None, (10, 20), 1))
        self.assertEqual(gui.traffic_rates((100, 300), (1124, 400), 2), (512, 50))
        self.assertEqual(gui.traffic_rates((100, 300), (2, 4), 1), (0, 0))
        self.assertEqual(gui.format_bytes(1536), "1.5 KiB")

    @mock.patch("iodine_gui.time.monotonic", side_effect=[10, 12])
    def test_status_displays_addresses_totals_rates_and_clears_on_disconnect(self, _clock):
        app = gui.Application.__new__(gui.Application)
        app.status = mock.Mock()
        app.addresses = mock.Mock()
        app.traffic = mock.Mock()
        app.rate = mock.Mock()
        app.last_sample = None
        data = {"State": "Connected", "Local": "10.0.0.2", "Peer": "10.0.0.1", "Received": 1024, "Sent": 200}
        app.update_status(json.dumps(data))
        app.addresses.set.assert_called_with("Local: 10.0.0.2    Peer: 10.0.0.1")
        data.update(Received=3072, Sent=400)
        app.update_status(json.dumps(data))
        app.rate.set.assert_called_with("Download: 1.0 KiB/s    Upload: 100.0 B/s")
        app.update_status('{"State": "Cleanup required"}')
        self.assertIsNone(app.last_sample)
        app.addresses.set.assert_called_with("Local: —    Peer: —")

    def test_disconnect_requests_cancellation_during_connection(self):
        with tempfile.TemporaryDirectory() as directory:
            app = gui.Application.__new__(gui.Application)
            app.busy = True
            app.active_action = "Connect"
            app.cancel_path = Path(directory) / ".iodine-cancel"
            app.disconnect_button = mock.Mock()
            app.status = mock.Mock()
            app.cancel_requested = False
            app.disconnect()
            self.assertTrue(app.cancel_path.exists())
            app.disconnect_button.state.assert_called_with(["disabled"])
            app.status.set.assert_called_with("Stopping connection and cleaning up...")
            self.assertTrue(app.cancel_requested)

    def test_closing_during_connection_requests_clean_cancellation(self):
        app = gui.Application.__new__(gui.Application)
        app.busy = True
        app.active_action = "Connect"
        app.closing = False
        app.disconnect = mock.Mock()
        app.close()
        self.assertTrue(app.closing)
        app.disconnect.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
