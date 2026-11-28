#!/usr/bin/env python3
"""Synthetic tests for the passphrase module. Uses a temp dir and a
throwaway passphrase; never touches the real ~/.voice-gate/passphrase.json,
never contains the real passphrase."""
import importlib.util
import json
import os
import stat
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SPEC = importlib.util.spec_from_file_location(
    "passphrase_common", os.path.join(HERE, "..", "passphrase_common.py"))
VG_DIR = os.path.join(HERE, "..")


class TestPassphrase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, "passphrase.json")
        self._old_env = os.environ.get("VOICE_GATE_STATE")
        os.environ["VOICE_GATE_STATE"] = self.state
        self.addCleanup(self._restore_env)
        self.mod = importlib.util.module_from_spec(SPEC)
        SPEC.loader.exec_module(self.mod)

    def _restore_env(self):
        if self._old_env is None:
            os.environ.pop("VOICE_GATE_STATE", None)
        else:
            os.environ["VOICE_GATE_STATE"] = self._old_env

    def test_enroll_verify_roundtrip(self):
        self.assertEqual(self.mod.enroll("Synthetic Test Phrase 42!"), "STORED")
        self.assertTrue(self.mod.verify("Synthetic Test Phrase 42!"))

    def test_normalization_forms_match(self):
        self.mod.enroll("Synthetic Test Phrase 42!")
        self.assertTrue(self.mod.verify("synthetic test phrase 42"))
        self.assertTrue(self.mod.verify("SyntheticTestPhrase42"))
        self.assertTrue(self.mod.verify("  synthetic   test phrase 42. "))

    def test_wrong_candidate_rejected(self):
        self.mod.enroll("Synthetic Test Phrase 42!")
        self.assertFalse(self.mod.verify("synthetic test phrase 43"))
        self.assertFalse(self.mod.verify("completely different"))

    def test_hash_file_holds_no_plaintext_and_is_600(self):
        self.mod.enroll("Synthetic Test Phrase 42!")
        with open(self.state) as f:
            raw = f.read()
        self.assertNotIn("Synthetic", raw)
        data = json.loads(raw)
        self.assertEqual(data["kdf"], "scrypt")
        mode = stat.S_IMODE(os.stat(self.state).st_mode)
        self.assertEqual(mode, 0o600)

    def test_reenroll_overwrites(self):
        self.mod.enroll("First Synthetic 1")
        self.mod.enroll("Second Synthetic 2")
        self.assertFalse(self.mod.verify("First Synthetic 1"))
        self.assertTrue(self.mod.verify("second synthetic 2"))

    def test_unusable_passphrase_rejected_at_enroll(self):
        # Punctuation-only and non-ASCII-only candidates normalize to ""
        # and must never be stored (they would verify against anything).
        for bad in ("!!! ??? ...", "비밀번호", "ab1"):
            with self.assertRaises(ValueError):
                self.mod.enroll(bad)
            self.assertFalse(os.path.exists(self.state))

    def test_unusable_candidate_never_verifies(self):
        self.mod.enroll("Synthetic Test Phrase 42!")
        for bad in ("!!! ??? ...", "비밀번호"):
            with self.assertRaises(ValueError):
                self.mod.verify(bad)



class TestStatePathAndCLIs(unittest.TestCase):
    """Generalization coverage: env-driven state path, bare filenames,
    and the stdin CLI contract failing closed."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, self.tmp, True)
        self._old_env = os.environ.get("VOICE_GATE_STATE")
        self.addCleanup(self._restore_env)

    def _restore_env(self):
        if self._old_env is None:
            os.environ.pop("VOICE_GATE_STATE", None)
        else:
            os.environ["VOICE_GATE_STATE"] = self._old_env

    def _run_cli(self, script, stdin_text, env_state, cwd=None):
        import subprocess
        env = dict(os.environ, VOICE_GATE_STATE=env_state)
        return subprocess.run(
            [sys.executable, os.path.join(VG_DIR, script)],
            input=stdin_text, capture_output=True, text=True,
            env=env, cwd=cwd or VG_DIR)

    def test_bare_filename_state_path(self):
        os.environ["VOICE_GATE_STATE"] = "passphrase.json"
        mod = importlib.util.module_from_spec(SPEC)
        SPEC.loader.exec_module(mod)
        old_cwd = os.getcwd()
        os.chdir(self.tmp)
        try:
            self.assertEqual(mod.enroll("Synthetic Test Phrase 42!"),
                             "STORED")
            self.assertTrue(mod.verify("synthetic test phrase 42"))
            self.assertTrue(os.path.exists(
                os.path.join(self.tmp, "passphrase.json")))
        finally:
            os.chdir(old_cwd)

    def test_verify_cli_missing_state_fails_closed(self):
        r = self._run_cli("verify_passphrase.py",
                          "synthetic test phrase 42\n",
                          os.path.join(self.tmp, "never-enrolled.json"))
        self.assertEqual(r.stdout.strip(), "NO")
        self.assertEqual(r.returncode, 1)
        self.assertNotIn("Traceback", r.stderr)

    def test_cli_roundtrip(self):
        state = os.path.join(self.tmp, "passphrase.json")
        r = self._run_cli("set_passphrase.py",
                          "Synthetic Test Phrase 42!\n", state)
        self.assertEqual((r.stdout.strip(), r.returncode), ("STORED", 0))
        r = self._run_cli("verify_passphrase.py",
                          "synthetic test phrase 42\n", state)
        self.assertEqual((r.stdout.strip(), r.returncode), ("OK", 0))
        r = self._run_cli("verify_passphrase.py",
                          "synthetic test phrase 43\n", state)
        self.assertEqual((r.stdout.strip(), r.returncode), ("NO", 1))

    def test_verify_cli_corrupt_state_fails_closed(self):
        import subprocess
        for payload in ("{bad", "null", '{"salt": 123}'):
            state = os.path.join(self.tmp, "corrupt.json")
            with open(state, "w") as f:
                f.write(payload)
            r = self._run_cli("verify_passphrase.py",
                              "synthetic test phrase 42\n", state)
            self.assertEqual(r.stdout.strip(), "NO", payload)
            self.assertEqual(r.returncode, 1, payload)
            self.assertNotIn("Traceback", r.stderr, payload)

    def test_empty_env_state_falls_back_to_default(self):
        os.environ["VOICE_GATE_STATE"] = ""
        mod = importlib.util.module_from_spec(SPEC)
        SPEC.loader.exec_module(mod)
        self.assertTrue(mod.state_path().endswith(
            os.path.join(".voice-gate", "passphrase.json")))


if __name__ == "__main__":
    unittest.main()
