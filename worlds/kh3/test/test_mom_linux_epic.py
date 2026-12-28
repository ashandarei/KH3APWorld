"""Native Epic on Linux, including a real detached process on Linux test hosts."""
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from ..client_support import mom_installation as installer
from ..client_support import mom_linux, mom_linux_epic as epic, mom_linux_setup as setup
from ..platform_support import epic_preview, game_launch


class NativeEpicTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.game = self.home / "Games/Nested MoM"
        self.heroic = self.home / "Heroic/MoM"
        for root in (self.game, self.heroic):
            root.mkdir(parents=True)
            (root / installer.MOM_EXE).touch()
            (root / "GameAssembly.dll").touch()
        self.index = self.home / "epic/installations.jsonl"
        self.reg = self.index.parent / "compat/compatdata/MoM/pfx/user.reg"
        self.reg.parent.mkdir(parents=True)
        self.original = b'WINE REGISTRY Version 2\n[Other]\n"version"="builtin"\n'
        self.reg.write_bytes(self.original)
        self.record = dict(installationId="a", complete=True, platform="Windows", namespace="games",
                           itemId="one", artifactId="MoM", dir=str(self.game.parent),
                           launchExecutable="Nested MoM\\" + installer.MOM_EXE)
        self.index.write_text(json.dumps(self.record) + "\n", encoding="utf8")
        self.config = self.home / "config"
        db = self.config / "legendary/installed.json"
        db.parent.mkdir(parents=True)
        db.write_text(json.dumps({"h": {"install_path": str(self.heroic)}}))
        self.kh3 = self.home / "KH3"
        win64 = self.kh3 / "Binaries/Win64"
        win64.mkdir(parents=True)
        (win64 / "KINGDOM HEARTS III.exe").touch()
        for mock in (patch.object(epic_preview, "linux_preview_index", return_value=self.index),
                     patch.object(Path, "home", return_value=self.home),
                     patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.config)}, clear=True)):
            mock.start()
            self.addCleanup(mock.stop)

    def test_detect_prefers_epic_but_keeps_browsed_heroic(self):
        rows = setup.discover()
        self.assertEqual([Path(r["game_dir"]) for r in rows], [self.game.resolve(), self.heroic.resolve()])
        self.assertEqual(rows[0]["uri"], "com.epicgames.launcher://apps/games%3Aone%3AMoM?action=launch&silent=true")
        self.assertIn("heroic", rows[1])
        with patch.object(installer, "os", wraps=os) as platform:
            platform.name = "posix"
            self.assertEqual(installer.discover_installs()[0][0], self.game.resolve())
            self.assertEqual(len(installer.discover_installs()), 1)
        with self.index.open("a") as stream:
            stream.write(json.dumps(dict(self.record, complete=False)) + "\n")
        self.assertEqual([r["game_dir"] for r in setup.discover()], [str(self.heroic.resolve())])

    def test_incomplete_prefix_rejected_before_install(self):
        self.reg.unlink()
        with patch.object(installer, "install") as install, self.assertRaisesRegex(RuntimeError, "once through"):
            setup.setup(self.game, self.kh3)
        install.assert_not_called()
        self.assertFalse(setup.settings_path().exists())

    def test_removed_registration_never_dispatches_a_stale_uri(self):
        row = setup.discover()[0]
        self.index.write_text("")
        with patch.object(game_launch, "_open_launch_uri") as launch, self.assertRaisesRegex(RuntimeError, "changed"):
            epic.launch_and_track(self.game, row, None)
        launch.assert_not_called()

    def test_timeout_closes_pending_request_and_wrong_install_is_not_adopted(self):
        row = setup.discover()[0]
        with patch.object(game_launch, "_open_launch_uri", return_value=True), \
                patch.object(epic, "_running_pid", return_value=None), self.assertRaisesRegex(RuntimeError, "timeout"):
            epic.launch_and_track(self.game, row, None, timeout=0)
        with patch.object(game_launch, "_open_launch_uri") as launch, \
                patch.object(epic, "_running_pid", return_value=123), self.assertRaisesRegex(RuntimeError, "Close Melody"):
            epic.launch_and_track(self.game, row, None)
        launch.assert_not_called()
        with patch.object(game_launch, "_open_launch_uri", return_value=True), \
                patch.object(epic, "_running_pid", side_effect=[None, 123]), \
                patch.object(epic, "_pidfd", return_value=42), patch.object(epic, "_matches_game", return_value=False), \
                patch.object(epic.os, "close") as close, self.assertRaisesRegex(RuntimeError, "different"):
            epic.launch_and_track(self.game, row, None)
        close.assert_called_once_with(42)

    def test_console_changes_only_the_console_section_and_keeps_comments(self):
        config = (b"[console]\r\nhide_console = false # prefs\r\nhide_warnings = true\r\n"
                  b"[other]\r\nhide_console = false\r\n")
        hidden = epic._console_setting(config, hide=True)
        self.assertEqual(hidden, config.replace(b"false #", b"true #"))
        self.assertEqual(epic._console_setting(hidden, hide=False), config)
        self.assertEqual(epic._console_setting(hidden, hide=True), hidden)
        self.assertIn(b"hide_console = true", epic._console_setting(b"[console]\n", hide=True))

    def test_conflicting_override_prevents_partial_install(self):
        self.reg.write_text(epic.SECTION + '\n"version"="builtin"\n')
        with patch.object(installer, "install") as install, self.assertRaisesRegex(RuntimeError, "conflicts"):
            setup.setup(self.game, self.kh3)
        install.assert_not_called()

    @unittest.skipUnless(sys.platform == "linux", "Native Linux required")
    def test_install_repair_uninstall_only_owns_mom_override(self):
        payload = ({installer.MOD_PATH: b"test"}, {"version": "test"})
        with patch.object(installer, "download_mod", return_value=payload), \
                patch.object(installer, "loader_files", return_value={"version.dll": b"test"}), \
                patch.object(game_launch, "_open_launch_uri") as open_uri, \
                patch.object(setup, "resolve_launch") as legendary:
            for _ in range(2):
                setup.setup(self.game, self.kh3)
            open_uri.assert_not_called()
            legendary.assert_not_called()
        self.assertEqual(self.reg.read_text().count(epic.VALUE), 1)
        self.assertIn(epic.SECTION, self.reg.read_text())
        self.assertEqual(mom_linux.configuration()[0], self.game)
        config = self.game / "UserData/Loader.cfg"
        self.assertEqual(config.read_bytes(), b"[console]\nhide_console = true\n")
        with self.reg.open("a") as stream:
            stream.write('"another"="untouched"\n')
        installer.uninstall(self.game)
        self.assertFalse(config.exists())
        self.assertNotIn(epic.VALUE, self.reg.read_text())
        self.assertIn('"another"="untouched"', self.reg.read_text())
        self.assertTrue(self.reg.read_bytes().startswith(self.original))

    @unittest.skipUnless(sys.platform == "linux", "Native Linux required")
    def test_detached_game_owns_connection_through_exit_without_python_pidfd(self):
        row = setup.discover()[0]
        token = "b" * 32
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            listener.settimeout(5)
            port = listener.getsockname()[1]
            probe = self.home / "activity.json"
            probe.write_text(json.dumps(dict(port=port, token=token)))
            recipe = dict(row, schema=1, token=token, port=port, probe_config=str(probe))
            setup.settings_path().parent.mkdir(parents=True)
            setup.settings_path().write_text(json.dumps(recipe))
            accepted = []

            def greet():
                server, _ = listener.accept()
                accepted.append(server)
                server.sendall(f"KH3AP_MOM_V1 {token}\n".encode())

            def dispatch(uri, **kwargs):
                self.assertEqual(uri, row["uri"])
                # A benign child with Wine-shaped argv[0]. The launcher returns immediately.
                process = subprocess.Popen([str(self.game / installer.MOM_EXE), "-c", "import sys; sys.stdin.read()"],
                                           executable=sys.executable, stdin=subprocess.PIPE, start_new_session=True)
                self.addCleanup(process.wait, 5)
                self.addCleanup(process.stdin.close)
                self.child = process
                return True

            server_thread = threading.Thread(target=greet)
            server_thread.start()
            with patch.object(game_launch, "_open_launch_uri", side_effect=dispatch), \
                    patch.object(epic, "os", wraps=os) as linux_os:
                del linux_os.pidfd_open
                mom_linux.launch()
            server_thread.join(5)
            with accepted[0] as connection:
                with self.assertRaisesRegex(RuntimeError, "Close"):
                    mom_linux.require_closed()
                connection.settimeout(0.1)
                with self.assertRaises(socket.timeout):
                    connection.recv(1)
                self.child.stdin.close()
                connection.settimeout(5)
                self.assertEqual(connection.recv(1), b"")
            for thread in threading.enumerate():
                if thread.name == "KH3MoMLinuxLifetime":
                    thread.join(5)
            mom_linux.require_closed()
