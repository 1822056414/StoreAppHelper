import json
import subprocess
import unittest

import core


class ShutdownTests(unittest.TestCase):
    def test_powershell_binds_flag_only_when_selected_using_fake_deployment(self):
        manifest = core.Manifest("Example.App", "2.0.0.0", "CN=Test", "x64", False, [], [])
        # These functions shadow the real Appx cmdlets. No app is installed or closed.
        stubs = r"""
$script:lookups = 0
function Get-AppxPackage {
    param([string]$Name)
    $script:lookups++
    if ($script:lookups -gt 1) {
        [pscustomobject]@{Name='Example.App';Publisher='CN=Test';Version='2.0.0.0';Status='Ok'}
    }
}
function Add-AppxPackage {
    [CmdletBinding()]
    param([string]$Path, [string[]]$DependencyPath, [switch]$ForceApplicationShutdown, [string]$StubPackageOption)
    Write-Output ('CAPTURE:' + (ConvertTo-Json -Compress -InputObject @{
        force=[bool]$ForceApplicationShutdown;path=$Path;dependencies=@($DependencyPath)
    }))
}
"""
        for enabled in (False, True):
            script = core.install_script("example.msix", ["dependency.appx"], manifest, {}, force_shutdown=enabled)
            self.assertEqual("$options.ForceApplicationShutdown = $true" in script, enabled)
            for forbidden in ("ForceTargetApplicationShutdown", "ForceUpdateFromAnyVersion", "AllowUnsigned", "Stop-Process", "taskkill"):
                self.assertNotIn(forbidden, script)
            result = subprocess.run(core.ps_command(stubs + script), capture_output=True, encoding="utf-8", errors="replace", creationflags=subprocess.CREATE_NO_WINDOW)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            captured = json.loads(next(line.removeprefix("CAPTURE:") for line in result.stdout.splitlines() if line.startswith("CAPTURE:")))
            self.assertIs(captured["force"], enabled)
            self.assertTrue(captured["path"].endswith("example.msix"))
            self.assertEqual(len(captured["dependencies"]), 1)
            self.assertIn("INSTALL_VERIFIED", result.stdout)

    def test_already_installed_never_calls_shutdown_deployment(self):
        manifest = core.Manifest("Example.App", "2.0.0.0", "CN=Test", "x64", False, [], [])
        stubs = r"""
function Get-AppxPackage {
    param([string]$Name)
    [pscustomobject]@{Name='Example.App';Publisher='CN=Test';Version='2.0.0.0';Status='Ok'}
}
function Add-AppxPackage { throw 'Unexpected deployment call' }
"""
        result = subprocess.run(core.ps_command(stubs + core.install_script("example.msix", [], manifest, {}, force_shutdown=True)), capture_output=True, encoding="utf-8", errors="replace", creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("ALREADY_INSTALLED", result.stdout)
        self.assertNotIn("Unexpected", result.stdout)

    def test_error_message_matches_requested_mode(self):
        normal = core.installation_hint("0x80073d02")
        forced = core.installation_hint("0x80073d02", force_shutdown=True)
        self.assertIn("勾选", normal)
        self.assertIn("已尝试强制关闭", forced)
        self.assertNotIn("勾选", forced)


if __name__ == "__main__":
    unittest.main(verbosity=2)
