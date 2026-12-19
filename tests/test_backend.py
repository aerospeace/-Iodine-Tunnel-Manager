import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parent.parent
POWERSHELL = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"

HARNESS = r"""
$source = [IO.File]::ReadAllText($env:TEST_SCRIPT)
$end = $source.LastIndexOf("`n`$principal =")
if ($end -lt 0) { throw 'Backend entry point not found.' }
. ([scriptblock]::Create($source.Substring(0, $end))) -RuntimeDirectory $env:TEST_DIRECTORY -ConfigPath $env:TEST_CONFIG -CancelPath $env:TEST_CANCEL -Action $(if ($env:TEST_ACTION -eq 'CancelCheck') { 'Status' } else { $env:TEST_ACTION })
if ($env:TEST_ACTION -eq 'CancelCheck') {
    $Action = 'Connect'
    [IO.File]::WriteAllText($env:TEST_CANCEL, '')
    try { Assert-NotCancelled } catch {
        if ($_.Exception.Message -like 'Connection cancelled*') { exit 0 }
        [Console]::Error.WriteLine($_.Exception.Message)
        exit 1
    }
    throw 'Cancellation request was ignored.'
}
function Get-Process { [CmdletBinding()]param($Id) [pscustomobject]@{ StartTime = [datetime]::new(638000000000000000, [DateTimeKind]::Utc); Path = 'C:\iodine.exe' } }
function Get-MatchingAdapter { param($Index, $Guid) [pscustomobject]@{ Name = 'DNS Tunnel' } }
function Get-NetIPAddress { [CmdletBinding()]param($InterfaceIndex, $AddressFamily) [pscustomobject]@{ IPAddress = '10.0.0.2' } }
function Get-NetAdapterStatistics { [CmdletBinding()]param($Name, [switch]$IncludeHidden) [pscustomobject]@{ ReceivedBytes = 2048; SentBytes = 512 } }
try { Invoke-Toggle } catch { [Console]::Error.WriteLine($_.Exception.Message); exit 1 }
"""


@unittest.skipUnless(os.name == "nt" and POWERSHELL.exists(), "Windows PowerShell is required")
class BackendIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)

    def run_backend(self, action):
        env = os.environ.copy()
        env.update(TEST_SCRIPT=str(ROOT / "toggle-iodine.ps1"), TEST_DIRECTORY=str(self.directory),
                   TEST_CONFIG=str(self.directory / "config.env"), TEST_CANCEL=str(self.directory / ".iodine-cancel"),
                   TEST_ACTION=action)
        return subprocess.run([str(POWERSHELL), "-NoProfile", "-NonInteractive", "-Command", HARNESS],
                              env=env, capture_output=True, text=True, timeout=30)

    def write_state(self, **changes):
        state = {
            "Version": 1, "Pid": 1234, "StartTicks": 638000000000000000,
            "Executable": r"C:\iodine.exe", "AdapterIndex": 10, "AdapterGuid": "guid",
            "Gateway": "10.0.0.1", "Connected": True, "Routes": [],
        }
        state.update(changes)
        (self.directory / ".iodine-state.json").write_text(json.dumps(state), encoding="utf-8")

    def test_disconnected_and_noop_disconnect_do_not_need_config(self):
        status = self.run_backend("Status")
        self.assertEqual(status.returncode, 0, status.stderr)
        self.assertEqual(json.loads(status.stdout)["State"], "Disconnected")
        self.assertEqual(self.run_backend("Disconnect").returncode, 0)

    def test_connected_and_incomplete_state(self):
        self.write_state()
        status = self.run_backend("Status")
        self.assertEqual(status.returncode, 0, status.stderr)
        self.assertEqual(json.loads(status.stdout), {
            "State": "Connected", "Peer": "10.0.0.1", "Local": "10.0.0.2",
            "Received": 2048, "Sent": 512,
        })
        self.write_state(Connected=False)
        self.assertEqual(json.loads(self.run_backend("Status").stdout)["State"], "Cleanup required")

    def test_connect_does_not_replace_existing_session(self):
        self.write_state()
        result = self.run_backend("Connect")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("already exists", result.stderr)
        self.assertTrue((self.directory / ".iodine-state.json").exists())

    def test_unknown_state_version_is_reported(self):
        self.write_state(Version=2)
        result = self.run_backend("Status")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Unrecognized state file", result.stderr)

    def test_connect_checks_for_cancellation(self):
        result = self.run_backend("CancelCheck")
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
