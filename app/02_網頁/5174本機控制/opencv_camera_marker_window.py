"""Native OpenCV camera window for freezing marker frames and saving JSON.

This script is intentionally local-only.  It is launched by the simplified web
control page so the browser does not need to render live USB camera streams.
"""

from __future__ import annotations

import argparse
from collections import OrderedDict
import json
from pathlib import Path
import time

import cv2
import numpy as np

from conveyor_camera_calibration import (
    BACKEND,
)
from robot_control_web.camera_sources import DirectShowCameraSource, FfmpegDirectShowCamera
from robot_control_web.camera_profile import camera_device_id, camera_marker_filename


POINT_IDS = [f"P{x}{y}" for x in range(0, 7) for y in range(1, 4)]
PREVIEW_WIDTH = 1280
PREVIEW_HEIGHT = 720
PREVIEW_FPS = 25


def parse_camera_indexes(value: str) -> list[int]:
    try:
        indexes = [int(part.strip()) for part in value.split(",") if part.strip()]
    except ValueError as error:
        raise ValueError("Camera indexes must look like 1,2,3,4.") from error
    if not 1 <= len(indexes) <= 4:
        raise ValueError("Use between one and four camera indexes.")
    if len(set(indexes)) != len(indexes):
        raise ValueError("Camera indexes must not contain duplicates.")
    return indexes


def parse_named_camera_sources(value: str) -> list[DirectShowCameraSource]:
    try:
        payload = json.loads(value)
    except json.JSONDecodeError as error:
        raise ValueError("Camera sources must be valid JSON.") from error
    if not isinstance(payload, list) or not 1 <= len(payload) <= 4:
        raise ValueError("Use between one and four named camera sources.")
    sources = []
    seen_ids = set()
    for entry in payload:
        if not isinstance(entry, dict):
            raise ValueError("Each camera source must be an object.")
        camera_id = entry.get("camera_id")
        label = entry.get("label")
        device_path = entry.get("device_path")
        if not isinstance(camera_id, int) or camera_id in seen_ids:
            raise ValueError("Each named camera source needs a unique integer camera_id.")
        if not isinstance(label, str) or not label.strip():
            raise ValueError("Each named camera source needs a label.")
        if not isinstance(device_path, str) or not device_path.strip():
            raise ValueError("Each named camera source needs a DirectShow device path.")
        seen_ids.add(camera_id)
        sources.append(DirectShowCameraSource(camera_id, label.strip(), device_path.strip()))
    return sources


def configure_preview_camera(camera, width: int = PREVIEW_WIDTH, height: int = PREVIEW_HEIGHT, fps: int = PREVIEW_FPS) -> None:
    camera.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
    camera.set(cv2.CAP_PROP_FRAME_WIDTH, width)
    camera.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
    camera.set(cv2.CAP_PROP_FPS, fps)
    camera.set(cv2.CAP_PROP_BUFFERSIZE, 1)


def fit_frame(frame, width: int, height: int):
    scale = min(width / frame.shape[1], height / frame.shape[0])
    resized_width = round(frame.shape[1] * scale)
    resized_height = round(frame.shape[0] * scale)
    resized = cv2.resize(frame, (resized_width, resized_height))
    output = np.zeros((height, width, 3), dtype=np.uint8)
    top = (height - resized_height) // 2
    left = (width - resized_width) // 2
    output[top:top + resized_height, left:left + resized_width] = resized
    return output


def build_camera_cell(frame, label: str, width: int, height: int):
    if frame is None:
        cell = np.zeros((height, width, 3), dtype=np.uint8)
        cv2.putText(cell, "NO SIGNAL", (max(10, width // 5), height // 2), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 0, 255), 2)
    else:
        cell = fit_frame(frame, width, height)
    cv2.rectangle(cell, (0, 0), (width, 36), (0, 0, 0), -1)
    cv2.putText(cell, label, (10, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (0, 255, 255), 2, cv2.LINE_AA)
    return cell


def build_camera_grid(frames, labels, width: int, height: int):
    if len(frames) == 1:
        return build_camera_cell(frames[0], labels[0], width, height)
    if len(frames) == 2:
        return cv2.hconcat([
            build_camera_cell(frames[0], labels[0], width, height),
            build_camera_cell(frames[1], labels[1], width, height),
        ])
    if len(frames) == 3:
        return cv2.hconcat([
            build_camera_cell(frames[0], labels[0], width, height),
            build_camera_cell(frames[1], labels[1], width, height),
            build_camera_cell(frames[2], labels[2], width, height),
        ])
    cells = [build_camera_cell(frames[index], labels[index], width, height) for index in range(4)]
    return cv2.vconcat([cv2.hconcat(cells[:2]), cv2.hconcat(cells[2:])])


def _grid_columns_rows(count: int) -> tuple[int, int]:
    if count == 1:
        return 1, 1
    if count in {2, 3}:
        return count, 1
    return 2, 2


def map_grid_click_to_source(x: int, y: int, *, camera_ids: list[int], frames, cell_width: int, cell_height: int):
    columns, rows = _grid_columns_rows(len(camera_ids))
    column = x // cell_width
    row = y // cell_height
    if not 0 <= column < columns or not 0 <= row < rows:
        return None
    position = row * columns + column
    if position >= len(camera_ids):
        return None
    frame = frames[position]
    if frame is None:
        return None
    local_x = x - column * cell_width
    local_y = y - row * cell_height
    scale = min(cell_width / frame.shape[1], cell_height / frame.shape[0])
    resized_width = round(frame.shape[1] * scale)
    resized_height = round(frame.shape[0] * scale)
    left = (cell_width - resized_width) // 2
    top = (cell_height - resized_height) // 2
    if not left <= local_x < left + resized_width or not top <= local_y < top + resized_height:
        return None
    source_x = (local_x - left) / scale
    source_y = (local_y - top) / scale
    return camera_ids[position], (float(source_x), float(source_y))


def build_marker_record(point_id: str, pixel: tuple[float, float], world_x_mm: float, world_y_mm: float) -> dict[str, float | str]:
    point_id = str(point_id).strip()
    if not point_id:
        raise ValueError("Marker name is required.")
    if any(character.isspace() for character in point_id):
        raise ValueError("Marker name cannot contain spaces.")
    values = [float(pixel[0]), float(pixel[1]), float(world_x_mm), float(world_y_mm)]
    if not np.isfinite(values).all():
        raise ValueError("Pixel and world coordinates must be finite numbers.")
    return {
        "id": point_id,
        "pixel_u": values[0],
        "pixel_v": values[1],
        "world_x_mm": values[2],
        "world_y_mm": values[3],
    }


def parse_marker_entry(text: str, pixel: tuple[float, float]) -> dict[str, float | str]:
    parts = text.strip().split()
    if len(parts) != 3:
        raise ValueError("Enter marker name, world X mm, and world Y mm, for example: P12 500 180.")
    point_id, world_x_mm, world_y_mm = parts
    return build_marker_record(point_id, pixel, float(world_x_mm), float(world_y_mm))


def prompt_marker_observation(pixel: tuple[float, float], default_id: str) -> dict[str, float | str] | None:
    try:
        import tkinter as tk
        from tkinter import simpledialog
    except Exception as error:
        raise RuntimeError(f"Cannot open input dialog: {error}") from error

    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    try:
        answer = simpledialog.askstring(
            "Marker point",
            (
                f"Clicked pixel ({pixel[0]:.0f}, {pixel[1]:.0f}).\n"
                "Enter: name world_X_mm world_Y_mm\n"
                f"Example: {default_id} 500 180"
            ),
            parent=root,
        )
    finally:
        root.destroy()
    if answer is None or not answer.strip():
        return None
    return parse_marker_entry(answer, pixel)


def prompt_marker_id_to_delete(existing_ids) -> str | None:
    try:
        import tkinter as tk
        from tkinter import simpledialog
    except Exception as error:
        raise RuntimeError(f"Cannot open input dialog: {error}") from error

    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    try:
        answer = simpledialog.askstring(
            "Delete marker point",
            "Enter marker name to delete:\n" + ", ".join(str(item) for item in existing_ids),
            parent=root,
        )
    finally:
        root.destroy()
    if answer is None or not answer.strip():
        return None
    return answer.strip()


def compute_homography_from_records(records: OrderedDict[str, dict[str, float | str]] | dict[str, dict[str, float | str]]):
    if len(records) < 4:
        raise ValueError("At least four marker observations are required.")
    pixels = np.array(
        [[record["pixel_u"], record["pixel_v"]] for record in records.values()],
        dtype=np.float32,
    ).reshape(-1, 1, 2)
    worlds = np.array(
        [[record["world_x_mm"], record["world_y_mm"]] for record in records.values()],
        dtype=np.float32,
    ).reshape(-1, 1, 2)
    method = cv2.RANSAC if len(records) >= 5 else 0
    homography, inlier_mask = cv2.findHomography(pixels, worlds, method)
    if homography is None:
        raise ValueError("Could not calculate a homography from these marker clicks.")
    return homography, inlier_mask


def _fit_errors_mm(homography, records):
    errors = []
    for record in records.values():
        pixel = np.array([[[record["pixel_u"], record["pixel_v"]]]], dtype=np.float32)
        predicted = cv2.perspectiveTransform(pixel, homography)[0][0]
        expected = np.array([record["world_x_mm"], record["world_y_mm"]], dtype=float)
        errors.append(float(np.linalg.norm(predicted - expected)))
    return errors


def save_marker_records(output_path: Path, camera_index: int, image_shape, records, homography,
                        *, device_id: str | None = None) -> None:
    fit_error = None
    if homography is not None:
        errors = _fit_errors_mm(homography, records)
        fit_error = {"mean": float(np.mean(errors)), "max": float(np.max(errors))}

    payload = {
        "camera_index": camera_index,
        "device_id": device_id,
        "image_width": image_shape[1],
        "image_height": image_shape[0],
        "world_unit": "mm",
        "pixel_to_conveyor_homography": homography.tolist() if homography is not None else None,
        "marker_observations": list(records.values()),
        "fit_error_mm": fit_error,
    }
    output_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def load_marker_records(input_path: Path, expected_camera_index: int | None = None,
                        expected_device_id: str | None = None) -> OrderedDict[str, dict[str, float | str]]:
    if not input_path.exists():
        return OrderedDict()
    payload = json.loads(input_path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("Saved marker JSON must be an object.")
    camera_index = payload.get("camera_index")
    if expected_camera_index is not None and camera_index is not None and int(camera_index) != expected_camera_index:
        raise ValueError(f"Saved marker JSON belongs to camera {camera_index}, not camera {expected_camera_index}.")
    if expected_device_id is not None and payload.get("device_id") != expected_device_id:
        raise ValueError("Saved marker JSON belongs to another or unverified camera device.")
    observations = payload.get("marker_observations")
    if not isinstance(observations, list):
        raise ValueError("Saved marker JSON must contain marker_observations.")
    records: OrderedDict[str, dict[str, float | str]] = OrderedDict()
    for item in observations:
        if not isinstance(item, dict):
            raise ValueError("Each saved marker observation must be an object.")
        record = build_marker_record(
            str(item["id"]),
            (float(item["pixel_u"]), float(item["pixel_v"])),
            float(item["world_x_mm"]),
            float(item["world_y_mm"]),
        )
        records[str(record["id"])] = record
    return records


def labels_for_indexes(indexes: list[int], label_text: str) -> list[str]:
    labels = [part.strip() for part in label_text.split("|") if part.strip()]
    if len(labels) == len(indexes):
        return labels
    if len(indexes) == 1 and label_text.strip():
        return [label_text.strip()]
    return [f"Camera {index}" for index in indexes]


class MarkerWindow:
    def __init__(
        self,
        camera_index: int,
        label: str,
        output_path: Path,
        prompt_marker=prompt_marker_observation,
        prompt_delete=prompt_marker_id_to_delete,
        device_id: str | None = None,
    ):
        self.camera_index = camera_index
        self.label = label
        self.output_path = output_path
        self.device_id = device_id
        self.prompt_marker = prompt_marker
        self.prompt_delete = prompt_delete
        self.observations: OrderedDict[str, dict[str, float | str]] = OrderedDict()
        self.current_point_index = 0
        self.frozen_frame = None
        self.message = "F: freeze  left click: enter name/world XY  U: undo  S: save  ESC/Q: close"
        self.message_until = 0.0
        try:
            self.observations = load_marker_records(output_path, expected_camera_index=camera_index if device_id is None else None,
                                                    expected_device_id=device_id)
        except Exception as error:
            self.set_message(f"Could not load existing markers: {error}", seconds=8)
        else:
            if self.observations:
                self.current_point_index = len(self.observations) % len(POINT_IDS)
                self.set_message(f"Loaded {len(self.observations)} existing markers from {output_path.name}.", seconds=8)

    @property
    def current_point_id(self) -> str:
        return POINT_IDS[self.current_point_index]

    def set_message(self, text: str, seconds: float = 3.0) -> None:
        self.message = text
        self.message_until = time.monotonic() + seconds

    def next_point(self) -> None:
        self.current_point_index = (self.current_point_index + 1) % len(POINT_IDS)

    def previous_point(self) -> None:
        self.current_point_index = (self.current_point_index - 1) % len(POINT_IDS)

    def on_mouse(self, event, x, y, _flags, _parameter) -> None:
        if event != cv2.EVENT_LBUTTONDOWN:
            return
        if self.frozen_frame is None:
            self.set_message("Press F to freeze first; marker clicks only apply to frozen frames.")
            return
        pixel = (float(x), float(y))
        try:
            record = self.prompt_marker(pixel, self.current_point_id)
        except Exception as error:
            self.set_message(f"Marker not added: {error}", seconds=6)
            return
        if record is None:
            self.set_message("Marker entry cancelled.")
            return
        point_id = str(record["id"])
        self.observations[point_id] = record
        self.set_message(
            f"Added {point_id}: pixel=({x}, {y}) world=({record['world_x_mm']:.0f}, {record['world_y_mm']:.0f}) mm"
        )
        self.next_point()

    def undo(self) -> None:
        if not self.observations:
            self.set_message("No marker to undo.")
            return
        point_id, _record = self.observations.popitem()
        self.set_message(f"Removed {point_id}.")

    def delete_marker(self, point_id: str) -> None:
        point_id = str(point_id).strip()
        if not point_id:
            self.set_message("Delete cancelled.")
            return
        if point_id not in self.observations:
            self.set_message(f"Marker {point_id} was not found.", seconds=5)
            return
        del self.observations[point_id]
        self.set_message(f"Deleted {point_id}. Press S to save changes.", seconds=6)

    def prompt_delete_marker(self) -> None:
        if not self.observations:
            self.set_message("No marker to delete.")
            return
        try:
            point_id = self.prompt_delete(self.observations.keys())
        except Exception as error:
            self.set_message(f"Delete failed: {error}", seconds=6)
            return
        if point_id is None:
            self.set_message("Delete cancelled.")
            return
        self.delete_marker(point_id)

    def save(self) -> None:
        if self.frozen_frame is None:
            self.set_message("Press F to freeze a frame before saving.")
            return
        try:
            homography = None
            if len(self.observations) >= 4:
                homography, _ = compute_homography_from_records(self.observations)
            save_marker_records(self.output_path, self.camera_index, self.frozen_frame.shape,
                                self.observations, homography, device_id=self.device_id)
        except Exception as error:
            self.set_message(f"Save failed: {error}", seconds=6)
            return
        if len(self.observations) >= 4:
            self.set_message(f"Saved {self.output_path.name} with homography.", seconds=6)
        else:
            self.set_message(f"Saved {self.output_path.name}; add 4+ points for homography.", seconds=6)

    def draw(self, frame, show_overlay: bool = True):
        display = frame.copy()
        if not show_overlay:
            return display
        height, width = display.shape[:2]
        top = 128
        cv2.rectangle(display, (0, 0), (width, top), (0, 0, 0), -1)
        cv2.putText(display, f"{self.label} | index {self.camera_index}", (12, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 255), 2, cv2.LINE_AA)
        cv2.putText(display, f"Mode: MARK {'FROZEN' if self.frozen_frame is not None else 'LIVE'} | Records: {len(self.observations)} | Suggested name: {self.current_point_id}", (12, 58), cv2.FONT_HERSHEY_SIMPLEX, 0.62, (255, 255, 255), 1, cv2.LINE_AA)
        cv2.putText(display, "F freeze/new freeze | left click add/replace | D delete by name | U undo | S save JSON", (12, 88), cv2.FONT_HERSHEY_SIMPLEX, 0.52, (210, 230, 255), 1, cv2.LINE_AA)
        cv2.putText(display, "V view-only fullscreen | M marking overlay | ESC/Q close", (12, 114), cv2.FONT_HERSHEY_SIMPLEX, 0.52, (210, 230, 255), 1, cv2.LINE_AA)
        if self.message and time.monotonic() <= self.message_until:
            cv2.putText(display, self.message[:120], (12, height - 16), cv2.FONT_HERSHEY_SIMPLEX, 0.58, (0, 255, 0), 1, cv2.LINE_AA)

        center = (width // 2, height // 2)
        cv2.line(display, (center[0] - 24, center[1]), (center[0] + 24, center[1]), (255, 255, 255), 1, cv2.LINE_AA)
        cv2.line(display, (center[0], center[1] - 24), (center[0], center[1] + 24), (255, 255, 255), 1, cv2.LINE_AA)

        for point_id, record in self.observations.items():
            x, y = round(record["pixel_u"]), round(record["pixel_v"])
            cv2.circle(display, (x, y), 7, (0, 255, 0), 2)
            cv2.putText(display, point_id, (x + 9, y - 8), cv2.FONT_HERSHEY_SIMPLEX, 0.62, (0, 255, 0), 2, cv2.LINE_AA)
        return display


def main() -> None:
    parser = argparse.ArgumentParser(description="Open one native camera window for frozen marker clicks.")
    parser.add_argument("--index", type=int)
    parser.add_argument("--indexes", type=parse_camera_indexes)
    parser.add_argument("--sources-json")
    parser.add_argument("--label", default="Camera")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--window-x", type=int)
    parser.add_argument("--window-y", type=int)
    parser.add_argument("--window-width", type=int, default=1280)
    parser.add_argument("--window-height", type=int, default=720)
    args = parser.parse_args()
    named_sources = parse_named_camera_sources(args.sources_json) if args.sources_json else None
    indexes = [source.camera_id for source in named_sources] if named_sources else (args.indexes or ([args.index] if args.index is not None else None))
    if not indexes:
        raise RuntimeError("Provide --index, --indexes, or --sources-json.")
    labels = [source.label for source in named_sources] if named_sources else labels_for_indexes(indexes, args.label)

    cameras = [FfmpegDirectShowCamera(source) for source in named_sources] if named_sources else [cv2.VideoCapture(index, BACKEND) for index in indexes]
    for index, camera in zip(indexes, cameras):
        if not camera.isOpened():
            for opened_camera in cameras:
                opened_camera.release()
            raise RuntimeError(f"Cannot open camera index {index}.")
        if named_sources is None:
            configure_preview_camera(camera)

    device_ids = ({source.camera_id: camera_device_id(source.device_path) for source in named_sources}
                  if named_sources else {})
    output_paths = [
        args.output.parent / camera_marker_filename(device_ids[index]) if named_sources else
        args.output if len(indexes) == 1 else args.output.parent / f"camera_{index}_marked_points.json"
        for index in indexes
    ]
    markers = {
        index: MarkerWindow(index, label, output_path, device_id=device_ids.get(index))
        for index, label, output_path in zip(indexes, labels, output_paths)
    }
    frozen_frames: list[np.ndarray] | None = None
    marking_overlay = True
    latest_frames: list[np.ndarray | None] = [None] * len(cameras)
    window_name = "OpenCV camera grid" if len(indexes) > 1 else f"OpenCV {labels[0]}"
    cv2.namedWindow(window_name, cv2.WINDOW_NORMAL)
    columns, rows = _grid_columns_rows(len(indexes))
    cv2.resizeWindow(window_name, min(args.window_width, PREVIEW_WIDTH * columns), min(args.window_height, PREVIEW_HEIGHT * rows))
    if args.window_x is not None and args.window_y is not None:
        cv2.moveWindow(window_name, args.window_x, args.window_y)

    def on_grid_mouse(event, x, y, flags, parameter) -> None:
        if event != cv2.EVENT_LBUTTONDOWN:
            return
        if not marking_overlay:
            for marker in markers.values():
                marker.set_message("View-only mode. Press M to enable marking.")
            return
        if frozen_frames is None:
            for marker in markers.values():
                marker.set_message("Press F to freeze first; marker clicks only apply to frozen frames.")
            return
        target = map_grid_click_to_source(
            x,
            y,
            camera_ids=indexes,
            frames=frozen_frames,
            cell_width=PREVIEW_WIDTH,
            cell_height=PREVIEW_HEIGHT,
        )
        if target is None:
            return
        camera_index, source_pixel = target
        markers[camera_index].on_mouse(event, int(round(source_pixel[0])), int(round(source_pixel[1])), flags, parameter)

    cv2.setMouseCallback(window_name, on_grid_mouse)

    try:
        while True:
            if frozen_frames is None:
                for position, (index, camera) in enumerate(zip(indexes, cameras)):
                    ok, frame = camera.read()
                    if ok:
                        latest_frames[position] = frame
                    else:
                        markers[index].set_message("Camera frame read failed.", seconds=6)
                        latest_frames[position] = None
                display_frames = [
                    markers[index].draw(frame, show_overlay=marking_overlay) if frame is not None else None
                    for index, frame in zip(indexes, latest_frames)
                ]
            else:
                display_frames = [
                    markers[index].draw(frame, show_overlay=marking_overlay)
                    for index, frame in zip(indexes, frozen_frames)
                ]

            cv2.imshow(window_name, build_camera_grid(display_frames, labels, PREVIEW_WIDTH, PREVIEW_HEIGHT))
            key = cv2.waitKey(1) & 0xFF
            try:
                visible = cv2.getWindowProperty(window_name, cv2.WND_PROP_VISIBLE) >= 1
            except cv2.error:
                visible = False
            if key in {27, ord("q"), ord("Q")} or not visible:
                break
            if key in {ord("f"), ord("F"), ord(" ")}:
                frozen_frames = []
                for index, camera in zip(indexes, cameras):
                    ok, fresh = camera.read()
                    if ok:
                        frozen = fresh.copy()
                        frozen_frames.append(frozen)
                        markers[index].frozen_frame = frozen
                        markers[index].set_message("Frame frozen. Left-click the printed marker cross.")
                    else:
                        fallback = np.zeros((PREVIEW_HEIGHT, PREVIEW_WIDTH, 3), dtype=np.uint8)
                        frozen_frames.append(fallback)
                        markers[index].frozen_frame = fallback
                        markers[index].set_message("Could not freeze: camera frame read failed.")
            elif key in {ord("r"), ord("R")}:
                frozen_frames = None
                for marker in markers.values():
                    marker.frozen_frame = None
                    marker.set_message("Returned to live preview.")
            elif key in {ord("n"), ord("N")}:
                for marker in markers.values():
                    marker.next_point()
                    marker.set_message(f"Suggested name: {marker.current_point_id}")
            elif key in {ord("p"), ord("P")}:
                for marker in markers.values():
                    marker.previous_point()
                    marker.set_message(f"Suggested name: {marker.current_point_id}")
            elif key in {ord("u"), ord("U")}:
                for marker in markers.values():
                    marker.undo()
            elif key in {ord("d"), ord("D")}:
                if len(markers) != 1:
                    for marker in markers.values():
                        marker.set_message("Delete by name is available when one camera window is open.", seconds=6)
                else:
                    next(iter(markers.values())).prompt_delete_marker()
            elif key in {ord("v"), ord("V")}:
                marking_overlay = False
                for marker in markers.values():
                    marker.set_message("View-only mode. Press M to show markers and controls again.", seconds=6)
            elif key in {ord("m"), ord("M")}:
                marking_overlay = True
                for marker in markers.values():
                    marker.set_message("Marking mode. Existing markers are visible.", seconds=6)
            elif key in {ord("s"), ord("S")}:
                for marker in markers.values():
                    marker.save()
    finally:
        for camera in cameras:
            camera.release()
        cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
