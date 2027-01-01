"""視覺觸發版：以 last.py 為底，多做三件事。

1. 每張影格把每件物品的「道別、編號、品項、OK/NG、mm 座標、拍攝時間、速度」
   用本機 UDP 送給 arm_picker.py（同一台電腦，不經過網路）
2. 物品離開畫面後照舊上傳 Render 網頁，並多帶 lane（第幾道）
3. 畫面上畫出分道線與吸取線，方便現場確認校正是否正確

原本的 last.py 沒有修改。

用法：
    python vision_trigger.py                 # 正常：相機 + 傳給手臂 + 上傳網頁
    python vision_trigger.py --no-upload     # 不上傳網頁（測試用）
    python vision_trigger.py --video 檔案.mp4  # 用錄好的影片代替相機
"""

import argparse
import csv
import json
import os
import queue
import socket
import threading
import time
import uuid
from datetime import datetime, timezone
from functools import partial
from pathlib import Path

import cv2
import requests

from dynamic_core import (BASE_DIR, SpeedEstimator, arrival_speed, box_world_size, find_relink, invert3, judge,
                          lane_for_y, lanes_from_config, load_config, load_homography, pixel_to_world,
                          predict_arrival, resolve_path, shape_matches, touches_edge)

OUTPUT_CSV = BASE_DIR / "vision_result.csv"
FAILED_JSONL = BASE_DIR / "failed_uploads.jsonl"


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def box_area(box):
    x1, y1, x2, y2 = box
    return max(0, x2 - x1) * max(0, y2 - y1)


def intersection_area(a, b):
    return box_area((max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])))


def apply_exposure(cap, exposure):
    """固定曝光（減少橡皮擦表面反光過曝）；None = 交給鏡頭自動曝光。

    DirectShow 的曝光值是 2 的次方秒數：-5 ≈ 1/32 秒、-7 ≈ 1/128 秒，數字越小越暗。
    """
    if exposure is None:
        cap.set(cv2.CAP_PROP_AUTO_EXPOSURE, 0.75)
        print("曝光：自動")
        return
    cap.set(cv2.CAP_PROP_AUTO_EXPOSURE, 0.25)      # 關掉自動曝光
    cap.set(cv2.CAP_PROP_EXPOSURE, float(exposure))
    print(f"曝光：固定 {float(exposure):g}（鏡頭回報 {cap.get(cv2.CAP_PROP_EXPOSURE):g}）")


def assign_defects(products, defects, thresholds=None, default_threshold=0.25):
    """每個 defect 只能分配給一件物品（與 last.py 相同）。

    thresholds：各產品自己的瑕疵信心門檻（例如橡皮擦較難認，門檻放低）。
    p["defect_conf"] 記下分到這件物品的最高瑕疵信心（不論有沒有過門檻），方便調門檻。
    """
    thresholds = thresholds or {}
    for p in products:
        p["has_defect"], p["defect_conf"] = False, 0.0
    for d in defects:
        candidates = []
        for p in products:
            covered = intersection_area(d["box"], p["box"]) / max(1, box_area(d["box"]))
            if covered >= 0.50:
                candidates.append((covered, p))
        if candidates:
            p = max(candidates, key=lambda x: x[0])[1]
            p["defect_conf"] = max(p["defect_conf"], d["conf"])
            if d["conf"] >= thresholds.get(p["name"], default_threshold):
                p["has_defect"] = True


def detector_before_tracking(predictor, defect_class_id, defects, origin=(0, 0)):
    """保留 YOLO 瑕疵框，讓 ByteTrack 只追蹤產品框。每次推論只送入一張影像。"""
    result = predictor.results[0]
    mask = result.boxes.cls == defect_class_id
    ax, ay = origin
    defects.clear()
    for x1, y1, x2, y2, confidence, _ in result.boxes[mask].data.cpu().tolist():
        rect = (int(x1) + ax, int(y1) + ay, int(x2) + ax, int(y2) + ay)
        defects.append({"box": rect, "conf": confidence})
    predictor.results[0] = result[~mask]


def relink_candidates(records, tid_key, active_tids, updated):
    # 先保留這一幀仍看得到的舊 ID，避免新 ID 先處理時接走它的紀錄。
    reserved = {tid_key[tid] for tid in active_tids if tid in tid_key}
    return {key: record for key, record in records.items() if key not in reserved and key not in updated}


class RenderSender(threading.Thread):
    """背景 HTTP 上傳（與 last.py 相同的做法），失敗會備份到 failed_uploads.jsonl。"""

    def __init__(self, api_url, api_key):
        super().__init__(daemon=True)
        self.api_url = api_url
        self.jobs = queue.Queue()
        self.ok = 0
        self.failed = 0
        self.session = requests.Session()
        self.session.headers.update({"x-device-key": api_key, "Content-Type": "application/json"})

    def run(self):
        while True:
            payload = self.jobs.get()
            try:
                if payload is None:
                    return
                self.upload(payload)
            finally:
                self.jobs.task_done()

    def upload(self, payload):
        for attempt in range(3):
            try:
                r = self.session.post(self.api_url, json=payload, timeout=(4, 10))
                if 200 <= r.status_code < 300:
                    self.ok += 1
                    return
                print(f"[Render 拒絕] HTTP {r.status_code}: {r.text[:300]}")
                if r.status_code < 500 and r.status_code != 429:
                    break
            except requests.RequestException as exc:
                print(f"[Render 網路異常] 第 {attempt + 1} 次：{exc}")
            if attempt < 2:
                time.sleep(1 + attempt * 2)
        self.failed += 1
        with FAILED_JSONL.open("a", encoding="utf-8") as f:
            f.write(json.dumps(payload, ensure_ascii=False) + "\n")


class ArmLink:
    """把追蹤結果用本機 UDP 送給 arm_picker.py；對方沒開也不會讓視覺卡住。"""

    def __init__(self, host, port):
        self.addr = (host, port)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sent = 0

    def send(self, message):
        try:
            self.sock.sendto(json.dumps(message, ensure_ascii=False).encode("utf-8"), self.addr)
            self.sent += 1
        except OSError:
            pass


def draw_world_line(frame, h_inv, p0, p1, color, label=None):
    try:
        a = pixel_to_world(h_inv, *p0)
        b = pixel_to_world(h_inv, *p1)
    except ArithmeticError:
        return
    a = tuple(int(round(v)) for v in a)
    b = tuple(int(round(v)) for v in b)
    cv2.line(frame, a, b, color, 1, cv2.LINE_AA)
    if label:
        cv2.putText(frame, label, (a[0] + 4, a[1] - 4), cv2.FONT_HERSHEY_SIMPLEX, 0.45, color, 1)


def main():
    parser = argparse.ArgumentParser(description="YOLO 視覺觸發：傳給手臂 + 上傳網頁")
    parser.add_argument("--config", default=None)
    parser.add_argument("--video", default=None, help="用影片檔代替相機")
    parser.add_argument("--no-upload", action="store_true", help="不上傳 Render")
    parser.add_argument("--stop-file", default=None, help="這個檔案出現時正常停止（5174 網頁的停止按鈕用）")
    args = parser.parse_args()
    stop_file = Path(args.stop_file) if args.stop_file else None

    cfg = load_config(args.config)
    vcfg, ccfg, rcfg = cfg["vision"], cfg["camera"], cfg["render"]
    lanes = lanes_from_config(cfg)
    pick_x_by_lane = {lane.id: cfg["arms"].get(lane.arm, {}).get("pick_x_mm") for lane in lanes}
    belt_speed = float(cfg["belt"]["speed_mm_s"])
    speed_tolerance = float(cfg["belt"].get("speed_tolerance_ratio", 0.15))
    timing = cfg.get("timing", {})
    item_speed_weight = float(timing.get("item_speed_weight", 0.5)) if timing.get("use_item_speed", True) is True else 0.0

    homography, calib_size = load_homography(resolve_path(ccfg["homography_file"]), ccfg.get("device_id"))
    h_inv = invert3(homography)
    want_w, want_h = int(ccfg["width"]), int(ccfg["height"])
    if calib_size[0] and (calib_size[0], calib_size[1]) != (want_w, want_h):
        raise SystemExit(f"config 的相機解析度 {want_w}x{want_h} 和校正時的 {calib_size[0]}x{calib_size[1]} 不同，"
                         "座標會算錯，請改成一致")

    upload = rcfg.get("enabled", True) and not args.no_upload
    api_key = os.getenv("DEVICE_API_KEY", "").strip()
    if upload and not api_key:
        raise SystemExit("要上傳網頁請先設定 DEVICE_API_KEY；只測試可加 --no-upload")

    from ultralytics import YOLO
    model_path = resolve_path(vcfg["model_path"])
    if not model_path.is_file():
        raise SystemExit(f"找不到 YOLO 模型：{model_path}")
    model = YOLO(str(model_path))
    names_by_id = model.names if isinstance(model.names, dict) else dict(enumerate(model.names))
    names = set(names_by_id.values())
    products_set = set(vcfg["products"])
    missing = (products_set | {vcfg["defect_class"]}) - names
    if missing:
        raise SystemExit(f"模型缺少類別 {missing}，模型類別為 {sorted(names)}")

    if args.video:
        cap = cv2.VideoCapture(args.video)
    else:
        cap = cv2.VideoCapture(int(ccfg["index"]), cv2.CAP_DSHOW)
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, want_w)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, want_h)
        apply_exposure(cap, ccfg.get("exposure"))
    if not cap.isOpened():
        raise SystemExit("攝影機無法開啟，請檢查 camera.index、USB 與是否被其他程式（例如 5174）占用")

    ok, frame = cap.read()
    if not ok:
        raise SystemExit("讀不到第一張影像")
    real_h, real_w = frame.shape[:2]
    if (real_w, real_h) != (want_w, want_h):
        raise SystemExit(f"相機實際解析度是 {real_w}x{real_h}，不是 {want_w}x{want_h}，座標會算錯。")

    print(f"鏡頭已開啟（{real_w}x{real_h}），辨識畫面在桌面視窗「YOLO -> Arm + Render」。"
          + ("會上傳 Render。" if upload else "不上傳 Render。"))
    session_id = uuid.uuid4().hex[:12]
    system_id = rcfg["system_id"]
    link = ArmLink(cfg["link"]["host"], int(cfg["link"]["port"]))
    sender = None
    if upload:
        sender = RenderSender(rcfg["api_url"], api_key)
        sender.start()

    pick_lines = sorted({float(a["pick_x_mm"]) for a in cfg["arms"].values()
                         if a.get("enabled") and a.get("pick_x_mm") is not None})
    ax, ay, bx, by = ccfg["roi"]
    defect_class_id = next(i for i, name in names_by_id.items() if name == vcfg["defect_class"])
    frame_defects = []
    model.add_callback("on_predict_postprocess_end",
                       partial(detector_before_tracking, defect_class_id=defect_class_id,
                               defects=frame_defects, origin=(ax, ay)))
    sizes = vcfg.get("product_sizes_mm") or {}
    shape_tol = float(vcfg.get("shape_tolerance_ratio", 0.2))
    edge_margin = int(vcfg.get("edge_margin_px", 5))
    max_tilt = float(vcfg.get("max_tilt_deg", 90))
    defect_thr = {k: float(v) for k, v in (vcfg.get("defect_conf_by_product") or {}).items()}
    # 模型要用最低的門檻偵測，各產品再用自己的門檻判斷
    detect_conf = min([0.10, float(vcfg["conf_threshold"]), float(vcfg["product_threshold"])] + list(defect_thr.values()))
    snap_dir = None
    if vcfg.get("save_item_images", True):
        snap_dir = BASE_DIR / "debug_items" / f"{datetime.now():%Y%m%d-%H%M%S}-{session_id}"
        snap_dir.mkdir(parents=True, exist_ok=True)
    min_complete = int(vcfg.get("min_complete_frames", 5))
    min_defect = int(vcfg.get("min_defect_frames", 3))
    defect_ratio = float(vcfg.get("defect_ratio", 0.25))
    relink_gap = float(vcfg.get("relink_max_gap_s", 1.5))
    relink_tol = float(vcfg.get("relink_tolerance_mm", 25))
    # records：一件物品一筆（key = event_id）。追蹤編號換了會用 tid_key 接回同一筆。
    records, tid_key, finished_tids, rows = {}, {}, set(), []
    frame_no, total_ok, total_ng, total_undecided = 0, 0, 0, 0
    last_heartbeat = 0.0

    def finish_record(key):
        nonlocal total_ok, total_ng, total_undecided
        r = records.pop(key)
        for tid in [t for t, k in tid_key.items() if k == key]:
            del tid_key[tid]
            finished_tids.add(tid)
        status = judge(r["complete"], r["defect"], min_complete, min_defect, defect_ratio)
        if r["seen"] < vcfg["min_seen_frames"]:
            status = "UNDECIDED"
        # 整件跑完（離開鏡頭）才送最後判定；手臂只對這裡的 NG 動作
        link.send({"v": 1, "type": "gone", "event_id": key, "t": time.time(), "status": status,
                   "lane": r["lane"], "product": r["product"]})
        if r["seen"] < vcfg["min_seen_frames"]:
            return
        full_speed = r.get("full_speed")
        speed_used, speed_source = arrival_speed(belt_speed, full_speed, len(r["est_all"].samples),
                                                 r["est_all"].span(), speed_tolerance, item_weight=item_speed_weight)
        pick_x = pick_x_by_lane.get(r["lane"])
        predicted, belt_only = None, None
        if pick_x is not None and "x_full" in r:
            predicted = predict_arrival(r["x_full"], r["t_full"], float(pick_x), speed_used)
            belt_only = predict_arrival(r["x_full"], r["t_full"], float(pick_x), belt_speed)
        row = {"event_id": key, "timestamp": now_iso(), "product": r["product"], "status": status,
               "lane": r["lane"] or "", "confidence": round(r["confidence"], 4),
               "x_mm": round(r["x_mm"], 1), "y_mm": round(r["y_mm"], 1),
               "speed_mm_s": None if r["speed"] is None else round(r["speed"], 2),
               "frames": r["seen"], "complete_frames": r["complete"], "defect_frames": r["defect"],
               "relinked": r["relinks"], "max_defect_conf": round(r.get("defect_conf", 0.0), 3),
               "full_speed_mm_s": full_speed, "speed_used": speed_used, "speed_source": speed_source,
               "predicted_arrival": predicted, "belt_only_arrival": belt_only}
        rows.append(row)
        if snap_dir is not None and r.get("snap") is not None and r["snap"].size:
            # 優先存完整畫面。若從未完整入鏡，留一張局部畫面供排查。
            name = (f"{r['tid']:04d}_{status}_{r['product']}_{r['lane'] or 'none'}"
                    f"_c{r['complete']}_d{r['defect']}_conf{int(100 * r.get('defect_conf', 0.0)):02d}.jpg")
            try:
                ok, encoded = cv2.imencode(".jpg", r["snap"])
                if not ok:
                    raise OSError("JPEG 編碼失敗")
                (snap_dir / name).write_bytes(encoded.tobytes())
            except (OSError, cv2.error) as exc:
                print(f"[截圖儲存失敗] {name}: {exc}")
        total_ng += status == "NG"
        total_ok += status == "OK"
        total_undecided += status == "UNDECIDED"
        if sender and status in ("OK", "NG"):     # 未判定不上傳，避免把看不清楚的當成良品
            sender.jobs.put({"system_id": system_id, "event_id": key, "product": r["product"],
                             "status": status, "lane": r["lane"] or "", "data_mode": rcfg["data_mode"],
                             "timestamp": row["timestamp"], "confidence": row["confidence"],
                             "source": "YOLO"})
        shown = "未判定" if status == "UNDECIDED" else status
        print(f"[完成] {r['product']} {shown} 道={r['lane']} ID={r['tid']} "
              f"完整畫面={r['complete']}/{r['seen']} 瑕疵畫面={r['defect']} 最高瑕疵信心={r.get('defect_conf', 0.0):.2f} EID={key}"
              + (f" 接回={r['relinks']}" if r["relinks"] else ""))

    try:
        while True:
            if frame is None:
                ok, frame = cap.read()
                if not ok:
                    print("讀取影像結束或失敗")
                    break
            t_capture = time.time()
            frame_no += 1
            roi = frame[ay:by, ax:bx]
            result = model.track(roi, persist=True, tracker="bytetrack.yaml", conf=detect_conf,
                                 imgsz=vcfg["image_size"], verbose=False)[0]

            products = []
            defects = [d for d in frame_defects if 0 < box_area(d["box"]) <= real_w * real_h * vcfg["max_area_ratio"]]
            for box in result.boxes:
                name = result.names[int(box.cls.item())]
                conf = float(box.conf.item())
                x1, y1, x2, y2 = [int(v) for v in box.xyxy[0].tolist()]
                rect = (x1 + ax, y1 + ay, x2 + ax, y2 + ay)
                if box_area(rect) == 0 or box_area(rect) > real_w * real_h * vcfg["max_area_ratio"]:
                    continue
                tid = int(box.id.item()) if box.id is not None else None
                item = {"box": rect, "name": name, "conf": conf, "id": tid}
                if name in products_set and conf >= vcfg["product_threshold"]:
                    products.append(item)

            assign_defects(products, defects, defect_thr, float(vcfg["conf_threshold"]))
            updated = set()
            active_tids = {p["id"] for p in products if p["id"] is not None}
            for p in products:
                tid = p["id"]
                x1, y1, x2, y2 = p["box"]
                cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
                try:
                    wx, wy = pixel_to_world(homography, cx, cy)
                    size_mm = box_world_size(homography, p["box"])
                except ArithmeticError:
                    continue
                lane = lane_for_y(lanes, wy)
                lane_id = lane.id if lane else None
                # 形狀完整：沒碰到辨識範圍邊緣，長寬也和實際物品相符
                complete = (not touches_edge(p["box"], (ax, ay, bx, by), edge_margin)
                            and shape_matches(size_mm, sizes.get(p["name"]), shape_tol, max_tilt))
                status_text = "-"
                if tid is not None and tid not in finished_tids:
                    key = tid_key.get(tid)
                    if key is None:
                        candidates = relink_candidates(records, tid_key, active_tids, updated)
                        key = find_relink(candidates, p["name"], lane_id, wx, wy, t_capture, belt_speed,
                                          relink_tol, relink_gap)
                        if key is not None:
                            records[key]["relinks"] += 1
                            print(f"[接回] 追蹤編號 {tid} 是同一件 {p['name']}（原 ID={records[key]['tid']}）")
                        else:
                            key = f"{system_id}-{session_id}-{tid}"
                            records[key] = {"tid": tid, "product": p["name"], "seen": 0, "last": frame_no,
                                            "t_last": t_capture, "complete": 0, "defect": 0, "relinks": 0,
                                            "confidence": 0.0, "lane": lane_id, "x_mm": wx, "y_mm": wy,
                                            "speed": None, "est": SpeedEstimator(vcfg["speed_window"]),
                                            "est_all": SpeedEstimator(100000)}
                        tid_key[tid] = key
                    r = records[key]
                    if r["product"] == p["name"] and key not in updated:
                        updated.add(key)
                        r["seen"] += 1
                        r["last"], r["t_last"] = frame_no, t_capture
                        if complete:
                            r["complete"] += 1
                            r["defect"] += p["has_defect"]
                            r["defect_conf"] = max(r.get("defect_conf", 0.0), p["defect_conf"])
                        snap_rank = (complete, p["defect_conf"])
                        if snap_dir is not None and snap_rank > r.get("snap_rank", (False, -1.0)):
                            pad = 25
                            r["snap"] = frame[max(0, y1 - pad):y2 + pad, max(0, x1 - pad):x2 + pad].copy()
                            r["snap_rank"] = snap_rank
                        r["confidence"] = max(r["confidence"], p["conf"])
                        if lane_id and (complete or not r["lane"]):
                            r["lane"] = lane_id
                        # 位置和速度只用形狀完整的畫面：物品只露出一部分時，框的中心不是物品中心
                        # （立可帶 112 mm 進出畫面時，中心只用一半速度移動，最多落後 56 mm）
                        if complete:
                            r["x_full"], r["t_full"] = wx, t_capture
                            r["est"].add(t_capture, wx)
                            r["est_all"].add(t_capture, wx)       # 整段完整畫面：預測到達用
                            r["speed"] = r["est"].speed()
                            r["full_speed"] = r["est_all"].speed()
                            r["x_mm"], r["y_mm"] = wx, wy
                        elif r.get("t_full") is not None:
                            r["x_mm"] = r["x_full"] + belt_speed * (t_capture - r["t_full"])   # 用帶速推算
                            r["y_mm"] = wy
                        else:
                            r["x_mm"], r["y_mm"] = wx, wy   # 還沒有完整畫面：只拿來接回追蹤，不送給手臂
                        # 還在鏡頭下一律送 PENDING（只更新位置）；最後判定在 finish_record 送出
                        status_text = f"D{r['defect']}/{r['complete']}"
                        if complete and r["seen"] >= vcfg["min_seen_frames"]:
                            full_speed = r["full_speed"]
                            link.send({"v": 1, "type": "track", "event_id": key, "track_id": tid,
                                       "lane": r["lane"], "product": r["product"], "status": "PENDING",
                                       "x_mm": round(wx, 2), "y_mm": round(wy, 2), "t": t_capture,
                                       "speed_mm_s": None if r["speed"] is None else round(r["speed"], 2),
                                       "speed_full_mm_s": None if full_speed is None else round(full_speed, 3),
                                       "speed_full_n": len(r["est_all"].samples),
                                       "speed_full_span_s": round(r["est_all"].span(), 3)})
                color = (0, 0, 255) if p["has_defect"] else (0, 255, 0)
                cv2.rectangle(frame, (x1, y1), (x2, y2), color, 2 if complete else 1)
                cv2.putText(frame, f"{p['name']} {status_text} ID:{tid} {lane_id or '-'} {'FULL' if complete else 'PART'}",
                            (x1, max(20, y1 - 7)), cv2.FONT_HERSHEY_SIMPLEX, 0.5, color, 2)
                cv2.putText(frame, f"X:{wx:.0f} Y:{wy:.0f} {size_mm[0]:.0f}x{size_mm[1]:.0f}mm", (int(cx) + 5, int(cy)),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.45, color, 1)

            for d in defects:
                x1, y1, x2, y2 = d["box"]
                cv2.rectangle(frame, (x1, y1), (x2, y2), (0, 0, 255), 1)

            # 看不到一段時間才結束；結束前保留 relink_max_gap_s 秒讓斷掉的追蹤接回
            for key, r in list(records.items()):
                if frame_no - r["last"] >= vcfg["max_missing_frames"] and t_capture - r["t_last"] > relink_gap:
                    finish_record(key)

            # 分道線（黃）與吸取線（紫），用來核對校正
            x_lo, x_hi = 0.0, 2000.0
            for lane in lanes:
                draw_world_line(frame, h_inv, (x_lo, lane.y_min_mm), (x_hi, lane.y_min_mm), (0, 220, 255))
                draw_world_line(frame, h_inv, (x_lo, lane.y_max_mm), (x_hi, lane.y_max_mm), (0, 220, 255))
            for px in pick_lines:
                draw_world_line(frame, h_inv, (px, 0.0), (px, 300.0), (255, 0, 255), f"PICK X={px:.0f}")

            if t_capture - last_heartbeat >= 1.0:
                link.send({"v": 1, "type": "heartbeat", "t": t_capture, "belt_speed_mm_s": belt_speed})
                last_heartbeat = t_capture

            total = total_ok + total_ng
            yield_rate = 100 * total_ok / total if total else 0
            cv2.rectangle(frame, (ax, ay), (bx - 1, by - 1), (255, 255, 0), 1)
            cv2.putText(frame, f"TESTS:{total} OK:{total_ok} NG:{total_ng} ?:{total_undecided} YIELD:{yield_rate:.1f}%",
                        (12, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 2)
            up = f"Render OK:{sender.ok} FAIL:{sender.failed}" if sender else "Render: OFF"
            cv2.putText(frame, f"{up}  ARM MSG:{link.sent}  {(time.time() - t_capture) * 1000:.0f}ms",
                        (12, 55), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 2)
            cv2.imshow("YOLO -> Arm + Render", frame)
            frame = None
            if cv2.waitKey(1) & 0xFF == ord("q"):
                break
            if stop_file is not None and frame_no % 10 == 0 and stop_file.exists():
                print("收到網頁停止指令，停止中…")
                break
    finally:
        cap.release()
        cv2.destroyAllWindows()
        for key in list(records):
            finish_record(key)
        if sender:
            sender.jobs.join()
            sender.jobs.put(None)
            sender.join(timeout=3)
        cols = ["event_id", "timestamp", "product", "status", "lane", "confidence", "x_mm", "y_mm", "speed_mm_s",
                "frames", "complete_frames", "defect_frames", "relinked", "max_defect_conf",
                "full_speed_mm_s", "speed_used", "speed_source", "predicted_arrival", "belt_only_arrival"]
        with OUTPUT_CSV.open("w", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(f, fieldnames=cols)
            writer.writeheader()
            writer.writerows(rows)
        print(f"本機：{total_ok} OK、{total_ng} NG、{total_undecided} 未判定；已儲存 {OUTPUT_CSV}")


if __name__ == "__main__":
    main()
