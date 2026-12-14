"""Generate a SYNTHETIC ROS 2 MCAP 'customer recording' of a pallet AMR (no ROS install needed).

usage: python gen_recording.py <out.mcap> --scenario ramp_sag|sustained_low [--drive-status-v2]

ramp_sag      : 48 V pack at 19 %, 850 kg pallet, dock-plate ramp at ~40 s: pack voltage dips below 42.0 V
                for 140 ms (7 samples at 50 Hz) and recovers. The field firmware latched an undervoltage
                fault on the first low sample, so the recorded robot stops (odom -> 0, brake, fault 0x31);
                navigation keeps publishing its plan (/cmd_vel, /mission_phase).
sustained_low : control recording, pack at 6 %: voltage stays under 42.0 V for the whole ~6 s loaded ramp
                climb. Robot keeps driving in the recording (test track, stop logic log-only).
--drive-status-v2 : vendor 'firmware update' adds a field to DriveStatus (to test schema-change refusal).

All electrical numbers are an illustrative model, not measured data.
"""
import argparse
from pathlib import Path
import math
import random
import sys

from mcap_ros2.writer import Writer

SEP = "=" * 80 + "\n"
ap = argparse.ArgumentParser()
ap.add_argument("--msgs", default=str(Path(__file__).resolve().parent / "msgs"), help="ROS .msg definitions (default: recordings/msgs)")
ap.add_argument("out")
ap.add_argument("--scenario", choices=["ramp_sag", "sustained_low"], required=True)
ap.add_argument("--drive-status-v2", action="store_true")
a = ap.parse_args()


def msg(name):
    with open(f"{a.msgs}/{name.replace('/', '__')}.msg", encoding="utf-8") as f:
        return f.read()


def msgdef(main, deps=()):
    text = msg(main)
    for d in deps:
        text += "\n" + SEP + f"MSG: {d}\n" + msg(d)
    return text


HDR = ["std_msgs/Header", "builtin_interfaces/Time"]
DRIVE_V1 = ("# SameStop demo vendor drive controller status (synthetic)\n"
            "float32 motor_current_left   # A, phase-current estimate\n"
            "float32 motor_current_right  # A\n"
            "uint8 fault_code             # 0 = none, 0x31 = undervoltage latch\n"
            "bool brake_engaged\n")
DRIVE_V2 = DRIVE_V1 + "float32 controller_temp_c    # added in vendor firmware 2.0\n"
SAFETY = ("# SameStop demo safety laser scanner status (synthetic)\n"
          "uint8 active_field_set       # 1 travel empty, 2 travel loaded, 3 docking/ramp\n"
          "bool protective_field_violated\n"
          "bool warning_field_violated\n"
          "bool estop_pressed\n"
          "string scanner_state         # OK | CONTAMINATED | FAULT\n")
FORK = ("# SameStop demo fork/lift status (synthetic)\n"
        "float32 height_m\n"
        "float32 load_kg              # load cell estimate\n"
        "bool pallet_detected\n"
        "float32 lift_motor_current_a\n")

w = Writer(a.out)
s_twist = w.register_msgdef("geometry_msgs/msg/Twist", msgdef("geometry_msgs/Twist", ["geometry_msgs/Vector3"]))
s_odom = w.register_msgdef("nav_msgs/msg/Odometry", msgdef("nav_msgs/Odometry", HDR + [
    "geometry_msgs/PoseWithCovariance", "geometry_msgs/Pose", "geometry_msgs/Point", "geometry_msgs/Quaternion",
    "geometry_msgs/TwistWithCovariance", "geometry_msgs/Twist", "geometry_msgs/Vector3"]))
s_batt = w.register_msgdef("sensor_msgs/msg/BatteryState", msgdef("sensor_msgs/BatteryState", HDR))
s_str = w.register_msgdef("std_msgs/msg/String", "string data\n")
s_drv = w.register_msgdef("samestop_demo_msgs/msg/DriveStatus", DRIVE_V2 if a.drive_status_v2 else DRIVE_V1)
s_saf = w.register_msgdef("samestop_demo_msgs/msg/SafetyStatus", SAFETY)
s_fork = w.register_msgdef("samestop_demo_msgs/msg/ForkState", FORK)

w.add_metadata("samestop.provenance", {
    "synthetic": "true",
    "not_customer_data": "true",
    "generator": "samestop recordings/gen_recording.py",
    "scenario": a.scenario,
    "robot": "pallet AMR, 48 V Li-ion pack, 850 kg pallet (illustrative model)",
    "fault_model": "ramp sag: pack voltage < 42.0 V for 140 ms under ~170 A" if a.scenario == "ramp_sag"
    else "sustained low battery: pack voltage < 42.0 V under load for > 2 s",
    "electrical_numbers": "illustrative engineering estimates, not measured",
    "field_stop": "ramp_sag only: field firmware latched on the first sample < 42.0 V; drive cut 160 ms later (illustrative latency)",
    "modelled_on": "publicly reported behaviour: a single low battery reading acted on immediately as an undervoltage stop",
    "seed": "5 (ramp_sag), 6 (sustained_low)",
})

rng = random.Random(5 if a.scenario == "ramp_sag" else 6)
T0 = 1_765_440_000_000_000_000  # ns, arbitrary epoch for the synthetic recording
DT = 0.02  # 50 Hz base tick
N = int(90.0 / DT)
LOW = a.scenario == "sustained_low"
SOC0 = 0.06 if LOW else 0.19
R_PACK = 0.0225  # ohm (illustrative)
FIELD_STOP_LATENCY = 0.16  # s, field stop chain BMS -> CAN -> PLC -> drive power stage (illustrative)
CAP_AH = 105.0


def ocv(soc):
    return 42.4 + 16.8 * soc  # illustrative linear OCV around the operating point


def bump(t, t0, rise, flat, fall):
    """flat-top raised-cosine window 0..1"""
    if t < t0 or t > t0 + rise + flat + fall:
        return 0.0
    if t < t0 + rise:
        return 0.5 * (1 - math.cos(math.pi * (t - t0) / rise))
    if t <= t0 + rise + flat:
        return 1.0
    return 0.5 * (1 + math.cos(math.pi * (t - t0 - rise - flat) / fall))


def plan(t):
    """mission plan: (phase, cmd linear m/s, cmd angular rad/s, field set)"""
    if t < 15.0:
        return "TRAVEL_EMPTY", min(1.2, 0.5 * t), 0.0, 1
    if t < 20.0:
        return "PICK_APPROACH", max(0.0, 1.2 - 0.4 * (t - 15.0)) if t < 19.0 else 0.0, 0.0, 3
    if t < 34.0:
        return "PICK_LIFT", 0.0, 0.0, 3
    if t < 40.0:
        return "REVERSE_OUT", (-0.4 if t < 37.0 else 0.0), (0.5236 if t < 37.0 else 0.0), 3
    if t < 48.0:
        return "RAMP_CLIMB", min(0.8, 0.6 * (t - 40.0)), 0.0, 3
    if t < 85.0:
        return "TRAVEL_LOADED", min(1.0, 0.8 + 0.1 * (t - 48.0)), 0.0, 2
    return "DROP_APPROACH", max(0.0, 1.0 - 0.25 * (t - 85.0)), 0.0, 3


def pack_current(t, phase):
    """positive = discharge, A (illustrative profile, not physics)"""
    i = 8.0  # hotel load
    i += 62.0 * bump(t, 0.3, 0.5, 1.0, 0.7)  # accel empty
    if 2.0 < t < 15.0:
        i += 20.0
    i += 125.0 * bump(t, 24.0, 0.4, 0.7, 0.4)  # lift 850 kg -> dip to ~42.6 V (passes)
    i += 37.0 * bump(t, 34.2, 0.3, 2.3, 0.4)  # reverse out
    if 40.0 <= t < 46.0:  # ramp climb with 850 kg
        i += 87.0 * bump(t, 40.0, 0.1, 5.6, 0.3)
        i += 77.0 * bump(t, 40.14, 0.06, 0.12, 0.06)  # torque peak on the dock-plate lip
    if 46.0 <= t < 85.0:
        i += 50.0
    if t >= 85.0:
        i += 50.0 * max(0.0, 1 - (t - 85.0) / 4.0)
    return i


def fork(t):
    h = 0.08 + 0.17 * bump(t, 23.5, 2.5, 100.0, 1.0)  # lift to 0.25 m and hold
    load = 850.0 * bump(t, 24.2, 0.8, 100.0, 1.0)
    lift_i = 125.0 * bump(t, 24.0, 0.4, 0.7, 0.4)
    return h, load, t > 21.0, lift_i


stats = {"below42": [], "min_v": 99.0}
x = y = yaw = 0.0
v = 0.0
soc = SOC0
field_stop_t = None
mission_last = None
for k in range(N):
    t = k * DT
    phase, vcmd, wcmd, fset = plan(t)
    i_plan = pack_current(t, phase)
    stopped = field_stop_t is not None and t >= field_stop_t + FIELD_STOP_LATENCY - 1e-9
    i_pack = 8.0 if stopped else i_plan
    soc -= i_pack * DT / 3600.0 / CAP_AH
    volt = ocv(soc) - R_PACK * i_pack + rng.uniform(-0.02, 0.02)
    if volt < 42.0:
        stats["below42"].append(k)
    stats["min_v"] = min(stats["min_v"], volt)
    if a.scenario == "ramp_sag" and field_stop_t is None and volt < 42.0:
        field_stop_t = t  # field firmware latches undervoltage on the first low sample (the bug)
    # drive: actual speed follows cmd with lag, or brakes after a field stop
    if stopped:
        v = max(0.0, v - 2.0 * DT) if v > 0 else min(0.0, v + 2.0 * DT)
        wact = 0.0
    else:
        v += (vcmd - v) * min(1.0, DT / 0.3)
        wact = wcmd
    yaw += wact * DT
    x += v * math.cos(yaw) * DT
    y += v * math.sin(yaw) * DT
    j = lambda ms: int(rng.uniform(-ms, ms) * 1e6)  # noqa: E731  log-time jitter, ns
    base = T0 + k * 20_000_000
    sec_ns = lambda tns: {"sec": tns // 10**9, "nanosec": tns % 10**9}  # noqa: E731
    # /battery_state at 50 Hz: sampled at the tick, logged ~5 ms later, so always before the next tick
    tl = base + 5_000_000 + j(1)
    temp = 31.0 + 0.02 * t
    if 61.0 <= t < 61.08:
        temp = math.nan  # thermistor dropout glitch (4 samples)
    w.write_message("/battery_state", s_batt, {
        "header": {"stamp": sec_ns(base), "frame_id": "battery"}, "voltage": volt, "temperature": temp,
        "current": -i_pack, "charge": math.nan, "capacity": math.nan, "design_capacity": CAP_AH,
        "percentage": round(soc, 3), "power_supply_status": 2, "power_supply_health": 1,
        "power_supply_technology": 2, "present": True, "cell_voltage": [], "cell_temperature": [],
        "location": "main", "serial_number": "SYN-PACK-0001"}, tl)
    if k % 5 == 0:  # 10 Hz
        h, load, pal, lift_i = fork(t)
        w.write_message("/fork_state", s_fork, {"height_m": h, "load_kg": load, "pallet_detected": pal,
                                                "lift_motor_current_a": lift_i}, base + 8_000_000 + j(3))
        w.write_message("/safety_status", s_saf, {
            "active_field_set": fset, "protective_field_violated": False,
            "warning_field_violated": 16.0 <= t < 18.5,  # rack legs in warning field on approach
            "estop_pressed": False, "scanner_state": "OK"}, base + 9_000_000 + j(3))
    t_ms = k * 20
    if phase != mission_last or k % 50 == 0:  # on change + 1 Hz latch
        w.write_message("/mission_phase", s_str, {"data": phase}, base + 1_000_000 + j(1))
        mission_last = phase
    # 20 Hz: emit at ticks whose 50 ms slot starts in this 20 ms tick
    for slot_ms in range(t_ms, t_ms + 20):
        if slot_ms % 50 == 0:
            tl2 = T0 + slot_ms * 1_000_000 + 2_000_000 + j(2)
            w.write_message("/cmd_vel", s_twist, {"linear": {"x": vcmd, "y": 0.0, "z": 0.0},
                                                  "angular": {"x": 0.0, "y": 0.0, "z": wcmd}}, tl2)
            w.write_message("/odom", s_odom, {
                "header": {"stamp": sec_ns(T0 + slot_ms * 1_000_000), "frame_id": "odom"},
                "child_frame_id": "base_link",
                "pose": {"pose": {"position": {"x": x, "y": y, "z": 0.0},
                                  "orientation": {"x": 0.0, "y": 0.0, "z": math.sin(yaw / 2), "w": math.cos(yaw / 2)}},
                         "covariance": [0.0] * 36},
                "twist": {"twist": {"linear": {"x": v, "y": 0.0, "z": 0.0}, "angular": {"x": 0.0, "y": 0.0, "z": wact}},
                          "covariance": [0.0] * 36}}, tl2 + 1_000_000)
            ml = mr = (i_pack - 8.0 - fork(t)[3]) * 0.5 * 1.6  # phase-current estimate per motor
            drv = {"motor_current_left": max(0.0, ml), "motor_current_right": max(0.0, mr),
                   "fault_code": 0x31 if stopped else 0, "brake_engaged": bool(stopped)}
            if a.drive_status_v2:
                drv["controller_temp_c"] = 38.0
            w.write_message("/drive_status", s_drv, drv, tl2 + 1_500_000)
w.finish()

b = stats["below42"]
runs, cur = [], []
for k in b:
    if cur and k != cur[-1] + 1:
        runs.append(cur)
        cur = []
    cur.append(k)
if cur:
    runs.append(cur)
print(f"scenario={a.scenario} ticks={N} min_voltage={stats['min_v']:.3f} samples_below_42.0={len(b)}")
print("below-42.0 runs (first_tick,len,t_s):", [(r[0], len(r), round(r[0] * DT, 2)) for r in runs[:8]],
      "..." if len(runs) > 8 else "")
print("field_stop_t:", field_stop_t)
