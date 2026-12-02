"""Host API transitions; no installed Hermes or provider credentials needed."""
import builtins
import sys
import unittest
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch

from test_smoke import _load


class CompatibilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ec = _load("pet_chat_compat_exact", "dashboard/exact_client.py")

    def test_canonical_version_overrides_legacy_placeholder(self):
        host = ModuleType("hermes_cli")
        host.__version__ = "0.0.0"
        version = ModuleType("hermes_cli.version_info")
        for raw, expected in (("0.22.5", (0, 22)), ("0.23.5", (0, 23))):
            with self.subTest(raw=raw):
                version.get_version_info = lambda raw=raw: SimpleNamespace(base_version=raw)
                with patch.dict(sys.modules, {"hermes_cli": host, "hermes_cli.version_info": version}):
                    self.assertEqual(self.ec._hermes_version(), expected)

    def test_supported_hermes_versions_accept_0_22_and_0_23_only(self):
        agent = ModuleType("agent")
        agent.__path__ = []
        aux = ModuleType("agent.auxiliary_client")
        aux._build_call_kwargs = lambda *a, **kw: {}
        aux.resolve_provider_client = lambda *a, **kw: (None, None)
        mdev = ModuleType("agent.models_dev")
        mdev.PROVIDER_TO_MODELS_DEV = {}
        mdev.fetch_models_dev = lambda: {}
        modules = {"agent": agent, "agent.auxiliary_client": aux, "agent.models_dev": mdev}
        with patch.dict(sys.modules, modules):
            for version in ((0, 22), (0, 23)):
                with self.subTest(accepted=version), patch.object(
                    self.ec, "_hermes_version", return_value=version
                ):
                    self.assertTrue(self.ec.is_supported())
            for version in (None, (0, 21), (0, 24), (1, 0)):
                with self.subTest(rejected=version), patch.object(
                    self.ec, "_hermes_version", return_value=version
                ):
                    self.assertFalse(self.ec.is_supported())

    def test_reasoning_effort_uses_models_dev_id_for_on_0_23(self):
        agent = ModuleType("agent")
        agent.__path__ = []
        mdev = ModuleType("agent.models_dev")
        mdev.PROVIDER_TO_MODELS_DEV = {}
        mdev.models_dev_id_for = lambda p: "github-copilot" if p == "copilot" else None
        mdev.fetch_models_dev = lambda: {
            "github-copilot": {
                "models": {
                    "gpt-5": {
                        "reasoning_options": [{"type": "effort", "values": ["low", "high"]}]
                    }
                }
            }
        }
        with patch.dict(sys.modules, {"agent": agent, "agent.models_dev": mdev}):
            self.assertEqual(self.ec._lowest_reasoning_effort("copilot", "gpt-5"), "low")

    def test_unknown_canonical_version_cannot_use_stale_legacy_version(self):
        host = ModuleType("hermes_cli")
        host.__version__ = "0.21.0"
        version = ModuleType("hermes_cli.version_info")
        version.get_version_info = lambda: SimpleNamespace(base_version="unknown")
        with patch.dict(sys.modules, {"hermes_cli": host, "hermes_cli.version_info": version}):
            self.assertIsNone(self.ec._hermes_version())

    def test_missing_authoritative_version_api_fails_closed(self):
        host = ModuleType("hermes_cli")
        host.__version__ = "0.20.0"
        with patch.dict(sys.modules, {"hermes_cli": host, "hermes_cli.version_info": None}):
            self.assertIsNone(self.ec._hermes_version())

    def test_backend_uses_host_yaml_without_pyyaml(self):
        host_yaml = ModuleType("hermes_yaml")
        real_import = builtins.__import__

        def without_pyyaml(name, *args, **kwargs):
            if name == "yaml":
                raise ModuleNotFoundError("No module named 'yaml'", name="yaml")
            return real_import(name, *args, **kwargs)

        with patch.dict(sys.modules, {"hermes_yaml": host_yaml}), patch(
            "builtins.__import__", side_effect=without_pyyaml
        ):
            api = _load("pet_chat_host_yaml_api", "dashboard/plugin_api.py")
            self.assertIs(api.yaml, host_yaml)

    def test_catalog_receives_profile_provider_definitions(self):
        api = _load("pet_chat_catalog_compat_api", "dashboard/plugin_api.py")
        listing = Mock(return_value=[])
        switch = ModuleType("hermes_cli.model_switch")
        switch.list_authenticated_providers = listing
        config = {"providers": {"example": {"enabled": False}},
                  "custom_providers": [{"name": "my-server", "models": ["small"]}]}
        with patch.dict(sys.modules, {"hermes_cli": ModuleType("hermes_cli"),
                                      "hermes_cli.model_switch": switch}), patch.object(
            api, "_read_config", return_value=config
        ):
            self.assertEqual(api._catalog_rows(), [])
        self.assertEqual(listing.call_args.kwargs.get("user_providers"), config["providers"])
        self.assertEqual(listing.call_args.kwargs.get("custom_providers"), config["custom_providers"])
