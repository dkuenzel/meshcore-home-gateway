"""Architecture rules (ADR 0007): the core and the protocol codec are pure; only the command line,
the builders of the names sent to Home Assistant and the dashboard choose a language (ADR 0019)."""

import ast
from pathlib import Path

import pytest

PACKAGE = Path(__file__).resolve().parent.parent / "src" / "meshcore_home_gateway"
FORBIDDEN = {
    "asyncio",
    "socket",
    "termios",
    "fcntl",
    "os",
    "subprocess",
    "threading",
    "time",
    "paho",
    "meshcore_home_gateway.radio",
    "meshcore_home_gateway.mqtt",
    "meshcore_home_gateway.bridge",
    "meshcore_home_gateway.cli",
    "meshcore_home_gateway.state",
    "meshcore_home_gateway.systemd",
    "meshcore_home_gateway.config",
    "meshcore_home_gateway.i18n",
}
PURE = sorted(
    [
        *PACKAGE.glob("core/*.py"),
        *PACKAGE.glob("protocol/*.py"),
        PACKAGE / "views.py",
        PACKAGE / "request_form.py",
        PACKAGE / "texts.py",
        PACKAGE / "catalog.py",
    ]
)
# The modules that choose a language; every other one makes Texts (texts.py), which these
# translate where they show them.
SPEAKING = {
    "cli/__init__.py",
    "cli/common.py",
    "cli/config_cmd.py",
    "cli/contacts.py",
    "cli/probe.py",
    "cli/review.py",  # the installer's dialogs, in the file's language (ADR 0036)
    "config.py",
    "mqtt/discovery.py",
    "mqtt/manage_entities.py",
    "mqtt/contact_devices.py",
    "dashboard.py",
    "update_notice.py",  # the update entity's summary (ADR 0039)
}
I18N = "meshcore_home_gateway.i18n"


def imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)  # `from package import module` imports a module too
            names.update(f"{node.module}.{alias.name}" for alias in node.names)
    return names


def test_every_import_form_is_recorded(tmp_path: Path) -> None:
    module = tmp_path / "module.py"
    module.write_text(
        "import a.b\nfrom c import d\nfrom e.f import g as h\nimport i as j\n", encoding="utf-8"
    )
    assert imported_modules(module) == {"a.b", "c", "c.d", "e.f", "e.f.g", "i"}


@pytest.mark.parametrize("path", PURE, ids=lambda p: f"{p.parent.name}/{p.name}")
def test_pure_modules_do_no_io(path: Path) -> None:
    offending = {
        name
        for name in imported_modules(path)
        if any(name == f or name.startswith(f + ".") for f in FORBIDDEN)
    }
    assert not offending, f"{path.name} imports {sorted(offending)}"


def test_there_are_pure_modules_to_check() -> None:
    assert len(PURE) >= 10
    assert all(path.exists() for path in PURE)


def test_only_the_modules_that_show_texts_choose_a_language() -> None:
    importing = {
        path.relative_to(PACKAGE).as_posix()
        for path in PACKAGE.rglob("*.py")
        if any(name == I18N or name.startswith(I18N + ".") for name in imported_modules(path))
    }
    assert importing <= SPEAKING


# ARC-003: the application asks the radio and the bus through the ports (ports.py); only the
# adapters themselves, and the command line and the wiring that put them in, name an adapter.
# The Homie device's connection is one (EXT-011): the device itself publishes through it.
ADAPTERS = {
    "meshcore_home_gateway.radio.session",
    "meshcore_home_gateway.radio.transport",
    "meshcore_home_gateway.mqtt.client",
    "meshcore_home_gateway.mqtt.homie_client",
}
PUTS_IN_ADAPTERS = ("cli/", "wiring.py", "radio/", "mqtt/client.py", "mqtt/homie_client.py")
APPLICATION = sorted(
    path
    for path in PACKAGE.rglob("*.py")
    if not path.relative_to(PACKAGE).as_posix().startswith(PUTS_IN_ADAPTERS)
)


@pytest.mark.parametrize("path", APPLICATION, ids=lambda p: p.relative_to(PACKAGE).as_posix())
def test_the_application_names_no_adapter(path: Path) -> None:
    assert not imported_modules(path) & ADAPTERS


def test_the_application_is_checked() -> None:
    names = {path.relative_to(PACKAGE).as_posix() for path in APPLICATION}
    assert {"bridge.py", "observer.py", "contact_manager.py", "telemetry_poller.py"} <= names
    assert {"advertiser.py", "request_form.py"} <= names
    assert {"mqtt/discovery.py", "ports.py"} <= names


def test_the_mqtt_adapter_reaches_the_outbox_and_the_drafts_only_through_callbacks() -> None:
    """A chat's request goes from the adapter's callbacks to the drafts part, which hands a press
    to the outbox; wiring.py connects them (design §6.7)."""
    imported = imported_modules(PACKAGE / "mqtt" / "client.py")
    for part in ("meshcore_home_gateway.outbox", "meshcore_home_gateway.drafts"):
        assert not any(name == part or name.startswith(part + ".") for name in imported), part
    assert "meshcore_home_gateway.drafts" in imported_modules(PACKAGE / "wiring.py")
