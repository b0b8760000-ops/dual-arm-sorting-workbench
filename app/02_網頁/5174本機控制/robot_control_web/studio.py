"""工作站工作室（Studio）的後端：工作站配方、差異預覽、確認寫入、還原與帶速檔位。

設計原則
- 網站自己的配方存在 5174 根目錄的 ``studio_recipe.json``；08 已經會讀的欄位才寫進
  ``08_動態吸取/config.json``，而且只寫白名單欄位。
- 所有寫入都是「預覽 → 取得確認碼 → 帶確認碼寫入」。預覽後檔案若被別人改過，寫入會被拒絕。
- 寫 config.json 只替換數值本身（保留註解欄位、排版與順序），寫入前備份、寫入後比對：
  除了這次要改的欄位，其他內容必須完全相同，否則不寫。
- 不連線硬體、不啟動程式；這個模組只讀寫檔案。
"""

from __future__ import annotations

import copy
import csv
import hashlib
import json
import math
import re
import statistics
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from fastapi import HTTPException, Request

RECIPE_FILE = "studio_recipe.json"
HISTORY_FILE = "studio_history.json"
PRESETS_FILE = "belt_speed_presets.json"
TOKEN_TTL_S = 600
HISTORY_LIMIT = 60

# ----------------------------------------------------------------------------
# 白名單：網站可以寫進 08 config.json 的欄位（08 目前會讀取的欄位）
# kind: number / integer / boolean / number_or_null / arm_id / string_list / model_path
# ----------------------------------------------------------------------------
CONFIG_FIELDS: list[dict[str, Any]] = [
    {"path": "belt.speed_mm_s", "kind": "number", "min": 0.5, "max": 300},
    {"path": "belt.speed_tolerance_ratio", "kind": "number", "min": 0.02, "max": 0.5},
    {"path": "lanes[*].y_min_mm", "kind": "number", "min": -200, "max": 1000},
    {"path": "lanes[*].y_max_mm", "kind": "number", "min": -200, "max": 1000},
    {"path": "lanes[*].arm", "kind": "arm_id"},
    {"path": "lanes[*].priority", "kind": "integer", "min": 0, "max": 20},
    {"path": "camera.exposure", "kind": "number_or_null", "min": -13, "max": 0},
    {"path": "camera.roi", "kind": "roi", "min": 0, "max": 8192},
    {"path": "vision.product_sizes_mm.*", "kind": "number_pair", "min": 1, "max": 1000},
    {"path": "vision.model_path", "kind": "model_path"},
    {"path": "vision.products", "kind": "string_list"},
    {"path": "vision.defect_class", "kind": "class_name"},
    {"path": "vision.conf_threshold", "kind": "number", "min": 0.05, "max": 0.95},
    {"path": "vision.product_threshold", "kind": "number", "min": 0.05, "max": 0.95},
    {"path": "vision.defect_conf_by_product.*", "kind": "number", "min": 0.01, "max": 0.95},
    {"path": "vision.min_seen_frames", "kind": "integer", "min": 1, "max": 60},
    {"path": "vision.max_missing_frames", "kind": "integer", "min": 1, "max": 120},
    {"path": "vision.speed_window", "kind": "integer", "min": 2, "max": 120},
    {"path": "vision.shape_tolerance_ratio", "kind": "number", "min": 0.05, "max": 0.6},
    {"path": "vision.edge_margin_px", "kind": "integer", "min": 0, "max": 200},
    {"path": "vision.max_tilt_deg", "kind": "number", "min": 0, "max": 90},
    {"path": "vision.min_complete_frames", "kind": "integer", "min": 1, "max": 60},
    {"path": "vision.min_defect_frames", "kind": "integer", "min": 1, "max": 60},
    {"path": "vision.defect_ratio", "kind": "number", "min": 0.01, "max": 1},
    {"path": "vision.relink_max_gap_s", "kind": "number", "min": 0, "max": 10},
    {"path": "vision.relink_tolerance_mm", "kind": "number", "min": 0, "max": 200},
    {"path": "vision.save_item_images", "kind": "boolean"},
    {"path": "timing.lead_time_s", "kind": "number", "min": 0, "max": 10},
    {"path": "timing.lateral_move_s", "kind": "number", "min": 0, "max": 30},
    {"path": "timing.tie_window_s", "kind": "number", "min": 0, "max": 5},
    {"path": "timing.late_tolerance_s", "kind": "number", "min": 0, "max": 3},
    {"path": "timing.lock_before_s", "kind": "number", "min": 0, "max": 5},
    {"path": "timing.use_item_speed", "kind": "boolean"},
    {"path": "timing.item_speed_weight", "kind": "number", "min": 0, "max": 1},
    {"path": "timing.cycle_estimate_s", "kind": "number", "min": 1, "max": 180},
    {"path": "timing.skip_box_cycle_estimate_s", "kind": "number", "min": 0.5, "max": 60},
    {"path": "timing.vacuum_dwell_s", "kind": "number", "min": 0, "max": 5},
    {"path": "timing.stale_track_s", "kind": "number", "min": 0.5, "max": 30},
    {"path": "arms.*.enabled", "kind": "boolean"},
    {"path": "arms.*.travel_speed_mm_min", "kind": "integer", "min": 300, "max": 4800},
    {"path": "arms.*.descend_speed_mm_min", "kind": "integer", "min": 300, "max": 3000},
    {"path": "arms.*.heights_above_belt_mm.hover", "kind": "number", "min": 0, "max": 250},
    {"path": "arms.*.heights_above_belt_mm.safe", "kind": "number", "min": 0, "max": 250},
    {"path": "arms.*.heights_above_belt_mm.release", "kind": "number", "min": 0, "max": 250},
    {"path": "arms.*.heights_above_belt_mm.pick.*", "kind": "number", "min": 0, "max": 100},
    {"path": "arms.*.align_to_item", "kind": "boolean"},
    {"path": "arms.*.follow_belt", "kind": "boolean"},
    {"path": "arms.*.continuous_path", "kind": "boolean"},
    {"path": "arms.*.lift_forward_mm", "kind": "number", "min": 0, "max": 60},
    {"path": "arms.*.min_reach_radius_mm", "kind": "number", "min": 50, "max": 300},
]

RECIPE_SECTIONS = ("name", "scale", "arms", "cameras", "world", "lanes", "products", "rules",
                   "assignment", "lane_timing", "checklist", "verified", "layout", "planning", "notes")
ID_PATTERN = re.compile(r"^[A-Za-z0-9_\-]{1,40}$")


class StudioError(ValueError):
    """User-facing validation problem (shown in Traditional Chinese)."""


class StudioConflict(StudioError):
    """The files changed after the preview was made."""


# ----------------------------------------------------------------------------
# 路徑工具
# ----------------------------------------------------------------------------
_SEGMENT = re.compile(r"([^.\[\]]+)|\[(\d+|\*)\]")


def parse_path(path: str) -> list[str | int]:
    if not isinstance(path, str) or not path or len(path) > 160:
        raise StudioError("欄位路徑格式不正確。")
    segments: list[str | int] = []
    position = 0
    for match in _SEGMENT.finditer(path):
        gap = path[position:match.start()]
        if gap not in ("", "."):
            raise StudioError(f"欄位路徑格式不正確：{path}")
        position = match.end()
        key, index = match.groups()
        if key is not None:
            segments.append(key)
        else:
            segments.append("*" if index == "*" else int(index))
    if position != len(path) or not segments:
        raise StudioError(f"欄位路徑格式不正確：{path}")
    return segments


def format_path(segments: Iterable[str | int]) -> str:
    text = ""
    for segment in segments:
        text += f"[{segment}]" if isinstance(segment, int) else (("." if text else "") + segment)
    return text


def _matches(pattern: list[str | int], segments: list[str | int]) -> bool:
    if len(pattern) != len(segments):
        return False
    for expected, actual in zip(pattern, segments):
        if expected == "*":
            continue
        if expected != actual:
            return False
    return True


_COMPILED_FIELDS = [(parse_path(field["path"]), field) for field in CONFIG_FIELDS]


def field_spec(segments: list[str | int]) -> dict[str, Any] | None:
    for pattern, field in _COMPILED_FIELDS:
        if _matches(pattern, segments):
            return field
    return None


def get_at(value: Any, segments: list[str | int]) -> Any:
    for segment in segments:
        if isinstance(segment, int):
            if not isinstance(value, list) or segment >= len(value):
                raise KeyError(segment)
            value = value[segment]
        else:
            if not isinstance(value, dict) or segment not in value:
                raise KeyError(segment)
            value = value[segment]
    return value


def set_at(value: Any, segments: list[str | int], new: Any) -> None:
    for segment in segments[:-1]:
        value = value[segment]
    value[segments[-1]] = new


def flatten(value: Any, prefix: list[str | int] | None = None) -> dict[str, Any]:
    prefix = prefix or []
    if isinstance(value, dict) and value:
        result: dict[str, Any] = {}
        for key, child in value.items():
            result.update(flatten(child, prefix + [key]))
        return result
    if isinstance(value, list) and value and any(isinstance(item, (dict, list)) for item in value):
        result = {}
        for index, child in enumerate(value):
            result.update(flatten(child, prefix + [index]))
        return result
    return {format_path(prefix): value}


# ----------------------------------------------------------------------------
# 保留原檔排版的數值替換：用一個小型 JSON 掃描器找出某個值在文字中的位置
# ----------------------------------------------------------------------------
class _Scanner:
    def __init__(self, text: str):
        self.text = text
        self.spans: dict[tuple, tuple[int, int]] = {}

    def skip(self, i: int) -> int:
        while i < len(self.text) and self.text[i] in " \t\r\n﻿":
            i += 1
        return i

    def string_end(self, i: int) -> int:
        i += 1
        while i < len(self.text):
            char = self.text[i]
            if char == "\\":
                i += 2
                continue
            if char == '"':
                return i + 1
            i += 1
        raise StudioError("config.json 格式不正確（字串沒有結束）。")

    def value(self, i: int, path: tuple) -> int:
        i = self.skip(i)
        if i >= len(self.text):
            raise StudioError("config.json 格式不正確。")
        char = self.text[i]
        start = i
        if char == "{":
            i = self.skip(i + 1)
            if self.text[i] == "}":
                end = i + 1
            else:
                while True:
                    i = self.skip(i)
                    key_end = self.string_end(i)
                    key = json.loads(self.text[i:key_end])
                    i = self.skip(key_end)
                    if self.text[i] != ":":
                        raise StudioError("config.json 格式不正確（缺少冒號）。")
                    i = self.value(i + 1, path + (key,))
                    i = self.skip(i)
                    if self.text[i] == ",":
                        i += 1
                        continue
                    if self.text[i] == "}":
                        end = i + 1
                        break
                    raise StudioError("config.json 格式不正確（物件）。")
        elif char == "[":
            i = self.skip(i + 1)
            index = 0
            if self.text[i] == "]":
                end = i + 1
            else:
                while True:
                    i = self.value(i, path + (index,))
                    index += 1
                    i = self.skip(i)
                    if self.text[i] == ",":
                        i += 1
                        continue
                    if self.text[i] == "]":
                        end = i + 1
                        break
                    raise StudioError("config.json 格式不正確（陣列）。")
        elif char == '"':
            end = self.string_end(i)
        else:
            match = re.compile(r"-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?|true|false|null").match(self.text, i)
            if not match:
                raise StudioError("config.json 格式不正確（數值）。")
            end = match.end()
        self.spans[path] = (start, end)
        return end


def _literal(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if value.is_integer() and abs(value) < 1e15:
            return str(int(value))
        return json.dumps(value)
    return json.dumps(value, ensure_ascii=False)


def replace_values(text: str, changes: Mapping[tuple, Any]) -> str:
    scanner = _Scanner(text)
    scanner.value(0, ())
    replacements = []
    for path, value in changes.items():
        if path not in scanner.spans:
            raise StudioError(f"config.json 沒有 {format_path(path)} 這個欄位。")
        start, end = scanner.spans[path]
        replacements.append((start, end, _literal(value)))
    for start, end, literal in sorted(replacements, reverse=True):
        text = text[:start] + literal + text[end:]
    return text


# ----------------------------------------------------------------------------
# 檔案工具
# ----------------------------------------------------------------------------
def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _digest(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except FileNotFoundError:
        return None


def _read_json(path: Path, fallback: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return copy.deepcopy(fallback)


def _write_atomic(path: Path, text: str) -> None:
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(text, encoding="utf-8")
    temporary.replace(path)


def _backup(path: Path, label: str) -> str | None:
    if not path.exists():
        return None
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    stem = "config" if path.name == "config.json" else path.stem
    candidate = path.with_name(f"{stem}.backup-{stamp}.json")
    counter = 1
    while candidate.exists():
        candidate = path.with_name(f"{stem}.backup-{stamp}-{counter}.json")
        counter += 1
    candidate.write_bytes(path.read_bytes())
    return str(candidate)


def _finite(value: Any) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


# ----------------------------------------------------------------------------
# 預設配方：第一次打開時由現有資料推算，使用者第一次寫入時才存檔
# ----------------------------------------------------------------------------
DEFAULT_RULES = {
    "multi_defect_single_pick": True,
    "late_policy": "skip",
    "undecided_policy": "ignore",
    "only_recognize_unassigned_lanes": True,
}


def default_recipe(config: Mapping[str, Any] | None, calibrations: Mapping[str, Any] | None,
                   camera_profile: Mapping[str, Any] | None) -> dict[str, Any]:
    config = config or {}
    arms_cfg = config.get("arms") if isinstance(config.get("arms"), dict) else {}
    names = {"right": "右手臂", "left": "左手臂"}
    arms = []
    for arm_id, value in arms_cfg.items():
        value = value if isinstance(value, dict) else {}
        arms.append({"id": arm_id, "name": names.get(arm_id, arm_id), "model": "WLKATA Mirobot",
                     "port": value.get("port"), "base": {"x": None, "y": None, "z": None, "yaw_deg": None},
                     "lanes": sorted(value.get("lanes", {}).keys()) if isinstance(value.get("lanes"), dict) else []})
    devices = (calibrations or {}).get("devices") if isinstance((calibrations or {}).get("devices"), dict) else {}
    labels = {}
    for row in (camera_profile or {}).get("cameras", []) if isinstance((camera_profile or {}).get("cameras"), list) else []:
        if isinstance(row, dict) and row.get("device_id"):
            labels[row["device_id"]] = row.get("display_name") or row.get("custom_name")
    main_device = (config.get("camera") or {}).get("device_id") if isinstance(config.get("camera"), dict) else None
    cameras = []
    for index, device_id in enumerate(devices.keys()):
        role = "detect" if device_id == main_device else "verify"
        cameras.append({"id": f"cam{index + 1}", "device_id": device_id,
                        "name": labels.get(device_id) or ("主辨識" if role == "detect" else f"回看鏡頭 {index + 1}"),
                        "role": role, "lanes": [], "fps": None})
    lanes = []
    for row in config.get("lanes", []) if isinstance(config.get("lanes"), list) else []:
        if isinstance(row, dict) and row.get("id"):
            lanes.append({"id": row["id"], "y_min_mm": row.get("y_min_mm"), "y_max_mm": row.get("y_max_mm"),
                          "enabled": True, "arm": row.get("arm"), "cameras": []})
    vision = config.get("vision") if isinstance(config.get("vision"), dict) else {}
    sizes = vision.get("product_sizes_mm") if isinstance(vision.get("product_sizes_mm"), dict) else {}
    product_names = {"eraser": "橡皮擦", "correction-tape": "立可帶"}
    products = [{"id": key, "name": product_names.get(key, key),
                 "size_mm": value if isinstance(value, list) else None, "thickness_mm": None,
                 "placement_tip": "素面朝上、瑕疵畫黑線" if key == "eraser" else ""}
                for key, value in sizes.items()]
    return {
        "version": 1, "name": "我的工作站", "saved": False,
        "scale": {"arms": len(arms), "cameras": len(cameras), "lanes": len(lanes), "products": len(products)},
        "arms": arms, "cameras": cameras,
        "world": {"x_direction": "順著皮帶往下游", "y_direction": "從右側鐵邊往內", "z_direction": "往上",
                  "ruler_reference": "右側鐵邊外緣", "confirmed": False},
        "lanes": lanes, "products": products, "rules": dict(DEFAULT_RULES),
        "assignment": {"mode": "by_lane"}, "lane_timing": {}, "checklist": {}, "verified": {},
        "layout": {"boxes": {}}, "planning": {"strategy": "balanced"}, "notes": "",
    }


def _validate_recipe_section(section: str, value: Any) -> None:
    if section not in RECIPE_SECTIONS:
        raise StudioError(f"配方沒有「{section}」這一區。")
    if section in ("name", "notes"):
        if not isinstance(value, str) or len(value) > (80 if section == "name" else 4000):
            raise StudioError("名稱或備註太長，或格式不正確。")
        return
    if section in ("arms", "cameras", "lanes", "products"):
        if not isinstance(value, list) or len(value) > 32:
            raise StudioError(f"{section} 必須是清單，且最多 32 項。")
        seen = set()
        for row in value:
            if not isinstance(row, dict) or not ID_PATTERN.match(str(row.get("id", ""))):
                raise StudioError(f"{section} 的每一項都需要英數代號（id）。")
            if row["id"] in seen:
                raise StudioError(f"{section} 的代號 {row['id']} 重複。")
            seen.add(row["id"])
        return
    if not isinstance(value, dict):
        raise StudioError(f"配方的「{section}」必須是物件。")
    if len(json.dumps(value, ensure_ascii=False)) > 200_000:
        raise StudioError(f"配方的「{section}」太大。")


# ----------------------------------------------------------------------------
# 主服務
# ----------------------------------------------------------------------------
class StudioService:
    def __init__(self, project_root: Path, dynamic_config_file: Path,
                 model_roots: Iterable[Path] = (), dynamic_running: Callable[[], bool] | None = None,
                 snapshot: Callable[[], dict] | None = None, models: Callable[[], list] | None = None):
        self.project_root = Path(project_root).resolve()
        self.config_path = Path(dynamic_config_file).resolve()
        self.recipe_path = self.project_root / RECIPE_FILE
        self.history_path = self.project_root / HISTORY_FILE
        self.presets_path = self.project_root / PRESETS_FILE
        self.model_roots = [Path(root).resolve() for root in model_roots] + [self.config_path.parent]
        self.dynamic_running = dynamic_running or (lambda: False)
        self.snapshot = snapshot
        self.models = models
        self._pending: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()

    # ---------------- 讀取 ----------------
    def _config(self) -> dict[str, Any] | None:
        try:
            value = json.loads(self.config_path.read_text(encoding="utf-8-sig"))
        except FileNotFoundError:
            return None
        return value if isinstance(value, dict) else None

    def recipe(self) -> dict[str, Any]:
        saved = _read_json(self.recipe_path, None)
        if isinstance(saved, dict):
            saved["saved"] = True
            return saved
        calibrations = _read_json(self.project_root / "overhead_measurement_calibrations.json", {})
        profile = _read_json(self.project_root / "camera_profile.json", {})
        return default_recipe(self._config(), calibrations, profile)

    def config_values(self) -> dict[str, Any]:
        config = self._config()
        if config is None:
            return {}
        values = {}
        for path, value in flatten(config).items():
            segments = parse_path(path)
            if any(isinstance(segment, str) and segment.startswith("_") for segment in segments):
                continue
            if field_spec(segments) is not None:
                values[path] = value
        # string_list values are flattened as lists already
        for pattern, field in _COMPILED_FIELDS:
            if field["kind"] == "string_list" and "*" not in pattern:
                try:
                    values[format_path(pattern)] = get_at(config, pattern)
                except KeyError:
                    pass
        return values

    def overview(self) -> dict[str, Any]:
        config = self._config()
        overview = {
            "recipe": self.recipe(),
            "config": {"found": config is not None, "path": str(self.config_path), "values": self.config_values(),
                       "arm_ids": sorted((config or {}).get("arms", {}).keys()) if config else [],
                       "lane_ids": [str(row.get("id")) for row in (config or {}).get("lanes", [])
                                    if isinstance(row, dict)] if config else [],
                       "product_ids": sorted(((config or {}).get("vision", {}).get("product_sizes_mm") or {}).keys())
                       if config else []},
            "fields": [{key: value for key, value in field.items()} for field in CONFIG_FIELDS],
            "presets": self.presets(),
            "history": self.history()[-12:],
            "dynamic_running": bool(self.dynamic_running()),
            "read_at_utc": _now(),
        }
        if self.models is not None:
            try:
                overview["models"] = [{"id": item.get("id"), "name": item.get("name"), "classes": item.get("classes") or [],
                                       "builtin": bool(item.get("builtin")), "path": str(item.get("path") or "")}
                                      for item in self.models()]
            except Exception as error:  # pragma: no cover - listing problems are shown, not fatal
                overview["models"] = []
                overview["models_error"] = str(error)
        if self.snapshot is not None:
            try:
                overview["workstation"] = self.snapshot()
            except Exception as error:  # pragma: no cover - defensive, snapshot reports its own errors
                overview["workstation"] = {"errors": [{"source": "workstation", "message": str(error)}]}
        return overview

    def history(self) -> list[dict[str, Any]]:
        value = _read_json(self.history_path, [])
        return value if isinstance(value, list) else []

    # ---------------- 驗證 ----------------
    def _check_value(self, config: Mapping[str, Any], segments: list[str | int], value: Any) -> Any:
        spec = field_spec(segments)
        label = format_path(segments)
        if spec is None or any(isinstance(segment, str) and segment.startswith("_") for segment in segments):
            raise StudioError(f"網站不能寫入 {label}。")
        try:
            current = get_at(config, segments)
        except KeyError:
            raise StudioError(f"config.json 沒有 {label}，網站不會自動新增欄位。") from None
        kind = spec["kind"]
        if kind == "boolean":
            if type(value) is not bool:
                raise StudioError(f"{label} 只能是開或關。")
            return value
        if kind in ("number", "integer", "number_or_null"):
            if value is None and kind == "number_or_null":
                return None
            if not _finite(value) or type(value) is bool:
                raise StudioError(f"{label} 需要數字。")
            if kind == "integer":
                if float(value) != int(value):
                    raise StudioError(f"{label} 需要整數。")
                value = int(value)
            if not spec["min"] <= value <= spec["max"]:
                raise StudioError(f"{label} 要在 {spec['min']}～{spec['max']} 之間。")
            if kind != "integer" and isinstance(value, int) and isinstance(current, float):
                value = float(value)
            return value
        if kind == "arm_id":
            arm_ids = set((config.get("arms") or {}).keys())
            if value not in arm_ids:
                raise StudioError(f"{label} 只能選已設定的手臂：{'、'.join(sorted(arm_ids))}。")
            return value
        if kind == "string_list":
            sizes = ((config.get("vision") or {}).get("product_sizes_mm") or {})
            if (not isinstance(value, list) or not value or len(value) > 16
                    or not all(isinstance(item, str) and item.strip() for item in value)):
                raise StudioError(f"{label} 需要至少一個類別名稱。")
            if len(set(value)) != len(value):
                raise StudioError(f"{label} 有重複的名稱。")
            missing = [item for item in value if item not in sizes]
            if missing:
                raise StudioError(f"這些產品還沒有尺寸資料，08 會無法判斷完整形狀：{'、'.join(missing)}。")
            return value
        if kind == "roi":
            if (not isinstance(value, list) or len(value) != 4 or not all(type(item) is int for item in value)
                    or not all(spec["min"] <= item <= spec["max"] for item in value)):
                raise StudioError(f"{label} 需要 4 個整數像素值（左、上、右、下）。")
            if not (value[0] < value[2] and value[1] < value[3]):
                raise StudioError(f"{label} 的右邊要大於左邊、下邊要大於上邊。")
            return value
        if kind == "number_pair":
            if (not isinstance(value, list) or len(value) != 2 or not all(_finite(item) and type(item) is not bool for item in value)
                    or not all(spec["min"] <= item <= spec["max"] for item in value)):
                raise StudioError(f"{label} 需要長、寬兩個數字（{spec['min']}～{spec['max']} mm）。")
            return value
        if kind == "class_name":
            if not isinstance(value, str) or not value.strip() or len(value) > 80:
                raise StudioError(f"{label} 需要一個類別名稱。")
            return value
        if kind == "model_path":
            if not isinstance(value, str) or not value.lower().endswith(".pt"):
                raise StudioError("模型檔必須是 .pt 檔。")
            candidate = Path(value)
            resolved = (candidate if candidate.is_absolute() else self.config_path.parent / candidate).resolve()
            if not resolved.is_file():
                raise StudioError("找不到這個模型檔。")
            if not any(resolved.is_relative_to(root) for root in self.model_roots):
                raise StudioError("只能選網站模型資料夾或 08 資料夾裡的模型。")
            return value
        raise StudioError(f"{label} 的類型不支援。")  # pragma: no cover

    # ---------------- 預覽 ----------------
    def preview(self, payload: Mapping[str, Any], *, undo_of: str | None = None) -> dict[str, Any]:
        config_changes = payload.get("config") or {}
        recipe_changes = payload.get("recipe") or {}
        reason = str(payload.get("reason") or "")[:200]
        if not isinstance(config_changes, Mapping) or not isinstance(recipe_changes, Mapping):
            raise StudioError("變更格式不正確。")
        if not config_changes and not recipe_changes:
            raise StudioError("沒有要寫入的變更。")
        if len(config_changes) > 120:
            raise StudioError("一次變更太多欄位。")
        rows: list[dict[str, Any]] = []
        checked_config: dict[tuple, Any] = {}
        config = self._config()
        if config_changes:
            if config is None:
                raise StudioError(f"找不到動態吸取設定：{self.config_path}")
            for path, value in config_changes.items():
                segments = parse_path(path)
                checked = self._check_value(config, segments, value)
                old = get_at(config, segments)
                if old == checked and type(old) is type(checked):
                    continue
                checked_config[tuple(segments)] = checked
                rows.append({"target": "config", "path": format_path(segments), "old": old, "new": checked})
        recipe = self.recipe()
        checked_recipe: dict[str, Any] = {}
        for section, value in recipe_changes.items():
            _validate_recipe_section(section, value)
            old_flat = flatten(recipe.get(section), [section])
            new_flat = flatten(value, [section])
            changed = [key for key in sorted(set(old_flat) | set(new_flat)) if old_flat.get(key, "∅") != new_flat.get(key, "∅")]
            if not changed and recipe.get("saved"):
                continue
            checked_recipe[section] = copy.deepcopy(value)
            for key in changed[:40]:
                rows.append({"target": "recipe", "path": key, "old": old_flat.get(key), "new": new_flat.get(key)})
            if len(changed) > 40:
                rows.append({"target": "recipe", "path": f"{section}（另有 {len(changed) - 40} 項）", "old": None, "new": None})
        if not checked_config and not checked_recipe:
            raise StudioError("新數值和目前相同，不需要寫入。")
        token = uuid.uuid4().hex
        with self._lock:
            now = time.monotonic()
            self._pending = {key: item for key, item in self._pending.items() if item["expires"] > now}
            self._pending[token] = {
                "config": checked_config, "recipe": checked_recipe, "reason": reason, "undo_of": undo_of,
                "config_digest": _digest(self.config_path), "recipe_digest": _digest(self.recipe_path),
                "rows": rows, "expires": now + TOKEN_TTL_S,
            }
        return {"token": token, "changes": rows, "expires_in_s": TOKEN_TTL_S,
                "writes_config": bool(checked_config), "writes_recipe": bool(checked_recipe),
                "dynamic_running": bool(self.dynamic_running()), "reason": reason}

    # ---------------- 寫入 ----------------
    def apply(self, token: str, confirmed: bool) -> dict[str, Any]:
        if confirmed is not True:
            raise StudioError("寫入前需要確認。")
        with self._lock:
            pending = self._pending.pop(str(token), None)
            if pending is None or pending["expires"] < time.monotonic():
                raise StudioError("預覽已過期或不存在，請重新預覽。")
            if pending["config"] and _digest(self.config_path) != pending["config_digest"]:
                raise StudioConflict("動態吸取設定在預覽後被改動，請重新預覽再寫入。")
            if pending["recipe"] and _digest(self.recipe_path) != pending["recipe_digest"]:
                raise StudioConflict("工作站配方在預覽後被改動，請重新預覽再寫入。")
            result: dict[str, Any] = {"backups": {}, "changes": pending["rows"]}
            history_entry: dict[str, Any] = {"id": uuid.uuid4().hex[:12], "at": _now(), "reason": pending["reason"],
                                             "config": [], "recipe_before": {}, "recipe_after": {},
                                             "undo_of": pending["undo_of"], "undone": False}
            paths = [self.history_path]
            if pending["config"]:
                paths.append(self.config_path)
            if pending["recipe"]:
                paths.append(self.recipe_path)
            previous = {p: p.read_bytes() if p.exists() else None for p in paths}
            try:
                if pending["config"]:
                    original_text = self.config_path.read_text(encoding="utf-8")
                    original = json.loads(original_text)
                    updated_text = replace_values(original_text, pending["config"])
                    updated = json.loads(updated_text)
                    expected = copy.deepcopy(original)
                    for segments, value in pending["config"].items():
                        set_at(expected, list(segments), value)
                    if updated != expected:
                        raise StudioError("寫入檢查失敗：其他欄位可能被影響，已取消寫入。")
                    result["backups"]["config"] = _backup(self.config_path, "config")
                    _write_atomic(self.config_path, updated_text)
                    if json.loads(self.config_path.read_text(encoding="utf-8")) != expected:
                        raise StudioError("寫入後讀回的內容不一致，請用備份還原。")  # pragma: no cover
                    history_entry["config"] = [{"path": format_path(list(segments)), "old": get_at(original, list(segments)),
                                                "new": value} for segments, value in pending["config"].items()]
                if pending["recipe"]:
                    recipe = self.recipe()
                    for section in pending["recipe"]:
                        history_entry["recipe_before"][section] = copy.deepcopy(recipe.get(section))
                    recipe.update(copy.deepcopy(pending["recipe"]))
                    history_entry["recipe_after"] = copy.deepcopy(pending["recipe"])
                    recipe["saved"] = True
                    recipe["updated_at_utc"] = _now()
                    recipe["scale"] = {**(recipe.get("scale") or {}),
                                       **{key: len(recipe.get(key) or []) for key in ("arms", "cameras", "lanes", "products")}}
                    result["backups"]["recipe"] = _backup(self.recipe_path, "recipe")
                    _write_atomic(self.recipe_path, json.dumps(recipe, ensure_ascii=False, indent=2))
                history = self.history()
                if pending["undo_of"]:
                    for entry in history:
                        if entry.get("id") == pending["undo_of"]:
                            entry["undone"] = True
                history.append(history_entry)
                _write_atomic(self.history_path, json.dumps(history[-HISTORY_LIMIT:], ensure_ascii=False, indent=2))
                result.update({"applied": True, "history_id": history_entry["id"],
                               "dynamic_running": bool(self.dynamic_running())})
                return result

            except Exception as cause:
                failed = []
                for path, before in previous.items():
                    try:
                        if before is None:
                            path.unlink(missing_ok=True)
                        elif not path.exists() or path.read_bytes() != before:
                            temp = path.with_suffix(".rollback-" + uuid.uuid4().hex)
                            temp.write_bytes(before)
                            temp.replace(path)
                    except OSError:
                        failed.append(path.name)
                if failed:
                    raise StudioError("還原未完成，請停止操作並檢查 V3 備份：" + ", ".join(failed)) from cause
                raise

    def undo_preview(self) -> dict[str, Any]:
        entry = next((item for item in reversed(self.history())
                      if not item.get("undone") and not item.get("undo_of")), None)
        if entry is None:
            raise StudioError("沒有可以還原的變更。")
        payload = {"config": {row["path"]: row["old"] for row in entry.get("config", [])},
                   "recipe": {section: value for section, value in entry.get("recipe_before", {}).items()
                              if value is not None},
                   "reason": f"還原 {entry.get('at', '')} 的變更"}
        result = self.preview(payload, undo_of=entry["id"])
        result["undo_of"] = entry["id"]
        return result

    # ---------------- 帶速檔位 ----------------
    def presets(self) -> list[dict[str, Any]]:
        value = _read_json(self.presets_path, [])
        return value if isinstance(value, list) else []

    def save_preset(self, payload: Mapping[str, Any]) -> list[dict[str, Any]]:
        name = str(payload.get("name") or "").strip()
        speed = payload.get("speed_mm_s")
        if not name or len(name) > 40:
            raise StudioError("請輸入 1～40 字的檔位名稱。")
        if not _finite(speed) or not 0.5 <= speed <= 300:
            raise StudioError("帶速要在 0.5～300 mm/s 之間。")
        presets = self.presets()
        preset_id = str(payload.get("id") or "") or uuid.uuid4().hex[:10]
        row = {"id": preset_id, "name": name, "speed_mm_s": round(float(speed), 3),
               "note": str(payload.get("note") or "")[:200], "source": str(payload.get("source") or "手動")[:60],
               "saved_at_utc": _now()}
        presets = [item for item in presets if item.get("id") != preset_id] + [row]
        if len(presets) > 30:
            raise StudioError("檔位最多 30 個，請先刪除不用的。")
        _write_atomic(self.presets_path, json.dumps(presets, ensure_ascii=False, indent=2))
        return presets

    def delete_preset(self, preset_id: str) -> list[dict[str, Any]]:
        presets = [item for item in self.presets() if item.get("id") != preset_id]
        _write_atomic(self.presets_path, json.dumps(presets, ensure_ascii=False, indent=2))
        return presets

    # ---------------- 運轉紀錄 ----------------
    def _csv_rows(self, name: str) -> list[dict[str, str]]:
        path = self.config_path.parent / name
        try:
            with path.open(encoding="utf-8-sig", newline="") as handle:
                return list(csv.DictReader(handle))
        except FileNotFoundError:
            return []

    def speed_from_run(self, limit: int = 30) -> dict[str, Any]:
        """Estimate belt speed from items the camera already measured (vision_result.csv)."""
        config = self._config() or {}
        belt = config.get("belt") or {}
        configured = belt.get("speed_mm_s")
        tolerance = belt.get("speed_tolerance_ratio", 0.15)
        samples = []
        for row in self._csv_rows("vision_result.csv"):
            raw = row.get("full_speed_mm_s") or row.get("speed_mm_s")
            try:
                speed = float(raw)
            except (TypeError, ValueError):
                continue
            if math.isfinite(speed) and speed > 0:
                samples.append({"event_id": row.get("event_id"), "timestamp": row.get("timestamp"),
                                "product": row.get("product"), "lane": row.get("lane"), "speed_mm_s": round(speed, 3)})
        samples = samples[-max(1, min(int(limit), 200)):]
        speeds = [row["speed_mm_s"] for row in samples]
        median = statistics.median(speeds) if speeds else None
        outside = None
        if _finite(configured) and _finite(tolerance):
            outside = sum(1 for speed in speeds if abs(speed - configured) > configured * tolerance)
        return {"samples": samples, "count": len(speeds), "median_mm_s": median,
                "mean_mm_s": statistics.fmean(speeds) if speeds else None,
                "stdev_mm_s": statistics.stdev(speeds) if len(speeds) > 1 else None,
                "configured_mm_s": configured, "tolerance_ratio": tolerance, "outside_tolerance": outside}

    def records(self, limit: int = 300) -> dict[str, Any]:
        vision = self._csv_rows("vision_result.csv")
        arm = self._csv_rows("arm_result.csv")
        items: dict[str, dict[str, Any]] = {}
        order: list[str] = []
        for row in vision:
            key = row.get("event_id") or f"vision-{len(order)}"
            if key not in items:
                order.append(key)
            items[key] = {"event_id": key, "timestamp": row.get("timestamp"), "product": row.get("product"),
                          "verdict": row.get("status"), "lane": row.get("lane"),
                          "confidence": row.get("confidence"), "x_mm": row.get("x_mm"), "y_mm": row.get("y_mm"),
                          "speed_mm_s": row.get("full_speed_mm_s") or row.get("speed_mm_s"),
                          "frames": row.get("frames"), "complete_frames": row.get("complete_frames"),
                          "defect_frames": row.get("defect_frames"), "relinked": row.get("relinked"),
                          "arm": None}
        for row in arm:
            key = row.get("event_id") or f"arm-{len(order)}"
            if key not in items:
                order.append(key)
                items[key] = {"event_id": key, "timestamp": row.get("time"), "product": row.get("product"),
                              "verdict": None, "lane": row.get("lane")}
            items[key]["arm"] = {field: row.get(field) for field in (
                "time", "mode", "arm", "result", "reason", "fire_late_ms", "descend_done_s", "cycle_s",
                "lane_change_s", "align_offset_mm", "align_limited", "speed_used", "speed_source")}
        rows = [items[key] for key in order][-max(1, min(int(limit), 2000)):]
        return {"items": rows, "count": len(rows),
                "sources": {"vision": str(self.config_path.parent / "vision_result.csv"),
                            "arm": str(self.config_path.parent / "arm_result.csv")},
                "capabilities": {"defect_list_per_item": False, "multi_camera_evidence": False,
                                 "pickup_verification": False}}


# ----------------------------------------------------------------------------
# FastAPI 路由
# ----------------------------------------------------------------------------
def register_studio_routes(app, service: StudioService, read_json_object, to_http_error) -> None:
    def guard(call):
        try:
            return call()
        except StudioConflict as error:
            raise HTTPException(409, str(error)) from None
        except StudioError as error:
            raise HTTPException(400, str(error)) from None
        except HTTPException:
            raise
        except Exception as error:  # pragma: no cover - mapped by the app's own error helper
            raise to_http_error(error)

    @app.get("/api/studio/recipe")
    def studio_recipe():
        return guard(service.overview)

    @app.post("/api/studio/recipe/preview")
    async def studio_preview(request: Request):
        payload = await read_json_object(request)
        return guard(lambda: service.preview(payload))

    @app.post("/api/studio/recipe/apply")
    async def studio_apply(request: Request):
        payload = await read_json_object(request)
        return guard(lambda: {**service.apply(payload.get("token"), payload.get("confirmed")),
                              "overview": service.overview()})

    @app.post("/api/studio/recipe/undo-preview")
    async def studio_undo_preview(request: Request):
        await read_json_object(request)
        return guard(service.undo_preview)

    @app.get("/api/studio/belt-presets")
    def studio_presets():
        return {"presets": service.presets()}

    @app.post("/api/studio/belt-presets")
    async def studio_save_preset(request: Request):
        payload = await read_json_object(request)
        return guard(lambda: {"presets": service.save_preset(payload)})

    @app.post("/api/studio/belt-presets/delete")
    async def studio_delete_preset(request: Request):
        payload = await read_json_object(request)
        return guard(lambda: {"presets": service.delete_preset(str(payload.get("id") or ""))})

    @app.get("/api/studio/belt-speed/from-run")
    def studio_speed_from_run(limit: int = 30):
        return guard(lambda: service.speed_from_run(limit))

    @app.get("/api/studio/records")
    def studio_records(limit: int = 300):
        return guard(lambda: service.records(limit))
