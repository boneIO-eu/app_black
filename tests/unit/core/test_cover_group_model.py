import pytest
from pydantic import ValidationError

from boneio.core.config.models import cover_groups
from boneio.core.config.yaml_util import validate_section

BONEIO = {"config_version": 7, "name": "test", "version": 1.1, "device_type": "24x16A"}


def test_cover_group_minimal_valid():
    group = cover_groups.CoverGroup.model_validate({"id": "parter", "covers": ["a", "b"]})
    assert group.show_in_ha is True


def test_cover_group_needs_two_covers():
    with pytest.raises(ValidationError):
        cover_groups.CoverGroup.model_validate({"id": "parter", "covers": ["a"]})


def test_cover_group_duplicate_member():
    with pytest.raises(ValidationError):
        cover_groups.CoverGroup.model_validate({"id": "parter", "covers": ["a", "a"]})


def test_cover_group_duplicate_ids():
    data = [{"id": "parter", "covers": ["a", "b"]}, {"id": "parter", "covers": ["c", "d"]}]
    assert validate_section("cover_group", data, BONEIO)


def test_cover_group_device_class_rejects_unknown():
    with pytest.raises(ValidationError):
        cover_groups.CoverGroup.model_validate({"id": "parter", "covers": ["a", "b"], "device_class": "fridge"})

