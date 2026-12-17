"""The ``cover_group`` section: several covers driven as one.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import AfterValidator, BeforeValidator, Field

from boneio.core.config.models.base import Model, Str, section, unique_explicit_ids
from boneio.core.config.models.covers import CoverDeviceClass


def _distinct(members: list[str]) -> list[str]:
    if len(set(members)) != len(members):
        raise ValueError("A cover can be listed only once")
    return members


class CoverGroup(Model):
    # A null reads as "None", as config.yaml always has; see Model.nullable.
    nullable = frozenset({"id", "name"})

    id: Annotated[str, BeforeValidator(str), Field(pattern=r"^[a-z0-9_]+$")] = Field(description="Group ID")
    name: Str = Field(None, description="Display Name")
    covers: Annotated[list[str], Field(min_length=2), AfterValidator(_distinct)] = Field(
        description="IDs of the covers moved together: local or remote, not another group."
    )
    area: str | None = Field(None, description="Area/Room")
    device_class: CoverDeviceClass | None = Field(None, description="Device class to use in HA")
    show_in_ha: bool = Field(True, description="If you want you can disable discovering this group in HA.")


SECTION_ADAPTERS = {
    "cover_group": section(
        Annotated[list[CoverGroup], AfterValidator(unique_explicit_ids)],
        "https://boneio.eu/docs/black/configuration/cover_group \n List of covers driven as one. Every member "
        "has to be a cover defined in the cover section or a remote cover.",
    ),
}
