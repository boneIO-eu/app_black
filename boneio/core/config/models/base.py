"""What every section model shares: how config.yaml reads a value, and its coercions."""

from __future__ import annotations

import functools
from pathlib import Path
from typing import Annotated, Any, ClassVar

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, TypeAdapter, model_serializer, model_validator
from pydantic_core import PydanticCustomError, PydanticUndefined

from boneio.core.config import coerce as _coercions
from boneio.core.utils import TimePeriod


def coerce(name: str):
    """One of boneio.core.config.coerce, as a pydantic validator."""
    method = getattr(_coercions, name)

    def run(value: Any) -> Any:
        # Any exception a coercion raises is the field's error: a coercion fed
        # the wrong type is a wrong value, not a crash.
        try:
            return method(value)
        except Exception as err:  # noqa: BLE001
            raise ValueError(str(err) or type(err).__name__) from None

    return run


_time_period = coerce("positive_time_period")


def _str_time_period(value: Any) -> Any:
    """``coerce: [str, positive_time_period]``."""
    return value if isinstance(value, TimePeriod) else _time_period(str(value))


def str_lower(value: Any) -> Any:
    """``coerce: [str, lower]``."""
    return str(value).lower()


Period = Annotated[TimePeriod, BeforeValidator(_time_period)]
StrPeriod = Annotated[TimePeriod, BeforeValidator(_str_time_period)]
Str = Annotated[str, BeforeValidator(str)]
"""``coerce: str``: anything but a null becomes its string."""

#: Marks a value read in any case; the panel's schema lists its spellings.
ANY_CASE = {"x-any-case": True}
#: Marks a value that may be written as a null; the panel's schema allows one.
NULL = {"x-null": True}


@functools.cache
def details() -> dict:
    """details.yaml: the longer explanation of fields and sections."""
    import yaml

    with open(Path(__file__).with_name("details.yaml"), encoding="utf-8") as f:
        return yaml.safe_load(f)


def with_details(schema: dict, cls: type) -> None:
    """A model's schema with the longer explanation of each field that has one.

    As ``markdownDescription``, label first: the config editor shows it on
    hover, and an agent reads it beside the label.
    """
    fields = details()["fields"]
    for name, prop in schema.get("properties", {}).items():
        text = next((fields[f"{base.__name__}.{name}"] for base in cls.__mro__
                     if f"{base.__name__}.{name}" in fields), None)
        if text:
            label = prop.get("description")
            prop["markdownDescription"] = f"{label}\n\n{text.rstrip()}" if label else text.rstrip()


def section(model: Any, description: str, **extra: Any) -> TypeAdapter:
    """The section's adapter, with the description of it the panel shows."""
    return TypeAdapter(Annotated[model, Field(description=description, json_schema_extra=extra or None)])


def refusal(kind: str, text: str, **context: Any) -> PydanticCustomError:
    """A ValueError that ``at_start`` tells from others by its kind, with what it needs to mend it."""
    return PydanticCustomError(kind, "{text}", {"text": text, **context})  # type: ignore[arg-type]


class Model(BaseModel):
    """Strict: no "yes" for a boolean, no 5 for a string."""

    model_config = ConfigDict(extra="ignore", strict=True, arbitrary_types_allowed=True, json_schema_extra=with_details)

    #: Fields whose null their coercion turns into a value (str() into "None",
    #: sun_offset into 0), as config.yaml has always read them; so such
    #: a field is not declared ``| None``, only defaults to None when absent.
    nullable: ClassVar[frozenset[str]] = frozenset()

    #: Fields whose null is the same as leaving them out, though they have no default.
    null_is_absent: ClassVar[frozenset[str]] = frozenset()

    @model_validator(mode="before")
    @classmethod
    def _read_nulls(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        fields = cls.model_fields
        refused = []
        for key in [k for k, v in data.items() if v is None and k in fields]:
            # A null is the field's default, as if it were missing; with no
            # default it is an error - unless a coercion makes something of it.
            if key in cls.nullable:
                continue
            field = fields[key]
            if (field.default not in (None, PydanticUndefined) or field.default_factory is not None
                    or key in cls.null_is_absent):
                data = {k: v for k, v in data.items() if k != key}
            else:
                refused.append(key)
        if refused:
            raise refusal("null_not_allowed", f"null value not allowed: {', '.join(sorted(refused))}", fields=sorted(refused))
        return cls._refuse_forbidden(data)

    @classmethod
    def _refuse_forbidden(cls, data: dict) -> dict:
        """Refuse fields this model may not carry; runs after nulls are read."""
        return data

    @model_serializer(mode="wrap")
    def _as_start_up_gives_it(self, handler: Any) -> Any:
        # A default is filled in, and nothing for a field without one: a null
        # left in would beat the default of a cfg.get("x", default).
        data = handler(self)
        return {k: v for k, v in data.items() if v is not None or k in self.model_fields_set}


def unique_explicit_ids(entries: list) -> list:
    """Refuse two entries with the same explicit ``id``; entries without one pass."""
    ids = [e.id for e in entries if e.id]
    if twice := [name for name in dict.fromkeys(ids) if ids.count(name) > 1]:
        raise refusal("ids_not_unique", f"Output IDs are not unique: {', '.join(twice)}.")
    return entries


def unique_resolved_ids(entries: list) -> list:
    """Refuse two entries that resolve to the same identifier (``resolve_id``).

    Identifiers are made from names when no ``id`` is given: two lights both
    called "Salon" in different rooms are an easy thing to write and produce
    one entity, with the second silently dropped at start-up.
    """
    from boneio.core.utils.naming import resolve_id

    seen: dict[str, int] = {}
    for index, entry in enumerate(entries):
        entry_id = resolve_id({"id": entry.id, "name": entry.name})
        if not entry_id:
            raise ValueError(f"Entry {index + 1} has no name to make an identifier from.")
        if entry_id in seen:
            raise ValueError(
                f"Entries {seen[entry_id] + 1} and {index + 1} both resolve to the identifier "
                f"{entry_id!r}. Names do not have to be unique, but what they are turned into "
                "does — give one of them an explicit 'id', or a name that differs by more than "
                "punctuation."
            )
        seen[entry_id] = index
    return entries
