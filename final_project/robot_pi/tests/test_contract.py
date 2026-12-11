"""Offline tests for CONTRACT v0.2: signing, replay, expiry, args, manifest.

    python -m unittest tests.test_contract
"""
import json
import time
import unittest

from skillserver.contract import Reject, Verifier, canonical, make_skill, sign
from skillserver.skills import Arg, SkillSpec, check_manifest, manifest, registry

KEY = b"k" * 64


class TestVector(unittest.TestCase):
    """The shared test vector from CONTRACT.md: both sides must produce this exactly."""

    def test_contract_vector(self):
        key = b"test-key-not-a-real-secret"
        msg = {"v": 1, "id": "00000000-0000-4000-8000-000000000000", "ts": 1796400000,
               "skill": "walk", "args": {"direction": "forward", "steps": 3, "speed": "slow"}}
        self.assertEqual(canonical(msg),
                         '{"args":{"direction":"forward","speed":"slow","steps":3},'
                         '"id":"00000000-0000-4000-8000-000000000000","skill":"walk",'
                         '"ts":1796400000,"v":1}')
        self.assertEqual(sign(key, msg),
                         "e2123ee7a91a502e3e54ba5f54bda1b93d5218bcb6bacae16cb19729ad2330f8")
        # and the Pi's verifier accepts it as received over the wire (any key order)
        v = Verifier(key, ts_window_s=10**10)
        wire = json.dumps({**msg, "sig": sign(key, msg)}, sort_keys=False).encode()
        self.assertEqual(v.verify_skill(wire)["skill"], "walk")


class TestVerifier(unittest.TestCase):
    def setUp(self):
        self.v = Verifier(KEY, ts_window_s=10, replay_ttl_s=600)

    def code(self, payload):
        with self.assertRaises(Reject) as cm:
            self.v.verify_skill(payload)
        return cm.exception.code

    def signed(self, msg):
        return json.dumps({**msg, "sig": sign(KEY, msg)}).encode()

    def test_valid(self):
        c = self.v.verify_skill(make_skill(KEY, "walk", {"steps": 2}, id="a"))
        self.assertEqual((c["id"], c["skill"], c["args"]), ("a", "walk", {"steps": 2}))

    def test_bad_sig(self):
        self.assertEqual(self.code(make_skill(b"z" * 64, "walk", id="b")), "bad_sig")

    def test_tampered(self):
        m = json.loads(make_skill(KEY, "walk", {"steps": 1}, id="c"))
        m["args"]["steps"] = 9
        self.assertEqual(self.code(json.dumps(m).encode()), "bad_sig")

    def test_missing_sig(self):
        m = json.loads(make_skill(KEY, "walk", id="c2"))
        del m["sig"]
        self.assertEqual(self.code(json.dumps(m).encode()), "bad_sig")

    def test_replay(self):
        env = make_skill(KEY, "walk", id="d")
        self.v.verify_skill(env)
        self.assertEqual(self.code(env), "replay")

    def test_time_window_10s(self):
        now = int(time.time())
        self.v.verify_skill(make_skill(KEY, "walk", id="e0", ts=now - 9))
        self.assertEqual(self.code(make_skill(KEY, "walk", id="e", ts=now - 30)), "expired")
        self.assertEqual(self.code(make_skill(KEY, "walk", id="f", ts=now + 30)), "expired")

    def test_shape(self):
        self.assertEqual(self.code(b"nope"), "bad_format")
        self.assertEqual(self.code(b"[]"), "bad_format")
        base = {"v": 1, "id": "g", "ts": int(time.time()), "skill": "x", "args": {}}
        self.assertEqual(self.code(self.signed({**base, "evil": 1})), "bad_format")
        self.assertEqual(self.code(self.signed({**base, "id": "g2", "v": 2})), "bad_format")
        no_v = {k: v for k, v in base.items() if k != "v"}
        self.assertEqual(self.code(self.signed({**no_v, "id": "g3"})), "bad_format")
        self.assertEqual(self.code(b"x" * 3000), "bad_format")

    def test_heartbeat(self):
        hb = {"v": 1, "ts": int(time.time())}
        self.v.verify_heartbeat(self.signed(hb))
        with self.assertRaises(Reject):
            self.v.verify_heartbeat(json.dumps(hb).encode())   # unsigned is dropped


class TestArgs(unittest.TestCase):
    spec = SkillSpec("walk", "", args={"steps": Arg("int", 1, 10),
                                       "speed": Arg("enum", values=["slow", "normal"],
                                                    default="normal"),
                                       "hold_s": Arg("number", 0, 5, default=0)})

    def bad(self, args):
        with self.assertRaises(Reject) as cm:
            self.spec.validate(args)
        self.assertEqual(cm.exception.code, "bad_args")

    def test_ok_and_defaults(self):
        self.assertEqual(self.spec.validate({"steps": 3}),
                         {"steps": 3, "speed": "normal", "hold_s": 0})
        self.assertEqual(self.spec.validate({"steps": 3.0})["steps"], 3)

    def test_rejects(self):
        for a in ({}, {"steps": 0}, {"steps": 11}, {"steps": 2.5}, {"steps": "3"},
                  {"steps": True}, {"steps": 2, "speed": "fast"}, {"steps": 2, "x": 1},
                  {"steps": 2, "hold_s": float("nan")}, {"steps": 2, "hold_s": float("inf")}):
            self.bad(a)


class TestManifest(unittest.TestCase):
    def test_v02_shape_and_limits(self):
        m = manifest(registry(), {"name": "rocky", "legs": 5, "dry_run": True, "imu": None})
        self.assertEqual(m["v"], 1)
        names = [s["name"] for s in m["skills"]]
        self.assertIn("stand", names)
        self.assertIn("sit", names)
        self.assertNotIn("stop", names)
        self.assertNotIn("resume", names)
        self.assertEqual(check_manifest(m), [])
        self.assertLessEqual(len(json.dumps(m)), 2048)
        motion = {s["name"]: s["motion"] for s in m["skills"]}
        self.assertEqual((motion["stand"], motion["sit"], motion["get_state"]), (True, True, False))


if __name__ == "__main__":
    unittest.main()
