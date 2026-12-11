"""What the model may plan with right now: the board's own skills plus the robot's (from its manifest).

A Catalog is immutable. A planner request and the validation of its plan use one snapshot,
so a manifest arriving halfway through can't mix two versions. Catalogs (the holder) swaps
in a new snapshot when the manifest's version changes and tells its listeners (the planner
re-warms its prompt cache).
"""

import threading

from . import config as cfg
from . import prompt
from .skills import LOCAL_SKILLS, plan_json_schema

EXTRA = ("matrix_flash", "countdown", "board_info", "weather")


def local_skills():
    if cfg.EXTRA_SKILLS:
        return dict(LOCAL_SKILLS)
    return {k: v for k, v in LOCAL_SKILLS.items() if k not in EXTRA}


class Catalog:
    def __init__(self, robot=(), manifest_version=None, warnings=()):
        self.local = local_skills()
        self.robot = {s.name: s for s in robot}
        self.skills = {**self.local, **self.robot}
        self.manifest_version = manifest_version
        self.warnings = list(warnings)
        self.version = f"robot-{manifest_version}" if manifest_version else "no-robot"
        self._schema = None
        self.digest = None

    @property
    def has_robot(self):
        return bool(self.robot)

    def get(self, name):
        return self.skills.get(name)

    def json_schema(self):
        if self._schema is None:
            self._schema = plan_json_schema(self.skills)
        return self._schema

    def messages(self, command):
        return prompt.messages(command, self)


class Catalogs:
    def __init__(self):
        self._lock = threading.Lock()
        self._current = Catalog()
        self._listeners = []

    def current(self):
        with self._lock:
            return self._current

    def on_change(self, fn):
        self._listeners.append(fn)

    def set_manifest(self, version, robot_skills, warnings=(), digest=None):
        """Returns True if this changed the catalog. Compared by content (digest), not just the
        version: a re-published manifest with the same version but new defaults must not be
        ignored (Stage 4 bench)."""
        with self._lock:
            if version is not None and (self._current.manifest_version, self._current.digest) == (version, digest):
                return False
            self._current = Catalog(robot_skills, version, warnings)
            self._current.digest = digest
            if digest:
                self._current.version += f"-{digest[:6]}"
            cat = self._current
        for fn in self._listeners:
            fn(cat)
        return True

    def clear_robot(self):
        with self._lock:
            if self._current.manifest_version is None:
                return False
            self._current = Catalog()
            cat = self._current
        for fn in self._listeners:
            fn(cat)
        return True
