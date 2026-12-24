"""Exercise project removal against isolated directories and a stand-in for system Trash."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import duet_projects as dp
import duet_server
from duet_core.projects import store
from duet_testutil import http_req


class ProjectActionsTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name).resolve()
        env = patch.dict(os.environ, DUET_HOME=str(self.base / "home"))
        env.start()
        self.addCleanup(env.stop)
        self.root = self.base / "projects"
        self.wd = self.root / "group" / "已有 project"
        self.wd.mkdir(parents=True)
        self.source = self.wd / "main.py"
        self.source.write_text("uncommitted")
        dp.save_settings({"roots": [str(self.root)]})
        self.pid = dp.register_project(self.wd)["id"]
        self.manager = duet_server.ProjectManager()
        self.trash = self.base / "fixture-trash"

        def move(path):
            self.assertEqual(path, self.wd)
            path.rename(self.trash)

        mock = patch.object(store, "_move_to_trash", side_effect=move)
        self.move = mock.start()
        self.addCleanup(mock.stop)

    def start_api(self):
        self.srv = duet_server.create_server(None, port=0)
        self.manager = self.srv.manager
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.manager.shutdown_all)
        self.addCleanup(self.srv.shutdown)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        status, _, raw = http_req(self.srv.actual_port, "GET", "/api/projects", token=self.srv.token)
        self.assertEqual(status, 200)
        self.entry = json.loads(raw)["projects"][0]

    def delete(self, body=None):
        status, _, raw = http_req(self.srv.actual_port, "DELETE", "/api/projects/" + self.pid,
                                  token=self.srv.token, body=body)
        return status, json.loads(raw)

    def test_default_keeps_everything(self):
        self.start_api()
        for body in (None, {}, {"delete_files": False, "directory_id": self.entry["directory_id"]}):
            dp.register_project(self.wd)
            status, result = self.delete(body)
            self.assertEqual(status, 200)
            self.assertFalse(result["trashed"])
            self.assertEqual(dp.load_projects(), [])
            self.assertEqual(self.source.read_text(), "uncommitted")
        self.move.assert_not_called()

    def test_explicit_opt_in_with_directory_identity(self):
        self.start_api()
        identity = self.entry["directory_id"]
        for flag in ("true", 1, None):
            self.assertEqual(self.delete({"delete_files": flag, "directory_id": identity})[0], 400)
        self.assertEqual(self.delete({"delete_files": True})[0], 400)
        self.assertEqual(self.delete({"delete_files": True, "directory_id": "wrong"})[0], 409)
        self.move.assert_not_called()
        self.assertEqual(dp.load_projects()[0]["id"], self.pid)
        status, result = self.delete({"delete_files": True, "directory_id": identity, "path": str(self.root)})
        self.assertEqual(status, 200)
        self.assertTrue(result["trashed"])
        self.move.assert_called_once_with(self.wd)
        self.assertFalse(self.wd.exists())
        self.assertEqual((self.trash / self.source.name).read_text(), "uncommitted")
        self.assertEqual(dp.load_projects(), [])
        self.assertEqual(self.delete()[0], 404)

    def test_changed_directory_and_link_do_not_match_confirmation(self):
        identity = dp.project_directory_id(self.wd)
        moved = self.wd.rename(self.root / "original")
        self.wd.mkdir()
        with self.assertRaises(dp.StoreError):
            self.manager.remove(self.pid, directory_id=identity)
        self.wd.rmdir()
        self.wd.symlink_to(moved)
        with self.assertRaises(dp.StoreError):
            self.manager.remove(self.pid, directory_id=identity)
        self.assertTrue(dp.load_projects())
        self.move.assert_not_called()

    def test_picker_resolves_nested_directories_and_excludes_outside_links(self):
        (self.root / "group" / "outside").symlink_to(self.base)
        choices = dp.list_dirs(str(self.root), "group")
        self.assertEqual([item["path"] for item in choices["dirs"]], [str(self.wd)])
        self.assertFalse(choices["unavailable"])
        self.assertTrue(dp.list_dirs(str(self.root), "removed")["unavailable"])

    def test_retired_controller_cannot_recreate_moved_directory(self):
        ctl = self.manager.get(self.pid)
        self.manager.remove(self.pid, directory_id=dp.project_directory_id(self.wd))
        with self.assertRaises(dp.StoreError):
            ctl.planner.generate({})
        with self.assertRaises(duet_server.ApiError):
            ctl.start_run({"plan": "PLAN.md"})
        self.assertFalse(self.wd.exists())

    def test_protected_folders_and_descendant_projects(self):
        for path in (self.root, self.base / "home"):
            entry = dp.register_project(path, allow_outside_roots=True)
            with self.assertRaises(dp.StoreError) as raised:
                self.manager.remove(entry["id"], directory_id=dp.project_directory_id(path))
            self.assertEqual(raised.exception.status, 403)
        nested = self.wd / "another project"
        nested.mkdir()
        dp.register_project(nested)
        with self.assertRaises(dp.StoreError):
            self.manager.remove(self.pid, directory_id=dp.project_directory_id(self.wd))
        self.manager.remove(self.pid)
        self.assertTrue(nested.is_dir())
        self.move.assert_not_called()

    def test_busy_or_trash_failure_keeps_registration(self):
        identity = dp.project_directory_id(self.wd)
        lock = self.wd / ".duet" / "run.lock"
        lock.parent.mkdir()
        lock.write_text(json.dumps({"pid": os.getpid()}))
        with self.assertRaises(dp.StoreError):
            self.manager.remove(self.pid, directory_id=identity)
        lock.unlink()
        ctl = self.manager.get(self.pid)
        with ctl.planner.lock, self.assertRaises(duet_server.ApiError):
            self.manager.remove(self.pid, directory_id=identity)
        with patch.object(ctl, "_check_thread", threading.current_thread()), self.assertRaises(duet_server.ApiError):
            self.manager.remove(self.pid)
        self.move.assert_not_called()
        self.move.side_effect = dp.StoreError(409, "failed")
        with self.assertRaises(dp.StoreError):
            self.manager.remove(self.pid, directory_id=identity)
        self.assertEqual(dp.load_projects()[0]["path"], str(self.wd))
        self.assertTrue(self.source.is_file())
        self.assertIs(self.manager.get(self.pid), ctl)


class NativeTrashTest(unittest.TestCase):
    def test_native_command_failure_has_no_permanent_fallback(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "工程 with spaces"
            path.mkdir()
            with patch.object(store.sys, "platform", "darwin"), patch.object(
                subprocess, "run", side_effect=subprocess.CalledProcessError(1, "trash")
            ) as run, self.assertRaises(dp.StoreError):
                store._move_to_trash(path)
            self.assertEqual(run.call_args.args[0], ["/usr/bin/trash", str(path)])
            self.assertTrue(path.is_dir())
