"""Facts about config sections that more than one part of boneIO needs."""

from __future__ import annotations

from functools import cache

#: Sections the running application reads only when it starts: saving one
#: takes effect after a restart, not a reload.
RESTART_REQUIRED_SECTIONS = frozenset({
    "boneio", "mqtt", "lox_udp", "web", "native_api", "modbus",
    "mcp23017", "lm75", "ina219", "ina226", "mcp9808", "can",
})

#: Sections that are one block of settings; every other one is a list of entries.
SINGLE_BLOCK_SECTIONS = frozenset({
    "boneio", "can", "client_permissions", "location", "logger", "lox_udp",
    "mcp", "mqtt", "native_api", "oled", "usage_history", "web",
})

#: Files that hold keys and passwords, by name: no editor opens one, the
#: diagnostic bundle does not collect one and ``!include`` does not read one.
#: ``!secret`` alone reads secrets.yaml.
PROTECTED_FILENAMES = frozenset({
    "secrets.yaml",
    "secrets.yml",
    "jwt_secret",
    "users.json",
    "api_keys.json",
    "controllers.json",
    ".env",
    "mqtt-client.key",
    "privkey.pem",
})

#: Keys whose values only an administrator reads, beyond those the panel
#: masks for everyone (secret_masking.SECRET_KEYS): an ESPHome device's
#: encryption key, and alarm codes - digits, or a hash of a short PIN that
#: falls to a brute force in seconds. A read-only account and an API key get
#: the mask; what an agent reads ends up with its model's vendor.
AGENT_SECRET_KEYS = frozenset({"encryption_key", "code"})


#: Sections with secrets whose entries of these platforms an agent may set all
#: the same: one by one, never the section, and never an entry of another
#: platform (see boneio.webui.template_entries).
AGENT_ENTRY_PLATFORMS = {"template": frozenset({"thermostat", "gate_cover", "irrigation"})}

#: Sections that decide who may reach or change the controller: what another
#: boneIO Black may do over CAN, and whether the MCP server answers at all.
#: Saving one, in the form or in the file editor, wants the password again,
#: and none is proposed or approved from a proposal.
ACCESS_SECTIONS = frozenset({"client_permissions", "mcp"})

#: Sections an API key may read but never save: collecting how the house is
#: used, and who may reach or change the controller, are a person's
#: decisions, not an agent's.
PERSON_ONLY_SECTIONS = frozenset({"usage_history"}) | ACCESS_SECTIONS


@cache
def secret_sections() -> frozenset[str]:
    """Sections with a field holding a secret anywhere in them.

    Read from the panel's schema, which the section models generate, so the
    models are not built for it.
    """
    import json
    from pathlib import Path

    from boneio.core.config.secret_masking import SECRET_KEYS

    keys = SECRET_KEYS | AGENT_SECRET_KEYS
    document = json.loads((Path(__file__).parents[2] / "webui" / "schema" / "config.schema.json").read_text())
    defs = document.get("$defs", {})

    def holds_secret(node: object, seen: frozenset = frozenset()) -> bool:
        if isinstance(node, list):
            return any(holds_secret(n, seen) for n in node)
        if not isinstance(node, dict):
            return False
        ref = node.get("$ref", "").removeprefix("#/$defs/")
        if ref:
            return ref not in seen and holds_secret(defs[ref], seen | {ref})
        properties = node.get("properties", {})
        return any(k.lower() in keys for k in properties) or any(
            holds_secret(node.get(k), seen) for k in ("items", "additionalProperties", "oneOf")
        ) or any(holds_secret(v, seen) for v in properties.values())

    return frozenset(name for name, rule in document["properties"].items() if holds_secret(rule))


#: Sections one reload applies together, so what is wrong in one may be told
#: under the name of the other; ``input`` is the name of the second pair.
_APPLIED_TOGETHER = (("output", "output_group"), ("event", "binary_sensor", "input"))


def entry_sections(name: str) -> str:
    """The sections, in words, where an entry told of under ``name`` may be."""
    group = next((group for group in _APPLIED_TOGETHER if name in group), (name,))
    return " or ".join(section for section in group if section != "input")
