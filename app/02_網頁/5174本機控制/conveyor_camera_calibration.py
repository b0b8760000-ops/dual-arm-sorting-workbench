"""Create one camera's pixel-to-conveyor-world calibration from clicked crosses."""

import argparse
import json
from pathlib import Path

import cv2
import numpy as np


X_VALUES_CM = [40, 50, 60, 80, 100, 120, 140]
Y_VALUES_CM = [5, 18, 28]
BACKEND = cv2.CAP_DSHOW
WINDOW_NAME = "Conveyor camera calibration"


def point_coordinates_mm(point_id):
    point_id = point_id.upper()
    if len(point_id) != 3 or point_id[0] != "P" or not point_id[1:].isdigit():
        raise ValueError("Point ID must look like P01 through P63.")

    x_index = int(point_id[1])
    y_index = int(point_id[2]) - 1
    if x_index >= len(X_VALUES_CM) or not 0 <= y_index < len(Y_VALUES_CM):
        raise ValueError("Point ID must be between P01 and P63.")
    return float(X_VALUES_CM[x_index] * 10), float(Y_VALUES_CM[y_index] * 10)


def compute_homography(observations):
    if len(observations) < 4:
        raise ValueError("At least four marker observations are required.")

    pixels = np.array(list(observations.values()), dtype=np.float32).reshape(-1, 1, 2)
    worlds = np.array([point_coordinates_mm(point_id) for point_id in observations], dtype=np.float32).reshape(-1, 1, 2)
    method = cv2.RANSAC if len(observations) >= 5 else 0
    homography, inlier_mask = cv2.findHomography(pixels, worlds, method)
    if homography is None:
        raise ValueError("Could not calculate a homography from these marker clicks.")
    return homography, inlier_mask


def transform_pixel_to_world(homography, pixel):
    pixel_array = np.array([[pixel]], dtype=np.float32)
    world = cv2.perspectiveTransform(pixel_array, homography)[0][0]
    return float(world[0]), float(world[1])


def reprojection_errors_mm(homography, observations):
    errors = []
    for point_id, pixel in observations.items():
        predicted = np.array(transform_pixel_to_world(homography, pixel))
        expected = np.array(point_coordinates_mm(point_id))
        errors.append(float(np.linalg.norm(predicted - expected)))
    return errors


def configure_camera(camera):
    camera.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
    camera.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
    camera.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
    camera.set(cv2.CAP_PROP_FPS, 25)
    camera.set(cv2.CAP_PROP_BUFFERSIZE, 1)


class ClickCalibration:
    def __init__(self):
        self.observations = {}
        self.last_point_id = None
        self.pending_click = None

    def on_mouse(self, event, x, y, _flags, _parameter):
        if event == cv2.EVENT_LBUTTONDOWN:
            self.pending_click = (float(x), float(y))

    def add_clicked_marker(self):
        if self.pending_click is None:
            return
        pixel = self.pending_click
        self.pending_click = None
        point_id = input("Clicked pixel %.0f, %.0f. Enter marker ID (P01..P63), or blank to discard: " % pixel).strip().upper()
        if not point_id:
            return
        try:
            world = point_coordinates_mm(point_id)
        except ValueError as error:
            print("Not added:", error)
            return
        self.observations[point_id] = pixel
        self.last_point_id = point_id
        print(f"Added {point_id}: pixel={pixel}, world_mm={world}")

    def undo(self):
        if not self.observations:
            return
        point_id = next(reversed(self.observations))
        del self.observations[point_id]
        print(f"Removed {point_id}.")

    def draw(self, frame):
        display = frame.copy()
        cv2.rectangle(display, (0, 0), (display.shape[1], 74), (0, 0, 0), -1)
        cv2.putText(display, "SPACE: freeze  left-click: mark cross  u: undo  c: calculate/save  q: quit", (12, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.58, (0, 255, 255), 1, cv2.LINE_AA)
        cv2.putText(display, f"Markers: {len(self.observations)} (need at least 4)", (12, 57), cv2.FONT_HERSHEY_SIMPLEX, 0.58, (230, 230, 230), 1, cv2.LINE_AA)
        for point_id, pixel in self.observations.items():
            x, y = round(pixel[0]), round(pixel[1])
            cv2.circle(display, (x, y), 7, (0, 255, 0), 2)
            cv2.putText(display, point_id, (x + 9, y - 8), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 0), 2, cv2.LINE_AA)
        return display


def save_calibration(output_path, camera_index, image_shape, observations, homography):
    errors = reprojection_errors_mm(homography, observations)
    payload = {
        "camera_index": camera_index,
        "image_width": image_shape[1],
        "image_height": image_shape[0],
        "world_unit": "mm",
        "pixel_to_conveyor_homography": homography.tolist(),
        "marker_observations": [
            {
                "id": point_id,
                "pixel_u": pixel[0],
                "pixel_v": pixel[1],
                "world_x_mm": point_coordinates_mm(point_id)[0],
                "world_y_mm": point_coordinates_mm(point_id)[1],
            }
            for point_id, pixel in observations.items()
        ],
        "fit_error_mm": {"mean": float(np.mean(errors)), "max": float(np.max(errors))},
    }
    output_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"Saved {output_path}")
    print(f"Fit error using selected markers: mean={np.mean(errors):.2f} mm, max={np.max(errors):.2f} mm")


def main():
    parser = argparse.ArgumentParser(description="Click printed conveyor markers to calibrate one camera.")
    parser.add_argument("--index", type=int, required=True, help="Camera index to calibrate, for example 3")
    parser.add_argument("--output", type=Path, help="Output JSON path")
    args = parser.parse_args()
    output_path = args.output or Path(f"camera_{args.index}_homography.json")

    camera = cv2.VideoCapture(args.index, BACKEND)
    if not camera.isOpened():
        raise RuntimeError(f"Cannot open camera index {args.index}.")
    configure_camera(camera)

    calibration = ClickCalibration()
    frozen_frame = None
    cv2.namedWindow(WINDOW_NAME, cv2.WINDOW_NORMAL)
    cv2.setMouseCallback(WINDOW_NAME, calibration.on_mouse)
    print("Keep the conveyor stopped. Press SPACE to freeze a clear marker image, then click crosses.")
    try:
        while True:
            if frozen_frame is None:
                ok, frame = camera.read()
                if not ok:
                    raise RuntimeError("Camera frame read failed.")
            else:
                frame = frozen_frame

            cv2.imshow(WINDOW_NAME, calibration.draw(frame))
            key = cv2.waitKey(1) & 0xFF
            calibration.add_clicked_marker()
            if key == ord("q"):
                break
            if key == ord(" "):
                frozen_frame = frame.copy()
                print("Frame frozen. Click a cross, then type its ID in the terminal.")
            if key == ord("u"):
                calibration.undo()
            if key == ord("c"):
                if frozen_frame is None:
                    print("Press SPACE first so all clicked markers are from one frame.")
                elif len(calibration.observations) < 4:
                    print("Add at least four marker clicks before calculating.")
                else:
                    homography, _ = compute_homography(calibration.observations)
                    save_calibration(output_path, args.index, frozen_frame.shape, calibration.observations, homography)
                    print("Calibration saved. Press q to close.")
    finally:
        camera.release()
        cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
