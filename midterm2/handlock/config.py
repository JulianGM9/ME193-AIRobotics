"""configs/config.yaml with `section.key=value` command-line overrides."""
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def load_config(overrides=(), path=ROOT / "configs" / "config.yaml"):
    cfg = yaml.safe_load(Path(path).read_text())
    for item in overrides:
        key, value = item.split("=", 1)
        section, name = key.split(".", 1)
        if name not in cfg.get(section, {}):
            raise KeyError(f"Unknown config key {key}")
        cfg[section][name] = yaml.safe_load(value)  # "40" -> 40, "[S01, S02]" -> list
    return cfg
