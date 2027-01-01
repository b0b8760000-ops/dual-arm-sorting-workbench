"""Build a read-only draft for the left arm from its own measured data."""
from copy import deepcopy
from math import hypot, isfinite
import re
from typing import Mapping
import json
import hashlib
from datetime import datetime

LANES = ("L2", "L1")
PRODUCTS = {"eraser": "橡皮擦", "correction-tape": "立可帶"}
ALIGNMENT_DEFAULTS = {
    "align_to_item": True, "follow_belt": True, "continuous_path": True, "lift_forward_mm": 10,
}
AFFINE_KEYS = ("a11", "a12", "tx", "a21", "a22", "ty")


def apply_left_pick(path, expected_revision, left):
    original = path.read_bytes()
    if hashlib.sha256(original).hexdigest() != expected_revision:
        raise ValueError("設定已變更，請重新預覽後再套用。")
    text = original.decode("utf-8")
    config = json.loads(text)
    validate_enabled_left(config, left)
    expected = deepcopy(config)
    expected["arms"]["left"] = left
    start = re.search(r'"left"\s*:\s*\{', text).end() - 1
    end = start + json.JSONDecoder().raw_decode(text[start:])[1]
    updated = text[:start] + json.dumps(left, ensure_ascii=False, indent=6) + text[end:]
    if json.loads(updated) != expected:
        raise ValueError("寫入比對失敗，請重新預覽。")
    backup = path.with_name("config.backup-left-" + datetime.now().strftime("%Y%m%d-%H%M%S-%f") + ".json")
    backup.write_bytes(original)
    if path.read_bytes() != original:
        raise ValueError("設定已變更，請重新預覽後再套用。")
    temporary = path.with_name("config.left-apply.tmp")
    temporary.write_bytes(updated.encode("utf-8"))
    temporary.replace(path)
    return {"applied": True, "backup": str(backup), "motion_sent": False}


def number(value, label):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label}需為數值。")
    try:
        result = float(value)
    except OverflowError:
        raise ValueError(f"{label}需為有限數值。") from None
    if not isfinite(result):
        raise ValueError(f"{label}需為有限數值。")
    return result


def optional_number(value, label):
    return None if value is None else number(value, label)


def xy(value, label):
    if not isinstance(value, Mapping):
        raise ValueError(f"缺少 {label}。")
    return {axis: number(value.get(axis), f"{label} {axis.upper()}") for axis in ("x", "y")}


def validate_port(port, right_port):
    if not isinstance(port, str) or not re.fullmatch(r"COM[1-9]\d*", port.strip(), re.IGNORECASE):
        raise ValueError("請選擇已確認是左手臂的 COM 埠。")
    port = port.strip().upper()
    if isinstance(right_port, str) and port.casefold() == right_port.strip().casefold():
        raise ValueError("左手臂不能使用右手臂的 COM 埠。")
    return port


def lane_assignments(config):
    return {lane["id"]: lane for lane in config.get("lanes", [])
            if lane.get("arm") == "left" and lane.get("id") in LANES}


def left_pick_setup_defaults(config):
    assignments = lane_assignments(config)
    left = config["arms"]["left"]
    right = config["arms"]["right"]
    return {
        "assignments": {name: {key: assignments[name][key] for key in ("y_min_mm", "y_max_mm")}
                        for name in LANES if name in assignments},
        "alignment": {key: left.get(key, right.get(key, value)) for key, value in ALIGNMENT_DEFAULTS.items()},
        "travel_speed_mm_s": left.get("travel_speed_mm_min", right.get("travel_speed_mm_min", 1200)) / 60,
        "descend_speed_mm_s": left.get("descend_speed_mm_min", right.get("descend_speed_mm_min", 1200)) / 60,
        "saved": deepcopy(left),
        "boxes": PRODUCTS,
    }


def preview_left_pick(config, draft, model, poses):
    arms = config["arms"]
    pending = deepcopy(arms["left"])
    heights = draft.get("heights_above_belt_mm")
    if heights is not None:
        if not isinstance(heights, Mapping):
            raise ValueError("請填寫完整的離帶高度。")
        normalized = {key: number(heights.get(key), key) for key in ("hover", "safe", "release")}
        normalized["pick"] = {key: number(heights.get("pick", {}).get(key), key) for key in PRODUCTS}
        if any(not 0 < value <= 300 for value in [*normalized["pick"].values(), *[normalized[k] for k in ("hover", "safe", "release")]]):
            raise ValueError("離帶高度須大於 0 且不超過 300 mm。")
        pending["heights_above_belt_mm"] = normalized
    assignments = lane_assignments(config)
    missing = []
    derived = {}
    ranges = draft.get("lanes", {})
    if not isinstance(ranges, Mapping):
        raise ValueError("請提供 L2、L1 兩道的量測資料。")
    if model:
        coefficient = {key: number(model.get(key), f"左手臂示教模型 {key}") for key in AFFINE_KEYS}
        if abs(coefficient["a11"] * coefficient["a22"] - coefficient["a12"] * coefficient["a21"]) < 1e-8:
            raise ValueError("左手臂示教模型無法換算，請重新建立。")
        pending["world_x_slope"] = [coefficient["a11"], coefficient["a21"]]
        pending["world_y_slope"] = [coefficient["a12"], coefficient["a22"]]
    else:
        missing.append("左手臂示教模型")

    pick_x = optional_number(draft.get("pick_x_mm"), "吸取點世界 X")
    if pick_x is None:
        missing.append("吸取點世界 X")
    elif not 0 <= pick_x <= 1480:
        raise ValueError("吸取點世界 X 必須在輸送帶 0～1480 mm 範圍內。")
    pending["pick_x_mm"] = pick_x
    recorded_port = draft.get("port")
    if not recorded_port:
        missing.append("左手臂 COM 埠")
    else:
        pending["port"] = validate_port(recorded_port, arms["right"].get("port"))

    radius = optional_number(draft.get("min_reach_radius_mm"), "最小可達半徑")
    if radius is None:
        missing.append("左手臂最小可達半徑")
    elif not 0 < radius <= 300:
        raise ValueError("最小可達半徑須大於 0 且在 300 mm 內。")
    pending["min_reach_radius_mm"] = radius
    for kind in ("travel", "descend"):
        value = optional_number(draft.get(f"{kind}_speed_mm_s"), "左手臂速度")
        if value is None:
            missing.append("搬運速度" if kind == "travel" else "下降速度")
        elif not 1 <= value <= 100:
            raise ValueError("手臂速度須在 1～100 mm/s 內。")
        else:
            pending[f"{kind}_speed_mm_min"] = round(value * 60)

    for name in LANES:
        lane = ranges.get(name, {})
        if not isinstance(lane, Mapping):
            raise ValueError(f"請提供 {name} 的量測資料。")
        lo, hi = (optional_number(lane.get(key), f"{name} 滑道邊界") for key in ("y_min_mm", "y_max_mm"))
        center = None
        predicted = None
        if lo is None or hi is None:
            missing.append(f"{name} 世界 Y 範圍")
        else:
            bin_range = assignments.get(name)
            if not bin_range or not bin_range["y_min_mm"] <= lo < hi <= bin_range["y_max_mm"]:
                raise ValueError(f"{name} 的實測範圍須在目前辨識分道內。若已改滑道寬度，先核對辨識分道。")
            center = (lo + hi) / 2
            if model and pick_x is not None:
                a = coefficient
                predicted = {"x": a["a11"] * pick_x + a["a12"] * center + a["tx"],
                             "y": a["a21"] * pick_x + a["a22"] * center + a["ty"]}
        captured = lane.get("confirmed_xy")
        if captured is None:
            missing.append(f"{name} 實機對準十字")
        else:
            captured = xy(captured, f"{name} 十字實測")
        belt_z = optional_number(lane.get("belt_z"), f"{name} 皮帶面 Z")
        if belt_z is None:
            missing.append(f"{name} 皮帶面高度")
        if radius is not None and captured is not None:
            if hypot(captured["x"], captured["y"]) < radius:
                raise ValueError(f"{name} 實測十字比最小可達半徑更靠近底座，請核對。")
        derived[name] = {"world_y": center, "predicted_xy": predicted, "confirmed_xy": captured, "belt_z": belt_z}
        pending["lanes"][name] = {"world_y": center, **(captured or {}), "belt_z": belt_z}

    pending["ng_boxes"] = {}
    for product, title in PRODUCTS.items():
        pose = next((pose for pose in poses if pose.get("grid_id") == product.upper()), None)
        if pose is None:
            missing.append(f"{title}盒位")
        else:
            pending["ng_boxes"][product] = xy(pose.get("cartesian"), f"{title}盒位")

    flags = draft.get("alignment", {})
    if not isinstance(flags, Mapping):
        raise ValueError("請核對對準設定。")
    for flag, default in ALIGNMENT_DEFAULTS.items():
        value = flags.get(flag, pending.get(flag, default))
        if type(default) is bool and type(value) is not bool:
            raise ValueError(f"{flag} 需為開或關。")
        if flag == "lift_forward_mm":
            value = number(value, "斜升前進距離")
            if not 0 <= value <= 20:
                raise ValueError("斜升前進距離應在 0～20 mm。")
        pending[flag] = value
    pending.update(enabled=False, stage1_dry_verified=False,
                   lateral_move_at=arms["right"].get("lateral_move_at", "safe"))
    if not missing:
        validate_enabled_left(config, pending)
    return {"lanes": derived, "missing": missing, "arms_left": None if missing else pending}


def validate_enabled_left(config, left):
    """Fail before handing off hardware if an opted-in left arm is incomplete."""
    validate_port(left.get("port"), config["arms"]["right"].get("port"))
    pick_x = number(left.get("pick_x_mm"), "吸取點世界 X")
    if not 0 <= pick_x <= 1480:
        raise ValueError("左手臂吸取世界 X 超出輸送帶範圍。")
    if number(left.get("min_reach_radius_mm"), "左手臂最小可達半徑") <= 0:
        raise ValueError("左手臂最小可達半徑必須大於零。")
    for axis in ("world_x_slope", "world_y_slope"):
        values = left.get(axis)
        if not isinstance(values, list) or len(values) != 2:
            raise ValueError(f"缺少左手臂 {axis}。")
        for value in values:
            number(value, axis)
    assignments = lane_assignments(config)
    for name in LANES:
        lane = left.get("lanes", {}).get(name)
        xy(lane, name)
        number(lane.get("belt_z"), f"{name} 皮帶面 Z")
        y = number(lane.get("world_y"), f"{name} 道中心世界 Y")
        if name not in assignments or not assignments[name]["y_min_mm"] < y < assignments[name]["y_max_mm"]:
            raise ValueError(f"{name} 道中心超出辨識分道。")
    heights = left.get("heights_above_belt_mm", {})
    for label in ("hover", "safe", "release"):
        if number(heights.get(label), f"左手臂 {label} 高度") <= 0:
            raise ValueError(f"左手臂 {label} 高度必須大於零。")
    for product, title in PRODUCTS.items():
        xy(left.get("ng_boxes", {}).get(product), f"左手臂{title}盒位")
        if number(heights.get("pick", {}).get(product), f"{title}吸取高度") <= 0:
            raise ValueError(f"{title}吸取高度必須大於零。")
    for kind in ("travel", "descend"):
        if not 60 <= number(left.get(f"{kind}_speed_mm_min"), "手臂速度") <= 6000:
            raise ValueError("手臂速度須在 1～100 mm/s 內。")

