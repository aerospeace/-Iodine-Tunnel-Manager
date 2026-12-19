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


class BackendTests(unittest.TestCase):
    @mock.patch("iodine_gui.subprocess.run")
    def test_backend_passes_paths_as_arguments_and_reports_errors(self, run):
        run.return_value = subprocess.CompletedProcess([], 1, "", "specific failure")
        with self.assertRaisesRegex(RuntimeError, "specific failure"):
            gui.backend("Connect", Path(r"C:\path with spaces"), Path(r"C:\another path\config.env"))
        command = run.call_args.args[0]
        self.assertIn(str(Path(r"C:\path with spaces")), command)
        self.assertIn(str(Path(r"C:\another path\config.env")), command)
        self.assertNotIn(VALID["TUNNEL_PASSWORD"], command)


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


if __name__ == "__main__":
    unittest.main()
