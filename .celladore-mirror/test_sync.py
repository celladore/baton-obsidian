"""Tests use disposable local Git repositories, no network or credentials."""
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

import sync


class MirrorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="baton-mirror-test-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.canonical = self.root / "canonical"
        self.derived = self.root / "derived"
        for repo in (self.canonical, self.derived):
            repo.mkdir()
            sync.git(repo, "init", "--quiet", "--initial-branch=main")
            sync.git(repo, "config", "user.name", "Synthetic fixture")
            sync.git(repo, "config", "user.email", "fixture@example.invalid")
            sync.git(repo, "config", "core.autocrlf", "false")
            sync.git(repo, "config", "commit.gpgsign", "false")
        self.source = self.canonical / sync.SUBTREE
        self.source.mkdir(parents=True)
        self.manifest("1.0.0")
        (self.source / "LICENSE").write_bytes(b"synthetic license\n")
        (self.source / "README.md").write_bytes(b"offline preview\n")
        (self.source / "icon.bin").write_bytes(b"\x00old\xff")
        (self.source / "old.txt").write_bytes(b"remove this file\n")
        self.baseline = self.release("baton-v1.0.0-preview", "1.0.0")
        self.license_blob = sync.git_text(self.canonical, "rev-parse", f"HEAD:{sync.SUBTREE}/LICENSE")
        shutil.copytree(self.source, self.derived, dirs_exist_ok=True)
        metadata = self.derived / sync.META
        metadata.mkdir()
        self.provenance = {
            "canonical": sync.CANONICAL, "host": sync.HOST, "subtree": sync.SUBTREE,
            "release_tag": self.baseline[0], "commit": self.baseline[1],
            "tree": self.baseline[2], "version": self.baseline[3],
            "license_blob": self.license_blob,
        }
        (self.derived / sync.PROVENANCE).write_bytes(sync.encode_provenance(self.provenance))
        (metadata / "SYNC.md").write_bytes(b"preserve this repo-local metadata\n")
        self.commit(self.derived, "baseline")
        self.manifest("1.0.1")
        (self.source / "icon.bin").write_bytes(b"\x00new\xff\xfe")
        (self.source / "old.txt").unlink()
        (self.source / "new.txt").write_bytes(b"new file\n")
        self.target = self.release("baton-v1.0.1-preview", "1.0.1")
        self.release_calls = []

    def manifest(self, version):
        (self.source / sync.MANIFEST).write_bytes(
            (json.dumps({sync.ID_FIELD: sync.PLUGIN_ID, "version": version}) + "\n").encode())

    def commit(self, repo, message):
        sync.git(repo, "add", "-A")
        sync.git(repo, "commit", "--quiet", "-m", message)

    def release(self, tag, version):
        self.commit(self.canonical, tag)
        sync.git(self.canonical, "tag", tag)
        commit = sync.git_text(self.canonical, "rev-parse", "HEAD")
        tree = sync.git_text(self.canonical, "rev-parse", f"HEAD:{sync.SUBTREE}")
        return tag, commit, tree, version

    def lookup(self, tag):
        self.release_calls.append(tag)

    def prepare(self, target=None, lookup=None):
        return sync.prepare(self.derived, target, remote=str(self.canonical),
                            release_lookup=lookup or self.lookup)

    def test_pinned_source_is_clean(self):
        self.assertIsNone(self.prepare())
        self.assertEqual(self.release_calls, [self.baseline[0]])
        self.assertEqual(sync.git(self.derived, "status", "--porcelain"), b"")

    def test_patch_is_deterministic_source_only_and_exact(self):
        patch = self.prepare(self.target)
        self.assertIsNotNone(patch)
        self.assertEqual(patch, self.prepare(self.target))
        self.assertIn(b"GIT binary patch", patch)
        self.assertNotIn(b"SYNC.md", patch)
        self.assertEqual(sync.git(self.derived, "status", "--porcelain"), b"")
        path = self.root / "update.patch"
        path.write_bytes(patch)
        sync.git(self.derived, "apply", "--check", "--index", str(path))
        sync.git(self.derived, "apply", "--index", str(path))
        self.assertEqual((self.derived / sync.META / "SYNC.md").read_bytes(),
                         b"preserve this repo-local metadata\n")
        sync.git(self.derived, "commit", "--quiet", "-m", "reviewed update")
        self.assertEqual(sync.entries(self.derived, "HEAD", source=False),
                         sync.entries(self.canonical, self.target[2], source=True))
        self.assertEqual(sync.load_provenance(self.derived)["tree"], self.target[2])
        self.assertIsNone(self.prepare())

    def test_forced_git_color_does_not_break_review_patch(self):
        clean = self.prepare(self.target)
        settings = {
            "GIT_CONFIG_COUNT": "2",
            "GIT_CONFIG_KEY_0": "color.ui", "GIT_CONFIG_VALUE_0": "always",
            "GIT_CONFIG_KEY_1": "color.diff", "GIT_CONFIG_VALUE_1": "always",
        }
        with patch.dict(os.environ, settings):
            colored = self.prepare(self.target)
        self.assertNotIn(b"\x1b[", colored)
        self.assertEqual(clean, colored)
        path = self.root / "forced-color.patch"
        path.write_bytes(colored)
        sync.git(self.derived, "apply", "--check", "--index", str(path))

    def test_wrong_commit_tree_and_version_fail(self):
        t, c, tree, v = self.target
        for target in ((t, "0" * 40, tree, v), (t, c, "0" * 40, v), (t, c, tree, "1.0.9")):
            with self.subTest(target=target), self.assertRaises(sync.SyncError):
                self.prepare(target)

    def test_main_or_unrelated_tag_is_not_authority(self):
        _, c, tree, v = self.target
        for tag in ("main", "other-v1.0.1", "../main"):
            with self.subTest(tag=tag), self.assertRaises(sync.SyncError):
                self.prepare((tag, c, tree, v))

    def test_committed_drift_detected(self):
        (self.derived / "README.md").write_bytes(b"unauthorized source drift\n")
        self.commit(self.derived, "drift")
        with self.assertRaisesRegex(sync.SyncError, "drifted"):
            self.prepare(self.target)

    def test_dirty_worktree_refused(self):
        (self.derived / "unknown.txt").write_bytes(b"untracked\n")
        with self.assertRaisesRegex(sync.SyncError, "clean"):
            self.prepare(self.target)

    def test_unrelated_release_with_same_provider_tree_no_patch(self):
        # Canonical changes outside the fixed provider subtree are not mirrored.
        (self.canonical / "UNRELATED.md").write_bytes(b"outside provider\n")
        target = self.release("baton-v1.0.2-preview", "1.0.1")
        p = self.prepare(self.target)
        path = self.root / "update.patch"
        path.write_bytes(p)
        sync.git(self.derived, "apply", "--index", str(path))
        sync.git(self.derived, "commit", "--quiet", "-m", "reviewed update")
        self.assertEqual(target[2], self.target[2])
        self.assertIsNone(self.prepare(target))
        self.assertEqual(sync.load_provenance(self.derived)["commit"], self.target[1])

    def test_source_change_without_new_manifest_version_fails(self):
        (self.source / "README.md").write_bytes(b"changed source without version bump\n")
        target = self.release("baton-v1.0.3-preview", "1.0.1")
        p = self.prepare(self.target)
        path = self.root / "update.patch"
        path.write_bytes(p)
        sync.git(self.derived, "apply", "--index", str(path))
        sync.git(self.derived, "commit", "--quiet", "-m", "reviewed update")
        with self.assertRaisesRegex(sync.SyncError, "newer manifest version"):
            self.prepare(target)

    def test_changed_license_refused(self):
        self.manifest("1.0.2")
        (self.source / "LICENSE").write_bytes(b"unexpected license\n")
        target = self.release("baton-v1.0.2-preview", "1.0.2")
        with self.assertRaisesRegex(sync.SyncError, "License changed"):
            self.prepare(target)

    def test_canonical_metadata_collision_refused(self):
        self.manifest("1.0.2")
        (self.source / sync.META).mkdir()
        (self.source / sync.META / "SYNC.md").write_bytes(b"unexpected local metadata\n")
        target = self.release("baton-v1.0.2-preview", "1.0.2")
        with self.assertRaisesRegex(sync.SyncError, "Reserved"):
            self.prepare(target)

    def test_release_lookup_failure_stops(self):
        def missing(tag):
            raise sync.SyncError("not a published release")
        with self.assertRaisesRegex(sync.SyncError, "not a published"):
            self.prepare(self.target, lookup=missing)


if __name__ == "__main__":
    unittest.main()
