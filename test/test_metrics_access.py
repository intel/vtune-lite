# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: MIT

from contextlib import redirect_stderr
import io
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit
from urllib.request import url2pathname

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from vtune_lite_tools import metrics_access as access


class PrivatePagesTest(unittest.TestCase):
    def setUp(self):
        # CI checkouts may have a shared writable ancestor (for example /__w).
        # Create the mock home outside the checkout, under the system temp root.
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name).resolve()
        mock_home = patch.object(Path, "home", return_value=self.home)
        mock_home.start()
        self.addCleanup(mock_home.stop)
        self.route = f"/{access.new_key()}/trace.pftrace"

    def test_trace_only_launch_and_cleanup(self):
        output = io.StringIO()
        with patch.object(access.webbrowser, "open_new_tab") as browser, redirect_stderr(output):
            with access.open_trace_page(self.route):
                uri = browser.call_args.args[0]
                path = Path(url2pathname(urlsplit(uri).path))
                self.assertEqual(path.parent.parent, self.home)
                self.assertFalse(path.parent.name.startswith("."))
                self.assertIn(self.route, path.read_text(encoding="utf-8"))
                self.assertEqual(urlsplit(uri).scheme, "file")
                self.assertIn(uri, output.getvalue())
                self.assertNotIn(self.route.split("/")[1], uri + output.getvalue())
            self.assertFalse(path.parent.exists())

    def test_invalid_key_or_route_never_launches(self):
        with patch.object(access.webbrowser, "open_new_tab") as browser:
            with self.assertRaises(ValueError), access.open_trace_page(self.route + "?more"):
                self.fail("invalid trace route accepted")
            browser.assert_not_called()
        self.assertEqual(list(self.home.iterdir()), [])

    def test_browser_launch_failure_leaves_printed_fallback_alive(self):
        output = io.StringIO()
        with patch.object(access.webbrowser, "open_new_tab", side_effect=OSError), redirect_stderr(output):
            with access.open_trace_page(self.route):
                uri = output.getvalue().strip().split("open ")[-1]
                self.assertTrue(Path(url2pathname(urlsplit(uri).path)).is_file())
            self.assertEqual(list(self.home.iterdir()), [])

    @unittest.skipUnless(os.name == "posix", "POSIX mode bits")
    def test_modes_independent_of_umask(self):
        with patch.object(access.webbrowser, "open_new_tab"), redirect_stderr(io.StringIO()):
            for mask in (0, 0o277, 0o777):
                with self.subTest(mask=oct(mask)):
                    original = os.umask(mask)
                    try:
                        with access.open_trace_page(self.route):
                            directory, = self.home.iterdir()
                            self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o700)
                            page = directory / "start.html"
                            self.assertEqual(stat.S_IMODE(page.stat().st_mode), 0o600)
                            self.assertIn(self.route, page.read_text(encoding="utf-8"))
                    finally:
                        os.umask(original)

    def test_parent_owns_directory_and_existing_page_is_never_overwritten(self):
        with patch.object(access.webbrowser, "open_new_tab"), access.private_directory() as directory, redirect_stderr(io.StringIO()):
            with access.open_trace_page(self.route, directory=directory):
                pass
            with self.assertRaises(FileExistsError), access.open_trace_page(self.route, directory=directory):
                self.fail("overwrote a pre-existing page")
            self.assertIn(self.route, (directory / "start.html").read_text(encoding="utf-8"))
        self.assertFalse(directory.exists())

    @unittest.skipUnless(os.name == "posix", "POSIX mode bits")
    def test_insecure_supplied_directory_is_not_adopted_or_repaired(self):
        with access.private_directory() as directory:
            directory.chmod(0o755)
            with self.assertRaises(PermissionError), access.open_trace_page(self.route, directory=directory):
                self.fail("used insecure directory")
            self.assertEqual(list(directory.iterdir()), [])
            self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o755)

    @unittest.skipUnless(os.name == "posix", "POSIX temp fallback")
    def test_unavailable_home_preserves_private_temp_fallback(self):
        with patch.object(access.webbrowser, "open_new_tab"), patch.object(Path, "home", return_value=self.home / "missing"), \
                patch.object(tempfile, "gettempdir", return_value=str(self.home)), redirect_stderr(io.StringIO()):
            with access.private_directory() as directory:
                self.assertEqual(directory.parent, self.home)
                with access.open_trace_page(self.route, directory=directory):
                    self.assertTrue((directory / "start.html").exists())

    @unittest.skipUnless(os.name == "posix", "POSIX shared workspace")
    def test_shared_checkout_is_not_used_for_private_pages(self):
        workspace = self.home / "shared"
        workspace.mkdir()
        workspace.chmod(0o777)
        checkout = workspace / "checkout"
        checkout.mkdir()
        with patch.object(Path, "home", return_value=checkout), \
                patch.object(tempfile, "gettempdir", return_value=str(self.home)):
            with access.private_directory() as directory:
                self.assertEqual(directory.parent, self.home)
                self.assertEqual(list(checkout.iterdir()), [])

    @unittest.skipUnless(os.name == "nt", "Windows DACL")
    def test_windows_trace_file_does_not_inherit_public_access(self):
        with patch.object(access.webbrowser, "open_new_tab"), access.private_directory() as directory, redirect_stderr(io.StringIO()):
            with access.open_trace_page(self.route, directory=directory):
                shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
                script = """
                $ErrorActionPreference = 'Stop'
                $acl = Get-Acl -LiteralPath $env:VTL_TEST_PAGE
                $rules = $acl.GetAccessRules($true, $true, [System.Security.Principal.SecurityIdentifier])
                $allowed = @('S-1-3-4', 'S-1-5-18', 'S-1-5-32-544',
                             [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value)
                if (!$rules.Count) { exit 1 }
                foreach ($r in $rules) { if ($r.IdentityReference.Value -notin $allowed) { exit 1 } }
                """
                subprocess.run([shell, "-NoProfile", "-NonInteractive", "-Command", script], check=True,
                               env={**os.environ, "VTL_TEST_PAGE": str(directory / "start.html")})


if __name__ == "__main__":
    unittest.main()
