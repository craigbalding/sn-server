"""Regression tests for the static dependency screen. No registry or Yarn required."""
from datetime import datetime, timedelta, timezone
import hashlib
from importlib.util import module_from_spec, spec_from_file_location
from io import BytesIO
import json
from pathlib import Path
import unittest
from unittest.mock import patch
from zipfile import ZipFile, ZipInfo

import yaml


spec = spec_from_file_location("policy", Path(__file__).with_name("review-dependencies.py"))
policy = module_from_spec(spec)
spec.loader.exec_module(policy)
NOW = datetime(2026, 12, 4, tzinfo=timezone.utc)


class DependencyReview(unittest.TestCase):
    def setUp(self):
        self.blobs = {}
        mock = patch.object(policy, "blob", self.blobs.__getitem__)
        mock.start()
        self.addCleanup(mock.stop)
        policy.package.cache_clear()

    def store(self, data):
        oid = hashlib.sha256(data).hexdigest()
        self.blobs[oid] = data
        return oid

    def snapshot(self, version="1.0.0", scripts=None, helper=None, native=False, payload=b"ok"):
        files = {}
        lock = {"__metadata": {"version": 8}}
        workspace = {"version": "0.0.0", "resolution": "app@workspace:.", "dependencies": {"pkg": "npm:*"}}
        lock["app@workspace:."] = workspace
        for name, ver in [("pkg", version)] + ([("helper", helper)] if helper else []):
            root = f"node_modules/{name}/"
            manifest = {"name": name, "version": ver, "scripts": (scripts or {}) if name == "pkg" else {}}
            archive = BytesIO()
            with ZipFile(archive, "w") as z:
                z.writestr(ZipInfo(root + "package.json"), json.dumps(manifest))
                z.writestr(ZipInfo(root + "install.js"), payload)
                if native and name == "pkg":
                    z.writestr(ZipInfo(root + "binary"), b"\x7fELF...")
            data = archive.getvalue()
            files[f".yarn/cache/{name}-{ver}.zip"] = self.store(data)
            entry = {"version": ver, "resolution": f"{name}@npm:{ver}", "checksum": hashlib.sha512(data).hexdigest()}
            if name == "pkg" and helper:
                entry["dependencies"] = {"helper": "npm:*"}
            lock[name + "@npm:*"] = entry
        files["yarn.lock"] = self.store(yaml.safe_dump(lock).encode())
        return files

    def screen(self, before, after, age=7):
        return policy.inspect(before, after, lambda *_: NOW - timedelta(days=age), now=NOW)

    def test_patch_and_exact_cooldown_boundary(self):
        before, after = self.snapshot(), self.snapshot("1.0.1")
        self.assertEqual(self.screen(before, after), (set(), set()))
        reasons, young = self.screen(before, after, 6)
        self.assertFalse(reasons)
        self.assertTrue(young)

    def test_major(self):
        reasons, _ = self.screen(self.snapshot(), self.snapshot("2.0.0"))
        self.assertTrue(any("Major" in r for r in reasons))

    def test_hook_added_removed_and_implementation_changed(self):
        hooks = {"postinstall": "node install.js"}
        hooked = self.snapshot(scripts=hooks)
        for before, after in [(self.snapshot(), hooked), (hooked, self.snapshot()),
                              (hooked, self.snapshot("1.0.1", scripts=hooks, payload=b"changed"))]:
            self.assertTrue(any("postinstall" in r for r in self.screen(before, after)[0]))

    def test_hook_helper_and_native_payload(self):
        hooks = {"install": "node install.js"}
        before = self.snapshot(scripts=hooks, helper="1.0.0")
        after = self.snapshot(scripts=hooks, helper="1.0.1")
        self.assertTrue(any("helper" in r and "install hook" in r for r in self.screen(before, after)[0]))
        before, after = self.snapshot(native=True), self.snapshot("1.0.1", native=True)
        self.assertTrue(any("native" in r for r in self.screen(before, after)[0]))

    def test_missing_archive_or_registry_data(self):
        before, after = self.snapshot(), self.snapshot("1.0.1")
        def unavailable(*_):
            raise OSError("offline")
        self.assertTrue(any("unavailable" in r for r in policy.inspect(before, after, unavailable, NOW)[0]))
        del after[".yarn/cache/pkg-1.0.1.zip"]
        self.assertTrue(any("archive" in r for r in self.screen(before, after)[0]))


if __name__ == "__main__":
    unittest.main()
