"""The Pi's skill manifest (retained on robot/skills) -> robot Skill objects.

The manifest arrives unsigned on a public topic, so it's parsed defensively: anything odd is
dropped (with a warning), never trusted. The Pi re-checks every command against its own limits,
so a forged manifest can't widen what the robot actually does; these checks keep junk and
injected text out of the model's prompt.

CONTRACT v0.2 arg types: {"type":"enum","values":[...]}, {"type":"int","min","max"},
{"type":"number","min","max"} ("float" accepted too), each with an optional "default" (no default
= required). Skills with "motion": false (get_state, read_imu) are kept out of the model's choices:
the UNO Q reports robot state and IMU itself, from the heartbeat and telemetry. Extra keys
(starts_from, ends_in, ...) are ignored.
"""

import json
import math
import re

from . import config as cfg
from .skills import LOCAL_SKILLS, Arg, Skill

NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,23}$")
VALUE_RE = re.compile(r"^[a-z0-9_]{1,16}$")
RESERVED = {"stop", "resume", "estop"}


class ManifestError(ValueError):
    pass


def _clean_text(s, n):
    s = "".join(c if 32 <= ord(c) < 127 else " " for c in str(s))
    return " ".join(s.split())[:n]


def _arg(sname, aname, spec):
    if not isinstance(spec, dict):
        raise ValueError(f"{sname}.{aname}: not an object")
    t = spec.get("type")
    default = spec.get("default")
    required = default is None
    if t == "enum":
        vals = spec.get("values")
        if not isinstance(vals, list) or not 1 <= len(vals) <= cfg.MANIFEST_MAX_ENUM \
                or not all(isinstance(v, str) and VALUE_RE.match(v) for v in vals):
            raise ValueError(f"{sname}.{aname}: bad enum values")
        if default is not None and default not in vals:
            raise ValueError(f"{sname}.{aname}: default not in values")
        return Arg("str", "", required=required, default=default, choices=tuple(vals))
    if t in ("int", "float", "number"):
        t = "int" if t == "int" else "float"
        lo, hi = spec.get("min"), spec.get("max")
        ok = all(isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) for x in (lo, hi))
        if not ok or lo > hi or (t == "int" and (lo != int(lo) or hi != int(hi))):
            raise ValueError(f"{sname}.{aname}: bad min/max")
        if default is not None and not (isinstance(default, (int, float)) and lo <= default <= hi):
            raise ValueError(f"{sname}.{aname}: bad default")
        return Arg(t, "", required=required, default=default, min=lo, max=hi, strict=True)
    raise ValueError(f"{sname}.{aname}: unsupported type {str(t)[:12]!r}")


def parse(payload):
    """(version, [robot Skill], [warnings], [query skill names left out]).
    Raises ManifestError if the whole thing is unusable."""
    if len(payload) > cfg.MAX_PAYLOAD_BYTES:
        raise ManifestError(f"manifest larger than {cfg.MAX_PAYLOAD_BYTES} bytes")
    try:
        m = json.loads(payload)
    except (ValueError, UnicodeDecodeError):
        raise ManifestError("manifest is not JSON")
    if not isinstance(m, dict) or m.get("v") != 1:
        raise ManifestError('manifest must be an object with "v":1')
    version = m.get("version")
    if not isinstance(version, str) or not re.match(r"^[0-9A-Za-z.+-]{1,20}$", version):
        raise ManifestError("manifest has no valid version")
    raw = m.get("skills")
    if not isinstance(raw, list):
        raise ManifestError("manifest has no skills list")
    skills, warnings, hidden = [], [], []
    for item in raw:
        try:
            if len(skills) + len(hidden) >= cfg.MANIFEST_MAX_SKILLS:
                raise ValueError(f"more than {cfg.MANIFEST_MAX_SKILLS} skills: the rest ignored")
            if not isinstance(item, dict):
                raise ValueError("skill is not an object")
            name = item.get("name")
            if not isinstance(name, str) or not NAME_RE.match(name):
                raise ValueError(f"bad skill name {str(name)[:24]!r}")
            if name in RESERVED or name in LOCAL_SKILLS or any(s.name == name for s in skills):
                raise ValueError(f"skill name {name!r} is reserved or already used")
            args = item.get("args", {})
            if not isinstance(args, dict) or len(args) > cfg.MANIFEST_MAX_ARGS:
                raise ValueError(f"{name}: args must be an object with at most {cfg.MANIFEST_MAX_ARGS} entries")
            parsed = {}
            for aname, spec in args.items():
                if not isinstance(aname, str) or not NAME_RE.match(aname):
                    raise ValueError(f"{name}: bad argument name {str(aname)[:24]!r}")
                parsed[aname] = _arg(name, aname, spec)
            dur = item.get("max_duration_s")
            if not isinstance(dur, (int, float)) or isinstance(dur, bool) \
                    or not 0 < dur <= cfg.MANIFEST_MAX_DURATION_S:
                raise ValueError(f"{name}: max_duration_s must be in (0, {cfg.MANIFEST_MAX_DURATION_S}]")
            desc = _clean_text(item.get("description", ""), cfg.MANIFEST_DESC_MAX) or name
            if item.get("motion", True) is False:
                hidden.append(name)
                continue
            skills.append(Skill(name, desc, parsed, run=None, robot=True, max_duration_s=float(dur)))
        except ValueError as e:
            warnings.append(str(e))
            if "the rest ignored" in str(e):
                break
    return version, skills, warnings, hidden
