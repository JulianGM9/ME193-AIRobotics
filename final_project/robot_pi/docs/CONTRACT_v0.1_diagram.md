# SHARED CONTRACT v0.1

Shared between the robot (Pi) side and the UNO Q side. Do not change on one side only:
any change is proposed, agreed, and copied to both.

```
You / anyone ──► ME193/q/Julian/cmd ──► UNO Q (LLM → plan → validate → sign)
                                            │  one skill at a time
                                            ▼
                         ME193/q/Julian/robot/skill ──► Pi (verify → validate → execute)
                                            ▲                 │
                ME193/q/Julian/robot/ack ───┘◄────────────────┘  accepted/started/done/error
                ME193/q/Julian/robot/heartbeat, /robot/skills (manifest)
UNO Q ──► reply topic named in the command ("I am done", yaw, etc.)
Anyone ──► ME193/q/Julian/robot/estop ──► Pi stops immediately (no LLM involved)
```
