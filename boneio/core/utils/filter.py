"""Filter class to adjust sensor values."""

from __future__ import annotations

import logging

_LOGGER = logging.getLogger(__name__)


FILTERS = {
    "offset": lambda x, y: x + y,
    "round": lambda x, y: round(x, int(y)),
    "multiply": lambda x, y: x * y if x else x,
    "filter_out": lambda x, y: None if x == y else x,
    "filter_out_greater": lambda x, y: None if x > y else x,
    "filter_out_lower": lambda x, y: None if x < y else x,
    "encode_temperature": lambda x, y: (int(x * y) << 1) | 1,
    # Sign-and-magnitude above a threshold: raw y+n reads as -n.
    "negative_above": lambda x, y: -(x - y) if x > y else x,
    # One bit of a status word: 1 or 0.
    "bit": lambda x, y: (int(x) >> int(y)) & 1,
    "firmware_version": lambda x, y: f"v{int(x) >> 8}.{int(x) & 0xFF}",
}


class Filter:
    _filters = []

    def _apply_filters(
        self, value: float | int | None, filters: list | None = None
    ) -> float | int | None:
        filters = filters if filters is not None else self._filters
        for filter in filters:
            for k, v in filter.items():
                if k not in FILTERS:
                    _LOGGER.warning(
                        "Filter %s doesn't exists. Fix it in config.", k
                    )
                    continue
                if value is None:
                    return None
                value = FILTERS[k](value, v)
        return value
