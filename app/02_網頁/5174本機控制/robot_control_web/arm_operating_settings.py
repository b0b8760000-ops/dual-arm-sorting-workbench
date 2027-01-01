"""Persistent per-arm settings used by the manual controller."""
from copy import deepcopy
from dataclasses import replace
import json
import math
from pathlib import Path
import re


def defaults(profile):
    return {
        "port": None, "directions": None,
        "default_speed": 20, "default_step": 5,
        "speed_max": profile.speed_limits[1], "step_max": profile.max_increment,
        "cartesian": {axis: list(bounds) for axis, bounds in profile.cartesian_limits.items()},
        "joints": {axis: list(bounds) for axis, bounds in profile.joint_limits.items()},
    }


def validate(value, profile):
    if not isinstance(value, dict) or set(value) != set(defaults(profile)):
        raise ValueError("請填寫完整的手臂操作設定。")
    result = deepcopy(value)
    port = result["port"]
    if port is not None:
        if not isinstance(port, str) or not re.fullmatch(r"COM[1-9]\d*", port.strip(), re.I):
            raise ValueError("請填入有效的 COM 埠。")
        result["port"] = port.strip().upper()
    directions = result["directions"]
    if directions is not None:
        if (not isinstance(directions, dict) or set(directions) != {"X", "Y", "Z"}
                or directions.get("X") not in ("+X", "-X", "+Y", "-Y")
                or directions.get("Y") not in ("+X", "-X", "+Y", "-Y")
                or directions.get("Z") not in ("+Z", "-Z")
                or directions["X"][1] == directions["Y"][1]):
            raise ValueError("XYZ 方向需完整，X、Y 須對應不同的水平軸。")
    def number(raw, name, lo=-math.inf, hi=math.inf):
        if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not math.isfinite(raw):
            raise ValueError(f"{name}須為有限數值。")
        if not lo <= raw <= hi:
            raise ValueError(f"{name}須在 {lo:g}～{hi:g} 內。")
        return raw
    number(result["speed_max"], "速度上限", 1, 100)
    number(result["step_max"], "步距上限", 0.1, 20)
    number(result["default_speed"], "預設速度", 1, result["speed_max"])
    number(result["default_step"], "預設步距", 0.1, result["step_max"])
    for field, hard_bounds in (("cartesian", profile.cartesian_limits), ("joints", profile.joint_limits)):
        if not isinstance(result[field], dict) or set(result[field]) != set(hard_bounds):
            raise ValueError("請填完整的座標及關節範圍。")
        for axis, hard in hard_bounds.items():
            bounds = result[field][axis]
            if not isinstance(bounds, list) or len(bounds) != 2:
                raise ValueError(f"{axis} 需填最小與最大值。")
            lo = number(bounds[0], axis)
            hi = number(bounds[1], axis)
            if lo >= hi:
                raise ValueError(f"{axis} 最小值須小於最大值。")
    return result


def read(path, profile):
    if not path.exists():
        return defaults(profile)
    return validate(json.loads(path.read_text(encoding="utf-8")), profile)


def effective_profile(profile, settings):
    return replace(profile,
                   speed_limits=(1, settings["speed_max"]),
                   max_increment=settings["step_max"],
                   cartesian_limits={axis: tuple(bounds) for axis, bounds in settings["cartesian"].items()},
                   joint_limits={axis: tuple(bounds) for axis, bounds in settings["joints"].items()})


def write(path: Path, settings):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        from datetime import datetime
        backup = path.with_name("operating_settings.backup-" + datetime.now().strftime("%Y%m%d-%H%M%S-%f") + ".json")
        backup.write_bytes(path.read_bytes())
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(settings, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    temporary.replace(path)
