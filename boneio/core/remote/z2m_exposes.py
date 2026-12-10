"""Parsing of Zigbee2MQTT ``<base>/bridge/devices`` into devices and entities.

Pure functions, no I/O. Invariants: parsing never raises on malformed input
(bad entries are skipped); the coordinator and devices without a definition
are never returned; every returned entity has a non-empty ``property``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

EntityKind = Literal[
    "switch", "light", "cover", "climate", "binary", "action",
    "numeric", "enum", "lock", "other",
]

_SPECIFIC = {"light", "switch", "cover", "lock", "climate", "fan"}
_CONTROLLABLE = {"switch", "light", "cover", "climate"}
_DIAGNOSTIC = {"linkquality", "battery", "voltage", "battery_low", "update_available"}
_SETTABLE = 2


@dataclass(frozen=True)
class Z2MEntity:
    ieee: str
    property: str
    kind: EntityKind
    access: int  # bit 1 = published, 2 = settable, 4 = gettable
    label: str
    unit: str | None = None
    value_on: Any = None
    value_off: Any = None
    values: tuple[str, ...] = ()
    value_min: float | None = None
    value_max: float | None = None
    value_step: float | None = None
    endpoint: str | None = None
    # light: ("brightness", "color_temp", "color"); cover: ("position", "tilt");
    # climate: names of its component properties
    features: tuple[str, ...] = ()

    @property
    def key(self) -> str:
        return f"{self.ieee}/{self.property}"

    @property
    def controllable(self) -> bool:
        return self.kind in _CONTROLLABLE and bool(self.access & _SETTABLE)

    @property
    def diagnostic(self) -> bool:
        return self.property in _DIAGNOSTIC


@dataclass(frozen=True)
class Z2MDevice:
    ieee: str
    friendly_name: str
    model: str | None
    vendor: str | None
    description: str | None
    entities: tuple[Z2MEntity, ...]


def _str(v: Any) -> str | None:
    return v if isinstance(v, str) and v else None


def _num(v: Any) -> float | None:
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _dicts(v: Any) -> list[dict]:
    return [x for x in v if isinstance(x, dict)] if isinstance(v, list) else []


def _entity(ieee: str, raw: dict, kind: str, prop: str, features: tuple[str, ...] = ()) -> Z2MEntity | None:
    access = raw.get("access")
    if isinstance(access, bool) or not isinstance(access, int):
        return None
    values = raw.get("values")
    return Z2MEntity(
        ieee=ieee,
        property=prop,
        kind=kind,  # type: ignore[arg-type]
        access=access,
        label=_str(raw.get("label")) or _str(raw.get("name")) or prop,
        unit=_str(raw.get("unit")),
        value_on=raw.get("value_on"),
        value_off=raw.get("value_off"),
        values=tuple(v for v in values if isinstance(v, str)) if isinstance(values, list) else (),
        value_min=_num(raw.get("value_min")),
        value_max=_num(raw.get("value_max")),
        value_step=_num(raw.get("value_step")),
        endpoint=_str(raw.get("endpoint")),
        features=features,
    )


def _feature_name(f: dict) -> str | None:
    name = _str(f.get("name"))
    return "color" if name in ("color_xy", "color_hs") else name


def _specific(ieee: str, raw: dict) -> list[Z2MEntity]:
    kind = raw["type"]
    feats = _dicts(raw.get("features"))
    endpoint = _str(raw.get("endpoint"))

    def with_ep(f: dict) -> dict:
        return {**f, "endpoint": f.get("endpoint") or endpoint}

    if kind == "climate":
        comps = [f for f in feats if _str(f.get("property"))]
        names = tuple(f["property"] for f in comps)
        out = []
        mode = next((f for f in comps if f["property"] == "system_mode"), None)
        if mode:
            e = _entity(ieee, with_ep(mode), "climate", "system_mode", names)
            if e:
                out.append(e)
        for f in comps:
            if _str(f.get("type")) == "numeric":
                e = _entity(ieee, with_ep(f), "numeric", f["property"])
                if e:
                    out.append(e)
        return out
    if kind not in _CONTROLLABLE | {"lock"}:
        e = _entity(ieee, raw, "other", _str(raw.get("property")) or "", ())
        return [e] if e and e.property else []
    state = next((f for f in feats if f.get("name") == "state" and _str(f.get("property"))), None)
    if not state:
        return []
    names = tuple(n for f in feats if f is not state and (n := _feature_name(f)))
    e = _entity(ieee, with_ep(state), kind, state["property"], names)
    return [e] if e else []


def _generic(ieee: str, raw: dict) -> list[Z2MEntity]:
    prop = _str(raw.get("property"))
    if not prop:
        return []
    typ = raw["type"]
    writable = isinstance(raw.get("access"), int) and bool(raw["access"] & _SETTABLE)
    if typ == "binary":
        kind = "other" if writable else "binary"
    elif typ == "numeric":
        kind = "numeric"
    elif typ == "enum":
        kind = "action" if raw.get("name") == "action" else "enum"
    else:
        kind = "other"
    e = _entity(ieee, raw, kind, prop)
    return [e] if e else []


def _entities(ieee: str, exposes: list) -> tuple[Z2MEntity, ...]:
    out: list[Z2MEntity] = []
    for raw in _dicts(exposes):
        try:
            typ = raw.get("type")
            if typ in _SPECIFIC:
                out.extend(_specific(ieee, raw))
            elif isinstance(typ, str):
                out.extend(_generic(ieee, raw))
            else:
                continue
        except Exception:  # one odd expose must not hide the device
            continue
    return tuple(out)


def parse_bridge_devices(payload: list[dict]) -> list[Z2MDevice]:
    """Devices with a definition, coordinator excluded; malformed items skipped."""
    out: list[Z2MDevice] = []
    for raw in payload if isinstance(payload, list) else []:
        if not isinstance(raw, dict):
            continue
        ieee, name = _str(raw.get("ieee_address")), _str(raw.get("friendly_name"))
        definition = raw.get("definition")
        if not ieee or not name or raw.get("type") == "Coordinator" or not isinstance(definition, dict):
            continue
        out.append(Z2MDevice(
            ieee=ieee,
            friendly_name=name,
            model=_str(definition.get("model")),
            vendor=_str(definition.get("vendor")),
            description=_str(definition.get("description")),
            entities=_entities(ieee, definition.get("exposes")),
        ))
    return out
