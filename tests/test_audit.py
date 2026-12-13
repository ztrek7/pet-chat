"""Regression checks: python3 -m unittest discover -s tests -v.

Uses PyYAML from Hermes. HTTP checks also use its FastAPI/httpx packages.
No provider calls or changes to the user's config.
"""
import asyncio
import importlib.util
import json
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

from test_smoke import ROOT, _load


class AuditTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.api = _load("pet_chat_audit_api", "dashboard/plugin_api.py")
        cls.ec = cls.api._load_sibling("exact_client")
        cls.inst = _load("pet_chat_audit_install", "scripts/install-desktop.py")

    def test_unscoped_custom_route_is_refused_before_resolution(self):
        self.assertFalse(self.api.pair_is_concrete("custom", "same-model"))
        with patch.object(self.ec, "is_supported") as probe:
            with self.assertRaises(self.ec.AdapterUnavailable):
                self.ec.resolve_exact("custom", "same-model")
            probe.assert_not_called()
        self.assertEqual(self.api.normalize_catalog([
            {"slug": "custom", "models": ["same-model"]}
        ]), [])

    def test_different_vendor_names_are_not_the_same_model(self):
        self.assertFalse(self.ec._models_match("vendor-a/model", "vendor-b/model"))

    def test_adapter_never_retries_a_failed_completion(self):
        from unittest.mock import Mock

        create = Mock(side_effect=TimeoutError("private provider detail"))
        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
        with (
            patch.object(self.ec, "resolve_exact", return_value=(client, "model")),
            patch.object(self.ec, "_completion_kwargs", return_value={"model": "model"}),
            self.assertRaises(self.ec.AdapterFailed) as caught,
        ):
            self.ec.generate(provider="test", model="model", system_instruction="one line",
                             user_text="hello", timeout=30)
        self.assertEqual(caught.exception.reason, "generation_timeout")
        create.assert_called_once()
        for retries, accepted in ((0, True), (1, False), (None, False)):
            self.assertEqual(self.ec._retries_are_disabled(SimpleNamespace(max_retries=retries)), accepted)

    def test_unknown_hermes_version_fails_closed(self):
        for version in (None, (0, 19, 0), (0, 21, 0), (0, 24, 0), (1, 0, 0)):
            with patch.object(self.ec, "_hermes_version", return_value=version):
                self.assertFalse(self.ec.is_supported())

    def test_worker_imports_use_the_shared_lock(self):
        from concurrent.futures import ThreadPoolExecutor

        entered = threading.Event()

        def load():
            entered.set()
            return self.api._load_sibling("exact_client")

        with ThreadPoolExecutor(max_workers=1) as pool:
            with self.api._PROCESS_LOCK:
                pending = pool.submit(load)
                self.assertTrue(entered.wait(1))
                self.assertFalse(pending.done())
            self.assertIs(pending.result(timeout=1), self.ec)

    def test_one_call_failure_and_full_prompt_secret_gate(self):
        quip = self.api._load_sibling("quip")
        quip._LIMITER.reset()
        args = dict(provider="test", model="model", attitude="snarky", timeout=30)
        with patch.object(self.ec, "generate") as generate:
            result = quip.generate_quip(prompt="a" * 500 + " password: test-secret", **args)
            self.assertEqual(result, ("sensitive_input", None))
            generate.assert_not_called()
            generate.side_effect = self.ec.AdapterFailed("private detail")
            self.assertEqual(quip.generate_quip(prompt="hello", **args), ("generation_failed", None))
            self.assertEqual(quip.generate_quip(prompt="again", **args), ("cooldown", None))
            generate.assert_called_once()
        quip._LIMITER.reset()

    def test_settings_refuse_unreadable_and_non_mapping_config(self):
        with patch.object(Path, "read_text", side_effect=PermissionError("private path")):
            with self.assertRaises((OSError, RuntimeError)):
                self.api._read_config()
        for text in ("- not-a-config\n", "42\n", "plugins: [\n"):
            with self.subTest(text=text), patch.object(Path, "read_text", return_value=text):
                with self.assertRaises(RuntimeError):
                    self.api._read_config()

    def test_settings_conflict_and_failed_write_are_safe(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.yaml"
            path.write_text("unrelated: keep\n", encoding="utf-8")
            catalog = [{"provider": "test", "models": [{"id": "model"}]}]
            with (
                patch.object(self.api, "get_hermes_home", return_value=Path(tmp)),
                patch.object(self.api, "_catalog_rows", return_value=catalog),
                patch.object(self.api, "_classify_cost", return_value=None),
            ):
                body = dict(provider="test", model="model", attitude="snarky",
                            base_revision=self.api.settings_revision(self.api._read_config()))
                with patch.object(self.api, "_write_config", side_effect=OSError("private path")):
                    self.assertEqual(self.api.put_settings(body)[1]["error"], "settings_unwritable")
                self.assertEqual(path.read_text(), "unrelated: keep\n")
                self.assertEqual(self.api.put_settings(body)[0], 200)
                self.assertEqual(self.api._read_config()["unrelated"], "keep")
                self.assertEqual(self.api.put_settings(body)[0], 409)

    def test_install_failure_keeps_previous_artifact_and_receipt(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, target, receipt = root / "source", root / "target", root / "receipt.json"
            source.mkdir()
            (source / "plugin.js").write_text("// original\n")
            (source / "manifest.json").write_text(json.dumps({"source_commit": "set-by-build"}))
            self.inst.install_desktop(source, target, receipt, "a" * 40)
            original_receipt = receipt.read_bytes()
            original_write = self.inst._write_json_atomic

            def fail_receipt(path, value):
                if path == receipt:
                    raise OSError("write failed")
                return original_write(path, value)

            for failure in ("copytree", "receipt"):
                with self.subTest(failure=failure):
                    failing = (patch.object(self.inst.shutil, "copytree", side_effect=OSError("copy failed"))
                               if failure == "copytree" else
                               patch.object(self.inst, "_write_json_atomic", side_effect=fail_receipt))
                    with failing, self.assertRaises(self.inst.LifecycleError):
                        self.inst.install_desktop(source, target, receipt, "b" * 40)
                    self.assertEqual((target / "plugin.js").read_text(), "// original\n")
                    self.assertEqual(receipt.read_bytes(), original_receipt)
            self.inst.install_desktop(source, target, receipt, "b" * 40)
            self.assertEqual(list(root.glob("pet-chat-backup-*")), [])

    def test_quip_route_does_not_block_server_event_loop(self):
        if self.api.APIRouter is None:
            self.skipTest("FastAPI not installed; run in Hermes environment")
        entered, release = threading.Event(), threading.Event()

        def slow_quip(body):
            entered.set()
            release.wait(2)
            return 200, {"quip": "test double"}

        async def check():
            with patch.object(self.api, "post_quip", side_effect=slow_quip):
                request = SimpleNamespace(json=self._body)
                task = asyncio.create_task(self.api.post_quip_route(request))
                try:
                    for _ in range(100):
                        if entered.is_set():
                            break
                        await asyncio.sleep(0.005)
                    self.assertTrue(entered.is_set())
                    self.assertFalse(task.done(), "generation blocked the event loop")
                finally:
                    release.set()
                    await task

        asyncio.run(check())

    @staticmethod
    async def _body():
        return {"request_id": "test", "prompt": "hello"}

    def test_cost_confirmation_binding_no_orphan_and_preserves_token_on_conflict_or_io_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.yaml"
            path.write_text("unrelated: keep\n", encoding="utf-8")
            catalog = [{"provider": "test", "models": [{"id": "expensive-model"}]}]
            self.api._PENDING_WARNINGS.clear()
            with (
                patch.object(self.api, "get_hermes_home", return_value=Path(tmp)),
                patch.object(self.api, "_catalog_rows", return_value=catalog),
            ):
                rev = self.api.settings_revision(self.api._read_config())
                base_body = dict(provider="test", model="expensive-model",
                                 attitude="snarky", base_revision=rev)

                # 1. Initial unconfirmed save mints one warning.
                with patch.object(self.api, "_classify_cost", return_value="Costs $25/1M tokens"):
                    status, payload = self.api.put_settings(base_body)
                self.assertEqual(status, 409)
                self.assertEqual(payload["error"], "confirmation_required")
                warning_id = payload["cost_warning"]["warning_id"]
                self.assertEqual(len(self.api._PENDING_WARNINGS), 1)

                # 2. If warning message changes, old token is rejected and fresh warning is issued.
                with patch.object(self.api, "_classify_cost", return_value="Costs $90/1M tokens"):
                    status, payload = self.api.put_settings({
                        **base_body, "confirmation": {"warning_id": warning_id}
                    })
                self.assertEqual(status, 409)
                self.assertEqual(payload["error"], "confirmation_required")
                self.assertEqual(payload["cost_warning"]["message"], "Costs $90/1M tokens")
                new_warning_id = payload["cost_warning"]["warning_id"]
                self.assertNotEqual(new_warning_id, warning_id)
                self.assertNotIn(warning_id, self.api._PENDING_WARNINGS)
                self.assertEqual(len(self.api._PENDING_WARNINGS), 1)

                # 3. settings_conflict (409) does NOT burn the confirmation token or leak orphans.
                with patch.object(self.api, "_classify_cost", return_value="Costs $90/1M tokens"):
                    status, payload = self.api.put_settings({
                        **base_body,
                        "base_revision": "stale-revision",
                        "confirmation": {"warning_id": new_warning_id},
                    })
                self.assertEqual(status, 409)
                self.assertEqual(payload["error"], "settings_conflict")
                self.assertIn(new_warning_id, self.api._PENDING_WARNINGS)
                self.assertEqual(len(self.api._PENDING_WARNINGS), 1)

                # 4. Unwritable config (500) does NOT burn the confirmation token or leak orphans.
                with (
                    patch.object(self.api, "_classify_cost", return_value="Costs $90/1M tokens"),
                    patch.object(self.api, "_write_config", side_effect=OSError("disk full")),
                ):
                    status, payload = self.api.put_settings({
                        **base_body,
                        "confirmation": {"warning_id": new_warning_id},
                    })
                self.assertEqual(status, 500)
                self.assertEqual(payload["error"], "settings_unwritable")
                self.assertIn(new_warning_id, self.api._PENDING_WARNINGS)
                self.assertEqual(len(self.api._PENDING_WARNINGS), 1)

                # 5. Confirmed save succeeds, consumes token, and leaves zero orphan warnings.
                with patch.object(self.api, "_classify_cost", return_value="Costs $90/1M tokens"):
                    status, payload = self.api.put_settings({
                        **base_body,
                        "confirmation": {"warning_id": new_warning_id},
                    })
                self.assertEqual(status, 200)
                self.assertEqual(self.api._PENDING_WARNINGS, {})

                # 6. Token cannot be replayed.
                next_rev = payload["settings_revision"]
                with patch.object(self.api, "_classify_cost", return_value="Costs $90/1M tokens"):
                    status, replay = self.api.put_settings({
                        **base_body,
                        "base_revision": next_rev,
                        "confirmation": {"warning_id": new_warning_id},
                    })
                self.assertEqual(status, 409)
                self.assertEqual(replay["error"], "confirmation_required")
            self.api._PENDING_WARNINGS.clear()

    def test_pending_warnings_map_is_bounded(self):
        self.api._PENDING_WARNINGS.clear()
        try:
            ids = [
                self.api._mint_warning("test", f"model-{i}", "expensive")["warning_id"]
                for i in range(self.api.MAX_PENDING_WARNINGS + 20)
            ]
            self.assertEqual(len(self.api._PENDING_WARNINGS), self.api.MAX_PENDING_WARNINGS)
            self.assertNotIn(ids[0], self.api._PENDING_WARNINGS)
            self.assertIn(ids[-1], self.api._PENDING_WARNINGS)
        finally:
            self.api._PENDING_WARNINGS.clear()

    def test_sibling_reload_detects_file_changes_and_isolates_copies(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            copy1 = root / "copy1" / "dashboard"
            copy2 = root / "copy2" / "dashboard"
            shutil.copytree(ROOT / "dashboard", copy1)
            shutil.copytree(ROOT / "dashboard", copy2)

            def load_api_from(folder: Path, mod_name: str):
                spec = importlib.util.spec_from_file_location(mod_name, folder / "plugin_api.py")
                mod = importlib.util.module_from_spec(spec)
                sys.modules[mod_name] = mod
                spec.loader.exec_module(mod)
                return mod

            api1 = load_api_from(copy1, "pet_chat_reload_api_1")
            api2 = load_api_from(copy2, "pet_chat_reload_api_2")
            try:
                q1_a = api1._load_sibling("quip")
                q1_b = api1._load_sibling("quip")
                q2 = api2._load_sibling("quip")
                # Unchanged file preserves single _LIMITER instance; distinct copies do not collide.
                self.assertIs(q1_a, q1_b)
                self.assertIs(q1_a._LIMITER, q1_b._LIMITER)
                self.assertIsNot(q1_a, q2)
                self.assertEqual(q1_a.MAX_QUIP_CHARS, 200)

                # Same-size in-place edit (200 -> 123) reloads the module.
                quip_path = copy1 / "quip.py"
                quip_path.write_text(
                    quip_path.read_text(encoding="utf-8").replace(
                        "MAX_QUIP_CHARS = 200", "MAX_QUIP_CHARS = 123"
                    ),
                    encoding="utf-8",
                )
                q1_reloaded = api1._load_sibling("quip")
                self.assertIsNot(q1_reloaded, q1_a)
                self.assertEqual(q1_reloaded.MAX_QUIP_CHARS, 123)
                # Copy 2 remains unaffected.
                self.assertEqual(api2._load_sibling("quip").MAX_QUIP_CHARS, 200)

                # Updating exact_client.py causes reload on next access.
                ec1_a = api1._load_sibling("exact_client")
                ec_path = copy1 / "exact_client.py"
                ec_path.write_text(
                    ec_path.read_text(encoding="utf-8").replace(
                        "MAX_COMPLETION_TOKENS = 64", "MAX_COMPLETION_TOKENS = 42"
                    ),
                    encoding="utf-8",
                )
                ec1_b = api1._load_sibling("exact_client")
                self.assertIsNot(ec1_b, ec1_a)
                self.assertEqual(ec1_b.MAX_COMPLETION_TOKENS, 42)
                self.assertIs(q1_reloaded._load_exact_client(), ec1_b)
            finally:
                for key in list(sys.modules):
                    if key.startswith("pet_chat_reload_api_"):
                        sys.modules.pop(key, None)

    def test_settings_revision_handles_mixed_type_keys_and_malformed_config_is_bounded(self):
        cfg_a = {"auxiliary": {"pet_chat": {"provider": {"a": 1, 2: "b"}}}}
        cfg_b = {"auxiliary": {"pet_chat": {"provider": {2: "b", "a": 1}}}}
        cfg_str_key = {"auxiliary": {"pet_chat": {"provider": {"a": 1, "2": "b"}}}}
        rev_a = self.api.settings_revision(cfg_a)
        rev_b = self.api.settings_revision(cfg_b)
        rev_str = self.api.settings_revision(cfg_str_key)
        self.assertEqual(len(rev_a), 32)
        self.assertEqual(rev_a, rev_b)
        self.assertNotEqual(rev_a, rev_str)

        for damaged in (b"plugins: [\n", b"plugins: \xff"):
            with self.subTest(damaged=damaged), tempfile.TemporaryDirectory() as tmp:
                (Path(tmp) / "config.yaml").write_bytes(damaged)
                with patch.object(self.api, "get_hermes_home", return_value=Path(tmp)):
                    s_code, s_body = self.api.status_payload()
                    self.assertEqual(s_code, 500)
                    self.assertEqual(s_body["error"], "settings_unreadable")
                    self.assertEqual(s_body["user_message"], self.api.USER_MESSAGES["settings_unreadable"])

                    g_code, g_body = self.api.get_settings_payload()
                    self.assertEqual(g_code, 500)
                    self.assertEqual(g_body["error"], "settings_unreadable")

                    q_code, q_body = self.api.post_quip({"request_id": "req1", "prompt": "hello"})
                    self.assertEqual(q_code, 200)
                    self.assertIsNone(q_body["quip"])
                    self.assertEqual(q_body["reason"], "settings_unreadable")
                    self.assertEqual(q_body["user_message"], self.api.USER_MESSAGES["settings_unreadable"])

    def test_legacy_installer_supports_shipped_desktop_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "desktop-plugins" / "pet-chat"
            receipt = root / "receipt.json"
            commit = "a" * 40
            source_manifest_before = (ROOT / "desktop" / "manifest.json").read_text(encoding="utf-8")

            installed = self.inst.install_desktop(ROOT / "desktop", target, receipt, commit)
            self.assertEqual(installed["plugin_version"], "0.2.0")
            self.assertEqual(installed["compatibility"], ">=0.22.5,<0.24.0")
            self.assertEqual(installed["resolved_commit"], commit)
            self.assertEqual(
                json.loads((target / "manifest.json").read_text(encoding="utf-8"))["source_commit"],
                commit,
            )
            self.assertEqual(
                (ROOT / "desktop" / "manifest.json").read_text(encoding="utf-8"),
                source_manifest_before,
            )
            result = self.inst.uninstall_desktop(target, receipt)
            self.assertEqual(result, {"state": "uninstalled"})
            self.assertFalse(target.exists())
            self.assertFalse(receipt.exists())

    def test_resolve_exact_maps_non_version_failures_accurately(self):
        quip = self.api._load_sibling("quip")
        quip._LIMITER.reset()

        with self.assertRaises(self.ec.AdapterUnavailable) as caught:
            self.ec.resolve_exact("auto", "gpt-5")
        self.assertEqual(caught.exception.reason, "invalid_routing")

        with patch.object(self.ec, "EXCLUDED_PROVIDERS", frozenset({"blocked"})):
            with self.assertRaises(self.ec.AdapterUnavailable) as caught:
                self.ec.resolve_exact("blocked", "model")
            self.assertEqual(caught.exception.reason, "invalid_routing")

        with patch.object(self.ec, "is_supported", return_value=False):
            with self.assertRaises(self.ec.AdapterUnavailable) as caught:
                self.ec.resolve_exact("openai", "gpt-5")
            self.assertEqual(caught.exception.reason, "generation_unavailable")

        agent = ModuleType("agent")
        agent.__path__ = []
        aux = ModuleType("agent.auxiliary_client")
        modules = {"agent": agent, "agent.auxiliary_client": aux}

        cases = (
            ("missing_client", lambda **kw: (None, None), "provider_auth_failed"),
            ("model_mismatch", lambda **kw: (SimpleNamespace(max_retries=0), "other-model"), "invalid_routing"),
            ("retries_not_zero", lambda **kw: (SimpleNamespace(max_retries=2), "gpt-5"), "generation_failed"),
            ("resolver_error", lambda **kw: (_ for _ in ()).throw(RuntimeError("boom")), "generation_failed"),
        )
        for label, resolver, expected_reason in cases:
            with self.subTest(case=label):
                aux.resolve_provider_client = resolver
                with (
                    patch.object(self.ec, "is_supported", return_value=True),
                    patch.dict(sys.modules, modules),
                ):
                    with self.assertRaises(self.ec.AdapterUnavailable) as caught:
                        self.ec.resolve_exact("openai", "gpt-5")
                    self.assertEqual(caught.exception.reason, expected_reason)

                    quip._LIMITER.reset()
                    reason, text = quip.generate_quip(
                        prompt="hello",
                        provider="openai",
                        model="gpt-5",
                        attitude="snarky",
                        timeout=10,
                    )
                    self.assertEqual((reason, text), (expected_reason, None))
        quip._LIMITER.reset()


if __name__ == "__main__":
    unittest.main(verbosity=2)
