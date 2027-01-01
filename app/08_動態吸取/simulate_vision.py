"""假的視覺資料產生器：不用相機，模擬物品在四道上移動，送給 arm_picker.py。

用來在沒有現場設備時，先確認排隊、換道、未攔截的判斷是否合理。

    python arm_picker.py --mode sim --arm both     （先開這個）
    python simulate_vision.py --count 20           （再開這個）
"""

import argparse
import json
import math
import random
import socket
import time

from dynamic_core import SpeedEstimator, judge, lanes_from_config, load_config, shape_matches


def main():
    parser = argparse.ArgumentParser(description="模擬視覺資料")
    parser.add_argument("--config", default=None)
    parser.add_argument("--count", type=int, default=20, help="物品數量")
    parser.add_argument("--ng-ratio", type=float, default=0.5)
    parser.add_argument("--gap", type=float, nargs=2, default=[1.0, 4.0], help="物品間隔秒數範圍")
    parser.add_argument("--speed-factor", type=float, default=1.0, help="實際帶速 / 設定帶速，模擬帶速飄移")
    parser.add_argument("--start-x", type=float, default=136.0, help="模擬鏡頭看得到的最小世界 X")
    parser.add_argument("--view-end-x", type=float, default=334.0, help="模擬鏡頭看得到的最遠世界 X")
    parser.add_argument("--tilt-deg", type=float, default=0.0, help="物品旋轉角度")
    parser.add_argument("--lanes", nargs="+", help="限制模擬道別，例如 --lanes L3 L4")
    parser.add_argument("--fps", type=float, default=15.0)
    parser.add_argument("--seed", type=int, default=1)
    args = parser.parse_args()

    cfg = load_config(args.config)
    vision = cfg["vision"]
    lanes = lanes_from_config(cfg)
    if args.lanes:
        if unknown := set(args.lanes) - {lane.id for lane in lanes}:
            parser.error(f"未知滑道：{', '.join(sorted(unknown))}")
        lanes = [lane for lane in lanes if lane.id in args.lanes]
    if args.start_x >= args.view_end_x or args.fps <= 0 or args.speed_factor <= 0:
        parser.error("觀測範圍、影格率與速度必須有效")
    speed = float(cfg["belt"]["speed_mm_s"]) * args.speed_factor
    addr = (cfg["link"]["host"], int(cfg["link"]["port"]))
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    rng = random.Random(args.seed)

    t0 = time.time()
    items, t_next = [], t0
    angle = math.radians(args.tilt_deg)
    for k in range(args.count):
        lane = rng.choice(lanes)
        product = rng.choice(vision["products"])
        length, width = vision["product_sizes_mm"][product]
        x_size = length * abs(math.cos(angle)) + width * abs(math.sin(angle))
        y_size = length * abs(math.sin(angle)) + width * abs(math.cos(angle))
        items.append({"event_id": f"SIM-{k:03d}", "track_id": k, "lane": lane.id,
                      "y": (lane.y_min_mm + lane.y_max_mm) / 2 + rng.uniform(-8, 8),
                      "product": product, "half_x": x_size / 2,
                      "shape_ok": shape_matches(tuple(sorted((x_size, y_size), reverse=True)), (length, width),
                                                vision.get("shape_tolerance_ratio", 0.2), vision.get("max_tilt_deg", 90)),
                      "status": "NG" if rng.random() < args.ng_ratio else "OK",
                      "short_speed": SpeedEstimator(vision["speed_window"]), "full_speed": SpeedEstimator(10000),
                      "t_enter": t_next, "gone": False})
        t_next += rng.uniform(*args.gap)

    print(f"模擬 {args.count} 件，帶速 {speed:.2f} mm/s。按 Ctrl+C 中止。")
    for it in items:
        print(f"  {it['event_id']} {it['lane']} {it['status']} 進場 +{it['t_enter'] - t0:.1f}s")
    period = 1.0 / args.fps
    try:
        while not all(it["gone"] for it in items):
            now = time.time()
            for it in items:
                if it["gone"] or now < it["t_enter"]:
                    continue
                x = args.start_x + (now - it["t_enter"]) * speed
                if x - it["half_x"] > args.view_end_x:
                    it["gone"] = True
                    complete = len(it["full_speed"].samples)
                    status = judge(complete, complete if it["status"] == "NG" else 0,
                                   vision["min_complete_frames"], vision["min_defect_frames"], vision["defect_ratio"])
                    msg = {"v": 1, "type": "gone", "event_id": it["event_id"], "t": now,
                           "status": status, "product": it["product"], "lane": it["lane"]}
                    print(f"  {it['event_id']} {it['lane']} {status} 完整畫面={complete}", flush=True)
                elif (it["shape_ok"] and x - it["half_x"] > args.start_x
                      and x + it["half_x"] < args.view_end_x):
                    x_seen = round(x + rng.uniform(-0.3, 0.3), 2)
                    short, full = it["short_speed"], it["full_speed"]
                    short.add(now, x_seen)
                    full.add(now, x_seen)
                    if len(full.samples) < vision["min_seen_frames"]:
                        continue
                    msg = {"v": 1, "type": "track", "event_id": it["event_id"], "track_id": it["track_id"],
                           "lane": it["lane"], "product": it["product"], "status": "PENDING",
                           "x_mm": x_seen, "y_mm": round(it["y"], 2), "t": now, "speed_mm_s": short.speed(),
                           "speed_full_mm_s": full.speed(), "speed_full_n": len(full.samples), "speed_full_span_s": full.span()}
                else:
                    continue
                sock.sendto(json.dumps(msg).encode("utf-8"), addr)
            time.sleep(period)
    except KeyboardInterrupt:
        pass
    print("模擬結束")


if __name__ == "__main__":
    main()
