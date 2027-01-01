"""Native, read-only overhead camera view and frame-by-frame measurement."""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from pathlib import Path

import cv2

from robot_control_web.camera_sources import DirectShowCameraSource, FfmpegDirectShowCamera
from robot_control_web.overhead_recognition import (
    CargoTracker, YoloCargoDetector, associate_detections, estimate_orientation,
)
from robot_control_web.overhead_speed_pass import PassRecorder


def window_velocity(samples):
    """Fit motion over several frames to reduce one-pixel centroid jitter."""
    if len(samples) < 4 or samples[-1][0] - samples[0][0] < 0.2:
        return None
    times = [sample[0] for sample in samples]
    mean_t = sum(times) / len(times)
    variance = sum((t - mean_t) ** 2 for t in times)
    if variance <= 0:
        return None
    mean_x = sum(sample[1] for sample in samples) / len(samples)
    mean_y = sum(sample[2] for sample in samples) / len(samples)
    vx = sum((t - mean_t) * (x - mean_x) for t, x, _ in samples) / variance
    vy = sum((t - mean_t) * (y - mean_y) for t, _, y in samples) / variance
    return {"x": round(vx, 2), "y": round(vy, 2), "speed": round(math.hypot(vx, vy), 2)}


def write_telemetry(path: Path, payload: dict):
    temporary = path.with_suffix(".tmp")
    contents = json.dumps(payload, ensure_ascii=False)
    for attempt in range(5):
        try:
            temporary.write_text(contents, encoding="utf-8")
            temporary.replace(path)
            return True
        except PermissionError:
            if attempt < 4:
                time.sleep(0.01)
    return False


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--camera-id", type=int, required=True)
    parser.add_argument("--device-id", required=True)
    parser.add_argument("--device-path", required=True)
    parser.add_argument("--label", required=True)
    parser.add_argument("--session-id", required=True)
    parser.add_argument("--telemetry", type=Path, required=True)
    parser.add_argument("--events", type=Path, required=True)
    parser.add_argument("--model-path", type=Path, required=True)
    parser.add_argument("--model-id", default="best_9")
    parser.add_argument("--calibration-fingerprint", default="")
    parser.add_argument("--mapping", type=Path, required=True)
    parser.add_argument("--control", type=Path, required=True)
    args = parser.parse_args()
    class_mapping = json.loads(args.mapping.read_text(encoding="utf-8"))
    detector = YoloCargoDetector(args.model_path)
    source = DirectShowCameraSource(args.camera_id, args.label, args.device_path)
    window_name = f"08 YOLO overhead - {args.label}"
    camera = FfmpegDirectShowCamera(source)
    tracker = CargoTracker()
    pass_recorder = PassRecorder()
    background = None
    recent_candidates = []
    last_write = 0.0
    last_events_write = 0.0
    last_telemetry_warning = 0.0
    status = "opening"
    frame_size = None
    latest_candidate = None
    candidate_count = 0
    unmatched_count = 0
    inference_ms = None
    captured_at = None
    frame_sequence = None

    def event_snapshot():
        return {"session_id": args.session_id, "device_id": args.device_id,
                "model_id": args.model_id, "calibration_fingerprint": args.calibration_fingerprint,
                "frame_size": frame_size,
                "rows": tracker.rows(), "speed_passes": pass_recorder.completed}

    write_telemetry(args.events, event_snapshot())
    cv2.namedWindow(window_name, cv2.WINDOW_NORMAL)
    try:
        while True:
            if args.control.exists():
                break
            ok, frame, captured, sequence = camera.read_sample()
            if not ok:
                status = "camera_read_failed"
                raise RuntimeError("Selected camera did not provide a frame. Check connection and rescan cameras.")
            frame_size = [int(frame.shape[1]), int(frame.shape[0])]
            captured_at, frame_sequence = captured, sequence
            if background is not None and background.shape != frame.shape:
                background = None
                recent_candidates.clear()
            inference_start = time.monotonic()
            boxes = detector.predict(frame)
            inference_ms = round((time.monotonic() - inference_start) * 1000, 1)
            products, unmatched = associate_detections(boxes, class_mapping)
            for product in products:
                x, y, w, h = product["bounding_box"]
                angle = estimate_orientation(frame, [x, y, x + w, y + h], background)
                product["theta_deg"] = angle
                product["theta_usable"] = angle is not None
                product["area_px2"] = round(w * h, 1)
            tracked = tracker.update(products, captured, sequence)
            pass_recorder.update(tracked, captured, sequence)
            candidate_count = len(tracked)
            unmatched_count = len(unmatched)
            latest_candidate = max(tracked, key=lambda item: item["confidence"], default=None)
            if latest_candidate and latest_candidate.get("velocity_px_s"):
                if recent_candidates and recent_candidates[-1]["pixel"]["track_id"] != latest_candidate["track_id"]:
                    recent_candidates.clear()
                recent_candidates.append({"sequence": sequence, "captured_at": captured, "pixel": latest_candidate})
                del recent_candidates[:-30]
            else:
                recent_candidates.clear()
            status = "running"
            display = frame.copy()
            for product in tracked:
                x, y, w, h = product["bounding_box"]
                color = (0, 0, 255) if product["defective"] else (0, 220, 0)
                cv2.rectangle(display, (x, y), (x + w, y + h), color, 2)
                cv2.drawMarker(display, (round(product["pixel_x"]), round(product["pixel_y"])),
                               color, cv2.MARKER_CROSS, 18, 2)
                cv2.putText(display, f'#{product["track_id"]} {product["class_name"]}' +
                            (' DEFECT' if product["defective"] else ''),
                            (x, max(20, y - 7)), cv2.FONT_HERSHEY_SIMPLEX, 0.55, color, 2)
                for defect in product["defect_boxes"]:
                    a, b, c, d = [round(value) for value in defect["xyxy"]]
                    cv2.rectangle(display, (a, b), (c, d), (0, 165, 255), 2)
            for defect in unmatched:
                a, b, c, d = [round(value) for value in defect["xyxy"]]
                cv2.rectangle(display, (a, b), (c, d), (0, 255, 255), 2)
            cv2.putText(display, "YOLO | B optional angle background | Q / Esc close",
                        (12, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (255, 255, 255), 2)
            cv2.putText(display, f"LIVE | cargo {candidate_count} | unmatched defects {unmatched_count} | infer {inference_ms} ms",
                        (12, 60), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (255, 255, 255), 2)
            cv2.imshow(window_name, display)
            now = time.monotonic()
            if now - last_write >= 0.1:
                published = write_telemetry(args.telemetry, {
                    "session_id": args.session_id, "camera_id": args.camera_id, "device_id": args.device_id,
                    "status": status, "updated_at_monotonic": now,
                    "captured_at_monotonic": captured_at, "frame_sequence": frame_sequence,
                    "frame_size": frame_size, "background_ready": background is not None,
                    "candidate_count": candidate_count,
                    "unmatched_defect_count": unmatched_count, "inference_ms": inference_ms,
                    "counts": tracker.counts(), "objects_pixel": tracked,
                    "object_pixel": latest_candidate,
                    "recent_candidates": recent_candidates,
                })
                if not published and now - last_telemetry_warning >= 3:
                    print("Overhead telemetry file is temporarily unavailable; retrying.", file=sys.stderr)
                    last_telemetry_warning = now
                last_write = now
            if now - last_events_write >= 0.5:
                write_telemetry(args.events, event_snapshot())
                last_events_write = now
            key = cv2.waitKey(1) & 0xFF
            try:
                if cv2.getWindowProperty(window_name, cv2.WND_PROP_VISIBLE) < 1:
                    break
            except cv2.error:
                break
            if key in (ord("q"), ord("Q"), 27):
                break
            if key in (ord("b"), ord("B")):
                background = frame.copy()
    finally:
        pass_recorder.finish()
        camera.release()
        cv2.destroyWindow(window_name)
        args.control.unlink(missing_ok=True)
        write_telemetry(args.events, event_snapshot())
        write_telemetry(args.telemetry, {"session_id": args.session_id, "camera_id": args.camera_id,
            "device_id": args.device_id, "status": "closed", "updated_at_monotonic": time.monotonic()})


if __name__ == "__main__":
    main()
