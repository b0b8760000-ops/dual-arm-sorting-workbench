"""Check a saved camera-to-conveyor calibration with a known test mark."""

import argparse
import json
from pathlib import Path

import cv2
import numpy as np

from conveyor_camera_calibration import BACKEND, configure_camera, transform_pixel_to_world


WINDOW_NAME = "Conveyor coordinate validation"


def load_calibration(path):
    payload = json.loads(path.read_text(encoding="utf-8"))
    required_keys = {"camera_index", "image_width", "image_height", "pixel_to_conveyor_homography"}
    missing_keys = required_keys - payload.keys()
    if missing_keys:
        raise ValueError(f"Calibration file is missing: {', '.join(sorted(missing_keys))}")
    payload["homography"] = np.array(payload["pixel_to_conveyor_homography"], dtype=np.float64)
    if payload["homography"].shape != (3, 3):
        raise ValueError("Calibration homography must be a 3 by 3 matrix.")
    return payload


def validate_camera_resolution(calibration, resolution):
    expected = (calibration["image_width"], calibration["image_height"])
    if resolution != expected:
        raise ValueError(f"Camera resolution {resolution[0]}x{resolution[1]} does not match calibration {expected[0]}x{expected[1]}.")


def calculate_error_mm(predicted, expected):
    return float(np.linalg.norm(np.array(predicted) - np.array(expected)))


class ValidationClick:
    def __init__(self):
        self.pixel = None

    def on_mouse(self, event, x, y, _flags, _parameter):
        if event == cv2.EVENT_LBUTTONDOWN:
            self.pixel = (float(x), float(y))


def draw(frame, expected, result=None):
    display = frame.copy()
    cv2.rectangle(display, (0, 0), (display.shape[1], 82), (0, 0, 0), -1)
    cv2.putText(display, "SPACE: freeze  left-click: V1 center  q: quit", (12, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.62, (0, 255, 255), 1, cv2.LINE_AA)
    cv2.putText(display, f"Expected V1: X={expected[0]:.1f} mm, Y={expected[1]:.1f} mm", (12, 57), cv2.FONT_HERSHEY_SIMPLEX, 0.62, (235, 235, 235), 1, cv2.LINE_AA)
    if result is not None:
        pixel, predicted, error = result
        x, y = round(pixel[0]), round(pixel[1])
        cv2.circle(display, (x, y), 8, (0, 255, 0), 2)
        text = f"Calculated: X={predicted[0]:.1f}, Y={predicted[1]:.1f} | error={error:.2f} mm"
        cv2.putText(display, text, (12, 78), cv2.FONT_HERSHEY_SIMPLEX, 0.52, (0, 255, 0), 1, cv2.LINE_AA)
    return display


def main():
    parser = argparse.ArgumentParser(description="Validate a saved calibration using a known, unused test mark.")
    parser.add_argument("--index", type=int, required=True, help="Camera index, for example 3")
    parser.add_argument("--expected-x", type=float, required=True, help="Known V1 X coordinate in mm")
    parser.add_argument("--expected-y", type=float, required=True, help="Known V1 Y coordinate in mm")
    parser.add_argument("--calibration", type=Path, help="Calibration JSON; defaults to camera_<index>_homography.json")
    args = parser.parse_args()

    calibration_path = args.calibration or Path(f"camera_{args.index}_homography.json")
    calibration = load_calibration(calibration_path)
    if calibration["camera_index"] != args.index:
        raise ValueError(f"{calibration_path} belongs to camera {calibration['camera_index']}, not camera {args.index}.")

    camera = cv2.VideoCapture(args.index, BACKEND)
    if not camera.isOpened():
        raise RuntimeError(f"Cannot open camera index {args.index}.")
    configure_camera(camera)
    expected = (args.expected_x, args.expected_y)
    click = ValidationClick()
    frozen_frame = None
    result = None
    cv2.namedWindow(WINDOW_NAME, cv2.WINDOW_NORMAL)
    cv2.setMouseCallback(WINDOW_NAME, click.on_mouse)
    print(f"Loaded {calibration_path}. Keep the conveyor stopped and do not move V1.")
    print("Press SPACE to freeze, then click the center of V1. Press q to close.")
    try:
        while True:
            if frozen_frame is None:
                ok, frame = camera.read()
                if not ok:
                    raise RuntimeError("Camera frame read failed.")
            else:
                frame = frozen_frame

            resolution = (frame.shape[1], frame.shape[0])
            validate_camera_resolution(calibration, resolution)
            cv2.imshow(WINDOW_NAME, draw(frame, expected, result))
            key = cv2.waitKey(1) & 0xFF
            if click.pixel is not None:
                if frozen_frame is None:
                    print("Press SPACE first; the V1 click was ignored.")
                    click.pixel = None
                else:
                    pixel = click.pixel
                    click.pixel = None
                    predicted = transform_pixel_to_world(calibration["homography"], pixel)
                    error = calculate_error_mm(predicted, expected)
                    result = (pixel, predicted, error)
                    print(f"V1 pixel={pixel}; calculated X={predicted[0]:.2f} mm, Y={predicted[1]:.2f} mm; error={error:.2f} mm")
            if key == ord("q"):
                break
            if key == ord(" "):
                frozen_frame = frame.copy()
                print("Frame frozen. Click the center of V1.")
    finally:
        camera.release()
        cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
