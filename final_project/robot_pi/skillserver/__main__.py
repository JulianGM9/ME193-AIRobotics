"""Run the skill server.

    python -m skillserver --dry-run                  # no servos are touched
    python -m skillserver --dry-run --selftest-skills  # + hidden latency-test skill
    python -m skillserver                            # REAL hardware
    python -m skillserver --create-key               # make the shared HMAC key

ROCKY_DRY_RUN=1 in the environment also forces dry-run.
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys

from skillserver.contract import create_key
from skillserver.server import SkillServer, load_config


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--selftest-skills", action="store_true")
    ap.add_argument("--config")
    ap.add_argument("--create-key", action="store_true")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args()
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = load_config(a.config) if a.config else load_config()

    if a.create_key:
        try:
            p = create_key(cfg["security"]["key_file"])
        except FileExistsError:
            print("Key already exists; not overwriting.")
            return 1
        print(f"Created {p} (mode 600). Copy it to the UNO Q over a private channel "
              "(scp/USB), never over MQTT.")
        return 0

    dry = a.dry_run or os.environ.get("ROCKY_DRY_RUN") == "1"
    srv = SkillServer(cfg, dry_run=dry, selftest=a.selftest_skills)
    signal.signal(signal.SIGTERM, srv.request_quit)
    signal.signal(signal.SIGINT, srv.request_quit)
    srv.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
