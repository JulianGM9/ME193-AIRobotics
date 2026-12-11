"""Skill specs: the single source of truth for names, args, limits and the manifest.

Only skills that are actually implemented are listed. Motion skills so far: stand,
sit, walk (balance-leg trot), wave, claw (only offered if fitted). More are added once each is tested on the hardware.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

from skillserver.contract import V, Reject

MANIFEST_VERSION = "0.2.0"
ANY = "any"
RESERVED = {"stop", "resume"}   # accepted as skills, never listed in the manifest (v0.2)


@dataclass
class Arg:
    type: str                      # "int" | "number" | "enum" | "bool"
    min: float | None = None
    max: float | None = None
    values: list[str] | None = None
    default: object = None         # None = required

    def check(self, name: str, v):
        t = self.type
        if t == "bool":
            if not isinstance(v, bool):
                raise Reject("bad_args", f"{name} must be true/false")
            return v
        if t == "enum":
            if v not in (self.values or []):
                raise Reject("bad_args", f"{name} must be one of {self.values}")
            return v
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise Reject("bad_args", f"{name} must be a number")
        if t == "int":
            if isinstance(v, float):
                if not v.is_integer():
                    raise Reject("bad_args", f"{name} must be a whole number")
                v = int(v)
        elif not math.isfinite(v):
            raise Reject("bad_args", f"{name} must be finite")
        if (self.min is not None and v < self.min) or (self.max is not None and v > self.max):
            raise Reject("bad_args", f"{name}={v} outside {self.min}..{self.max}")
        return v

    def describe(self) -> dict:
        d = {"type": self.type}
        if self.min is not None:
            d["min"] = self.min
        if self.max is not None:
            d["max"] = self.max
        if self.values is not None:
            d["values"] = self.values
        if self.default is not None:
            d["default"] = self.default
        return d


@dataclass
class SkillSpec:
    name: str
    description: str
    args: dict[str, Arg] = field(default_factory=dict)
    starts_from: list[str] = field(default_factory=lambda: [ANY])
    ends_in: str = "unchanged"
    max_duration_s: float = 1.0
    motion: bool = False           # motion skills run on the executor thread
    bus_power: bool = True         # needs the leg-servo supply (False: separately powered)
    hidden: bool = False           # dry-run self-test skills; not in the manifest

    def validate(self, args: dict) -> dict:
        unknown = set(args) - set(self.args)
        if unknown:
            raise Reject("bad_args", f"unknown args {sorted(unknown)}")
        out = {}
        for name, a in self.args.items():
            if name in args:
                out[name] = a.check(name, args[name])
            elif a.default is not None:
                out[name] = a.default
            else:
                raise Reject("bad_args", f"missing arg {name}")
        return out

    def describe(self) -> dict:
        return {"name": self.name, "description": self.description,
                "args": {k: a.describe() for k, a in self.args.items()},
                "max_duration_s": self.max_duration_s, "motion": self.motion,
                "starts_from": self.starts_from, "ends_in": self.ends_in}


BASE_SKILLS = [
    SkillSpec("get_state", "Report state, pose, joint angles, power, temperature and IMU."),
    SkillSpec("read_imu", "Report yaw/pitch/roll in degrees (error no_imu if none fitted)."),
    SkillSpec("stop", "Freeze and hold position now. Does not latch.", ends_in="stopped",
              max_duration_s=0.2),
    SkillSpec("resume", "Clear a stop or e-stop latch. Never moves the robot.",
              starts_from=["stopped", "estopped", "fault"], ends_in="idle"),
]

MOTION_SKILLS = [
    SkillSpec("stand", "Stand up on all five legs (sits first unless already sitting). "
              "No-op if already standing.", ends_in="stand", max_duration_s=25, motion=True),
    SkillSpec("sit", "Lower the body onto its belly: thighs up, then legs to rest. "
              "No-op if already sitting.", ends_in="sit", max_duration_s=12, motion=True),
    SkillSpec("walk", "Walk toward leg N (1-5): leg N skids as a balance leg, the other 4 step "
              "in diagonal pairs.",
              args={"toward_leg": Arg("int", 1, 5), "steps": Arg("int", 1, 10, default=4)},
              starts_from=["stand"], ends_in="stand", max_duration_s=45, motion=True),
    SkillSpec("wave", "Wave one leg: lift it as high as it goes and shake it side to side. "
              "From stand or sit.",
              args={"leg": Arg("int", 1, 5), "shakes": Arg("int", 1, 5, default=3)},
              starts_from=["stand", "sit"], ends_in="unchanged", max_duration_s=25,
              motion=True),
    SkillSpec("claw", "Open or close the soft claw. Closing keeps gripping until opened.",
              args={"action": Arg("enum", values=["open", "close"])},
              max_duration_s=5, motion=True, bus_power=False),
]

SELFTEST_SKILLS = [
    SkillSpec("selftest_sweep", "DRY-RUN ONLY: swing every leg +/-5 deg, for latency tests.",
              args={"cycles": Arg("int", 1, 20, default=3)}, max_duration_s=40,
              motion=True, hidden=True),
]


def registry(selftest: bool = False) -> dict[str, SkillSpec]:
    specs = BASE_SKILLS + MOTION_SKILLS + (SELFTEST_SKILLS if selftest else [])
    return {s.name: s for s in specs}


def manifest(specs: dict[str, SkillSpec], robot_info: dict) -> dict:
    return {"v": V, "version": MANIFEST_VERSION, "robot": robot_info,
            "skills": [s.describe() for n, s in specs.items()
                       if not s.hidden and n not in RESERVED]}


def check_manifest(m: dict) -> list[str]:
    """Problems with a manifest under the contract v0.2 limits (empty = OK)."""
    p = []
    skills = m.get("skills", [])
    if len(skills) > 12:
        p.append(f"{len(skills)} skills (max 12)")
    for s in skills:
        n = s["name"]
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,23}", n):
            p.append(f"bad name {n!r}")
        if n in RESERVED:
            p.append(f"{n} is reserved")
        if len(s["description"]) > 100:
            p.append(f"{n}: description {len(s['description'])} chars (max 100)")
        if not 0 < s["max_duration_s"] <= 60:
            p.append(f"{n}: max_duration_s {s['max_duration_s']} (must be in (0, 60])")
        if len(s["args"]) > 4:
            p.append(f"{n}: {len(s['args'])} args (max 4)")
        for an, a in s["args"].items():
            if a["type"] not in ("enum", "int", "number"):
                p.append(f"{n}.{an}: type {a['type']} not allowed")
            vals = a.get("values") or []
            if len(vals) > 8 or any(not re.fullmatch(r"[a-z0-9_]{1,16}", str(v)) for v in vals):
                p.append(f"{n}.{an}: bad enum values")
    return p
