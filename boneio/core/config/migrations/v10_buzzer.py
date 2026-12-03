"""Migration v10: a boneIO Black 1.1 gets its buzzer as an output.

The 1.1 board files map the buzzer (``boneio_output: buzzer``), but until 1.7
no 1.1 factory config listed it, so a controller set up earlier has no buzzer
in the panel or in Home Assistant. Its outputs get the entry the templates
now carry, at the end:

    - name: Buzzer
      boneio_output: buzzer
      output_type: switch
      restore_state: false

Only a 1.1 config with an ``output`` list is touched, and only when nothing in
it is already ``buzzer`` (by ``boneio_output`` or ``id``). A config without
outputs is the one waiting for the first-run wizard, whose template has it.

The entry is appended to the file holding the section, config.yaml or the
file it ``!include``s, so comments and ``!secret`` survive; the changed file
is copied to ``backups/<name>.pre-v10`` first, and an edit that does not read
back as intended is undone. A list written in flow style is left as it is.
"""

from __future__ import annotations

import logging
import shutil
from pathlib import Path

import yaml

from boneio.core.atomic_file import write_atomically
from boneio.core.config.migrations import register_migration
from boneio.core.config.migrations.v8_dead_entries import _block, _end_line, _section_roots

_LOGGER = logging.getLogger(__name__)

BUZZER = {"name": "Buzzer", "boneio_output": "buzzer", "output_type": "switch", "restore_state": False}
_LINES = ("- name: Buzzer", "  boneio_output: buzzer", "  output_type: switch", "  restore_state: false")


def needs_buzzer(doc: dict) -> bool:
    """Whether this is a 1.1 config with outputs and no buzzer among them."""
    boneio = doc.get("boneio")
    outputs = doc.get("output")
    if not isinstance(boneio, dict) or str(boneio.get("version")) != "1.1" or not isinstance(outputs, list):
        return False
    return not any(
        isinstance(o, dict) and "buzzer" in (str(o.get("boneio_output", "")).lower(), str(o.get("id", "")).lower())
        for o in outputs
    )


@register_migration(
    version=10,
    name="boneIO Black 1.1 gets its buzzer as an output",
    migrate_file=lambda config_file: _persist(config_file),
)
def migrate_v10_buzzer(doc: dict) -> dict:
    """Make the in-memory config what the files will hold after _persist."""
    if needs_buzzer(doc):
        doc["output"].append(dict(BUZZER))
        _LOGGER.warning("Config migration v10: the buzzer added to the outputs")
    return doc


def _appended(lines: list[str], node: yaml.Node) -> list[str] | None:
    """The lines with the buzzer after the last item of the block list at ``node``.

    None when ``node`` is not a non-empty block list.
    """
    if not isinstance(node, yaml.SequenceNode) or node.flow_style or not node.value:
        return None
    _, end = _block(lines, node.start_mark.line, _end_line(lines, node.end_mark))
    lines = list(lines)
    if not lines[end - 1].endswith("\n"):
        lines[end - 1] += "\n"
    indent = " " * node.start_mark.column
    return lines[:end] + ["\n"] + [f"{indent}{line}\n" for line in _LINES] + lines[end:]


def _persist(config_file: str) -> None:
    from boneio.core.config.yaml_util import load_yaml_file

    main = Path(config_file)
    doc = load_yaml_file(str(main))
    if not needs_buzzer(doc):
        return

    file, node = _section_roots(main).get("output", (None, None))
    text = file.read_text(encoding="utf-8") if file is not None else ""
    edited = _appended(text.splitlines(keepends=True), node) if node is not None else None
    if edited is None:
        _LOGGER.warning("Config migration v10: the buzzer needs adding to the outputs by hand")
        return

    backup = main.parent / "backups" / f"{file.name}.pre-v10"
    backup.parent.mkdir(exist_ok=True)
    shutil.copy2(file, backup)
    write_atomically(file, "".join(edited))
    try:
        applied = load_yaml_file(str(main)) == {**doc, "output": [*doc["output"], BUZZER]}
    except Exception:
        applied = False
    if not applied:
        # The file does not read back as intended: put it back and let the
        # controller run without the buzzer rather than on a broken file.
        write_atomically(file, text)
        _LOGGER.error("Config migration v10 did not apply cleanly; %s is as it was", file.name)
    else:
        _LOGGER.warning("Config migration v10 changed %s (copy in backups/)", file.name)
