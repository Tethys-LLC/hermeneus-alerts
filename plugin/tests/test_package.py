import asyncio
import importlib.util
import json
import re
import sys
from pathlib import Path

from fakehost import Context
from hermeneus_alerts_addon import VERSION, adapter, settings

PLUGIN = Path(__file__).resolve().parents[1]
HOOKS = ["pre_llm_call", "post_llm_call", "on_session_end", "pre_tool_call",
         "pre_approval_request", "subagent_start", "post_tool_call", "post_approval_response",
         "api_request_error", "pre_api_request", "pre_auxiliary_call"]


def load(name, path, **kwargs):
    spec = importlib.util.spec_from_file_location(name, path, **kwargs)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def test_the_plugin_folder_is_complete_and_its_names_agree():  # A1
    manifest = (PLUGIN / "plugin.yaml").read_text()
    dashboard = json.loads((PLUGIN / "dashboard" / "manifest.json").read_text())
    assert re.search(r"^name: hermeneus-alerts$", manifest, re.M)
    assert re.search(r"^kind: platform$", manifest, re.M)
    hooks = manifest.split("provides_hooks:")[1].split("python_")[0]
    assert re.findall(r"^  - (\w+)$", hooks, re.M) == HOOKS
    assert manifest.count('choices: ["off", "errors", "all"]') == 2
    assert dashboard["name"] == "hermeneus-alerts" and dashboard["tab"] == {"hidden": True}
    assert dashboard["icon"] == "Smartphone"
    script = (PLUGIN / "dashboard" / dashboard["entry"]).read_text()
    assert 'register("hermeneus-alerts"' in script
    assert (PLUGIN / "dashboard" / dashboard["api"]).exists()


def test_the_entry_and_the_lone_api_file_share_code_from_a_folder_added_last(host, monkeypatch):  # A2
    monkeypatch.setattr(sys, "path", [p for p in sys.path if p != str(PLUGIN)])
    head = sys.path[0]
    entry = load("hermes_plugins_test_entry", PLUGIN / "__init__.py",
                 submodule_search_locations=[str(PLUGIN)])
    assert sys.path[0] == head and sys.path[-1] == str(PLUGIN)
    api = load("hermes_dashboard_plugin_test", PLUGIN / "dashboard" / "plugin_api.py")
    assert api.router.routes and sys.path.count(str(PLUGIN)) == 1
    context = Context(host.PluginManager(), "default")
    entry.register(context)
    assert len(context.platforms) == 1
    context.unload()


def test_the_version_is_the_same_everywhere():  # A6
    found = [
        re.search(r"^version: (\S+)$", (PLUGIN / "plugin.yaml").read_text(), re.M).group(1),
        json.loads((PLUGIN / "dashboard" / "manifest.json").read_text())["version"],
        re.search(r'^version = "(.+)"$', (PLUGIN / "pyproject.toml").read_text(), re.M).group(1),
        VERSION]
    assert found == ["1.2.1"] * 4


def test_the_platform_is_registered_as_the_contract_says(host):  # A5 A3
    context = Context(host.PluginManager())
    adapter.register(context)
    [platform] = context.platforms
    assert (platform["name"], platform["label"], platform["pii_safe"]) == ("hermeneus", "Hermeneus", True)
    assert platform["required_env"] == ["HERMENEUS_ALERTS_URL"] and "platform_hint" not in platform
    assert platform["check_fn"]() and platform["env_enablement_fn"]() is None
    assert not platform["is_connected"](None)
    host.env[(str(host.root), "HERMENEUS_ALERTS_URL")] = "https://a.example.org"
    settings.reset()
    assert platform["is_connected"](None)
    assert platform["env_enablement_fn"]() == {"relay_url": "https://a.example.org"}


def test_the_platform_connects_only_with_an_address_and_never_sends(host):  # A5
    host.add_gateway()
    platform = adapter._build(object())

    async def run():
        assert await platform.connect() is False
        host.env[(str(host.root), "HERMENEUS_ALERTS_URL")] = "https://a.example.org"
        settings.reset()
        assert await platform.connect(is_reconnect=True) is True
        result = await platform.send("chat", "hello")
        assert result.success is False and result.error
        assert await platform.get_chat_info("chat") == {"name": "Hermeneus", "type": "dm"}
        await platform.disconnect()

    asyncio.run(run())
