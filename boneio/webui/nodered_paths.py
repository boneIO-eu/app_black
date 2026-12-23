"""Shared paths for diagnostics and Node-RED management."""

import os

NODERED_DIR = os.environ.get("NODERED_DIR", os.path.expanduser("~/docker/nodered"))
COMPOSE_FILE_PATH = os.path.join(NODERED_DIR, "docker-compose.yaml")
DATA_DIR = os.path.join(NODERED_DIR, "node-red", "data")
BACKUP_DIR = os.path.join(NODERED_DIR, "backups")
