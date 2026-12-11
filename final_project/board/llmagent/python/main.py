"""UNO Q app, Linux side: MQTT (WebSockets, public broker) <-> agent <-> Bridge <-> MCU.

Topics (agent/config.py):
  ME193/q/Julian/cmd     commands in; replies go back here unless a command names a topic
  ME193/q/Julian/status  retained JSON every 5 s and on every change; LWT {"online": false}
  ME193/q/Julian/robot/*  the Pi robot (CONTRACT.md): skill out, ack/heartbeat/skills/telemetry in,
                          brain_heartbeat out every 1 s, estop out on "stop"
Send "stop" to stop immediately (the robot too), "resume" to let a stopped robot move again,
"/status" for an immediate status.
"""

import json
import time

import paho.mqtt.client as mqtt
from paho.mqtt.packettypes import PacketTypes
from paho.mqtt.properties import Properties
from paho.mqtt.subscribeoptions import SubscribeOptions

from arduino.app_utils import App, Bridge

from agent import config as cfg
from agent.core import Agent
from agent.planner_llm import LLMPlanner
from agent.signing import load_key

client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"unoq-{cfg.NAME}-{int(time.time())}",
                     protocol=mqtt.MQTTv5, transport="websockets")
client.ws_set_options(path=cfg.BROKER_WS_PATH)


def bridge_call(name, *args):
    return Bridge.call(name, *args, timeout=cfg.BRIDGE_TIMEOUT_S)


QOS1 = (cfg.ROBOT_SKILL_TOPIC, cfg.ROBOT_ESTOP_TOPIC)    # must arrive; the Pi ignores duplicate ids


def publish(topic, payload, retain):
    client.publish(topic, payload, qos=1 if retain or topic in QOS1 else 0, retain=retain)


ROBOT_KEY = load_key()
print(f"[robot] shared secret {'loaded' if ROBOT_KEY else 'MISSING: robot skills will be refused'}", flush=True)
if cfg.PLANNER == "llm":
    agent = Agent(bridge_call, publish, planner=None, planner_name="llm", robot_key=ROBOT_KEY)
    agent.planner = LLMPlanner(agent.state)
else:
    agent = Agent(bridge_call, publish, robot_key=ROBOT_KEY)
ROBOT_IN = (cfg.ROBOT_ACK_TOPIC, cfg.ROBOT_HEARTBEAT_TOPIC, cfg.ROBOT_MANIFEST_TOPIC, cfg.ROBOT_TELEMETRY_TOPIC)


def on_connect(c, userdata, flags, reason_code, properties):
    if reason_code.is_failure:
        print(f"[mqtt] connect failed: {reason_code}", flush=True)
        return
    # noLocal: the broker never sends us our own publications (replies go to the cmd topic)
    c.subscribe([(cfg.CMD_TOPIC, SubscribeOptions(qos=1, noLocal=True))]
                + [(t, SubscribeOptions(qos=1 if t == cfg.ROBOT_ACK_TOPIC else 0, noLocal=True)) for t in ROBOT_IN])
    print(f"[mqtt] connected, subscribed to {cfg.CMD_TOPIC} and robot/{{ack,heartbeat,skills,telemetry}}", flush=True)
    agent.on_mqtt(True)
    agent.heartbeat()


def on_disconnect(c, userdata, flags, reason_code, properties):
    print(f"[mqtt] disconnected: {reason_code}", flush=True)
    agent.on_mqtt(False)


def on_message(c, userdata, msg):
    if msg.topic in ROBOT_IN:
        agent.on_robot_message(msg.topic, msg.payload, msg.retain)   # never blocks; acks go to the waiting step
        return
    decision, detail = agent.on_message(msg.topic, msg.payload)
    print(f"[mqtt] {decision}: {detail if detail else ''}"[:160], flush=True)


client.on_connect = on_connect
client.on_disconnect = on_disconnect
client.on_message = on_message
client.will_set(cfg.STATUS_TOPIC, json.dumps({"online": False, "name": cfg.NAME}), qos=1, retain=True)
client.reconnect_delay_set(min_delay=1, max_delay=10)

agent.start()
connect_props = Properties(PacketTypes.CONNECT)
connect_props.SessionExpiryInterval = 0
client.connect_async(cfg.BROKER_HOST, cfg.BROKER_PORT, keepalive=cfg.KEEPALIVE_S, clean_start=True, properties=connect_props)
client.loop_start()

_next_beat = 0.0
_next_brain = 0.0


def loop():
    global _next_beat, _next_brain
    now = time.monotonic()
    if now >= _next_brain:                  # to the Pi: it stops on its own if these stop for 3 s
        _next_brain = now + cfg.BRAIN_HEARTBEAT_S
        agent.brain_heartbeat()
    if now >= _next_beat:
        _next_beat = now + cfg.STATUS_PERIOD_S
        agent.heartbeat()
    time.sleep(0.1)


App.run(user_loop=loop)
