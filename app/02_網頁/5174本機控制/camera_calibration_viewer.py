"""Inspect and stabilize one webcam before conveyor-plane calibration.

This program does not control the conveyor or either Mirobot.
"""

import argparse
import time

import cv2
import numpy as np


BACKEND = cv2.CAP_DSHOW


def parse_resolution(value):
    try:
        width_text, height_text = value.lower().split("x", maxsplit=1)
        width, height = int(width_text), int(height_text)
    except ValueError as error:
        raise argparse.ArgumentTypeError("Resolution must look like 1280x720.") from error

    if width <= 0 or height <= 0:
        raise argparse.ArgumentTypeError("Resolution values must be positive.")
    return width, height


def parse_camera_indexes(value):
    try:
        indexes = [int(part.strip()) for part in value.split(",")]
    except ValueError as error:
        raise ValueError("Camera indexes must look like 1,2,3,4.") from error
    if not 2 <= len(indexes) <= 4:
        raise ValueError("Use between two and four camera indexes.")
    return indexes


def safe_get(camera, property_id):
    value = camera.get(property_id)
    return value if value is not None else float("nan")


def read_actual_settings(camera):
    return {
        "width": safe_get(camera, cv2.CAP_PROP_FRAME_WIDTH),
        "height": safe_get(camera, cv2.CAP_PROP_FRAME_HEIGHT),
        "fps": safe_get(camera, cv2.CAP_PROP_FPS),
        "autofocus": safe_get(camera, cv2.CAP_PROP_AUTOFOCUS),
        "focus": safe_get(camera, cv2.CAP_PROP_FOCUS),
        "auto_exposure": safe_get(camera, cv2.CAP_PROP_AUTO_EXPOSURE),
        "exposure": safe_get(camera, cv2.CAP_PROP_EXPOSURE),
        "auto_white_balance": safe_get(camera, cv2.CAP_PROP_AUTO_WB),
        "white_balance": safe_get(camera, cv2.CAP_PROP_WB_TEMPERATURE),
    }


def format_value(value):
    return f"{value:g}" if isinstance(value, (int, float)) else str(value)


def build_status_lines(requested, actual):
    focus_request = "unchanged" if requested["focus"] is None else format_value(requested["focus"])
    return [
        f"Requested: {requested['width']}x{requested['height']} @ {requested['fps']:g} FPS",
        f"Actual:    {actual['width']:g}x{actual['height']:g} @ {actual['fps']:g} FPS",
        f"Focus: requested {focus_request} | autofocus actual {actual['autofocus']:g} | focus actual {actual['focus']:g}",
        f"Exposure: manual requested {requested['exposure']:g} | auto actual {actual['auto_exposure']:g} | actual {actual['exposure']:g}",
        f"White balance: manual requested {requested['white_balance']:g} | auto actual {actual['auto_white_balance']:g} | actual {actual['white_balance']:g}",
    ]


def configure_camera(camera, requested):
    camera.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
    camera.set(cv2.CAP_PROP_FRAME_WIDTH, requested["width"])
    camera.set(cv2.CAP_PROP_FRAME_HEIGHT, requested["height"])
    camera.set(cv2.CAP_PROP_FPS, requested["fps"])
    camera.set(cv2.CAP_PROP_BUFFERSIZE, 1)

    # DirectShow drivers may ignore unsupported manual controls. Readbacks show this.
    camera.set(cv2.CAP_PROP_AUTO_EXPOSURE, 0.25)
    camera.set(cv2.CAP_PROP_EXPOSURE, requested["exposure"])
    camera.set(cv2.CAP_PROP_AUTO_WB, 0)
    camera.set(cv2.CAP_PROP_WB_TEMPERATURE, requested["white_balance"])
    if requested["focus"] is not None:
        camera.set(cv2.CAP_PROP_AUTOFOCUS, 0)
        camera.set(cv2.CAP_PROP_FOCUS, requested["focus"])


def configure_preview_camera(camera, width, height, fps):
    camera.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
    camera.set(cv2.CAP_PROP_FRAME_WIDTH, width)
    camera.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
    camera.set(cv2.CAP_PROP_FPS, fps)
    camera.set(cv2.CAP_PROP_BUFFERSIZE, 1)


def draw_status(frame, lines, measured_fps):
    display = frame.copy()
    overlay_height = min(display.shape[0], 34 + len(lines) * 28)
    cv2.rectangle(display, (0, 0), (display.shape[1], overlay_height), (0, 0, 0), -1)
    for line_number, line in enumerate(lines):
        cv2.putText(
            display,
            line,
            (12, 28 + line_number * 27),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.54,
            (0, 255, 255),
            1,
            cv2.LINE_AA,
        )
    cv2.putText(
        display,
        f"Measured capture FPS: {measured_fps:.1f} | p: print values | q: quit",
        (12, overlay_height - 8),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.54,
        (255, 255, 255),
        1,
        cv2.LINE_AA,
    )
    return display


def print_settings(requested, actual):
    print("\n--- CAMERA SETTINGS ---")
    for line in build_status_lines(requested, actual):
        print(line)
    print("-----------------------\n")


def fit_frame(frame, width, height):
    scale = min(width / frame.shape[1], height / frame.shape[0])
    resized = cv2.resize(frame, (round(frame.shape[1] * scale), round(frame.shape[0] * scale)))
    output = np.zeros((height, width, 3), dtype=np.uint8)
    top = (height - resized.shape[0]) // 2
    left = (width - resized.shape[1]) // 2
    output[top : top + resized.shape[0], left : left + resized.shape[1]] = resized
    return output


def build_preview_status_lines(indexes, actual_settings, measured_fps):
    return [
        f"Actual {actual['width']:g}x{actual['height']:g} @ {actual['fps']:g} | measured {fps:.1f} FPS"
        for _, actual, fps in zip(indexes, actual_settings, measured_fps)
    ]


def build_camera_cell(frame, label, width, height, status_line=""):
    if frame is None:
        cell = np.zeros((height, width, 3), dtype=np.uint8)
        cv2.putText(cell, "NO SIGNAL", (max(10, width // 5), height // 2), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 0, 255), 2)
    else:
        cell = fit_frame(frame, width, height)
    cv2.rectangle(cell, (0, 0), (width, 58), (0, 0, 0), -1)
    cv2.putText(cell, label, (10, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (0, 255, 255), 2, cv2.LINE_AA)
    if status_line:
        cv2.putText(cell, status_line, (10, 49), cv2.FONT_HERSHEY_SIMPLEX, 0.43, (230, 230, 230), 1, cv2.LINE_AA)
    return cell


def grid_labels(labels):
    return labels + ["UNUSED"] * (4 - len(labels))


def build_camera_grid(frames, labels, width, height, status_lines=None):
    status_lines = status_lines or []
    if len(frames) == 2:
        return cv2.hconcat([
            build_camera_cell(frames[0], labels[0], width, height, status_lines[0] if len(status_lines) > 0 else ""),
            build_camera_cell(frames[1], labels[1], width, height, status_lines[1] if len(status_lines) > 1 else ""),
        ])

    labels = grid_labels(labels)
    cells = []
    for index in range(4):
        frame = frames[index] if index < len(frames) else None
        label = labels[index]
        status = status_lines[index] if index < len(status_lines) else ""
        cells.append(build_camera_cell(frame, label, width, height, status))
    return cv2.vconcat([cv2.hconcat(cells[:2]), cv2.hconcat(cells[2:])])


def get_screen_size():
    try:
        import ctypes

        user32 = ctypes.windll.user32
        return user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
    except (AttributeError, OSError):
        return 1280, 720


def should_close_preview(key, window_is_visible):
    return key in {ord("q"), 27} or not window_is_visible


def run_single_camera(args, resolution, fps):
    requested = {
        "width": resolution[0],
        "height": resolution[1],
        "fps": fps,
        "exposure": args.exposure,
        "white_balance": args.white_balance,
        "focus": args.focus,
    }
    camera = cv2.VideoCapture(args.index, BACKEND)
    if not camera.isOpened():
        raise RuntimeError(f"Cannot open camera index {args.index} with DirectShow.")

    configure_camera(camera, requested)
    time.sleep(1)
    actual = read_actual_settings(camera)
    print_settings(requested, actual)
    print("Place a sample object on the moving belt and inspect blur/reflection. Press q in the image window to quit.")

    cv2.namedWindow("Camera calibration viewer", cv2.WINDOW_NORMAL)
    last_fps_time = time.perf_counter()
    frame_count = 0
    measured_fps = 0.0
    try:
        while True:
            ok, frame = camera.read()
            if not ok:
                print("Camera frame read failed.")
                break

            frame_count += 1
            now = time.perf_counter()
            elapsed = now - last_fps_time
            if elapsed >= 1.0:
                measured_fps = frame_count / elapsed
                frame_count = 0
                last_fps_time = now
                actual = read_actual_settings(camera)

            cv2.imshow("Camera calibration viewer", draw_status(frame, build_status_lines(requested, actual), measured_fps))
            key = cv2.waitKey(1) & 0xFF
            if key == ord("q"):
                break
            if key == ord("p"):
                actual = read_actual_settings(camera)
                print_settings(requested, actual)
    finally:
        camera.release()
        cv2.destroyAllWindows()


def run_camera_preview(indexes, resolution, fps):
    cameras = [cv2.VideoCapture(index, BACKEND) for index in indexes]
    for camera in cameras:
        if camera.isOpened():
            configure_preview_camera(camera, resolution[0], resolution[1], fps)

    print(f"Camera preview: {indexes} at {resolution[0]}x{resolution[1]} @ {fps:g} FPS")
    print("This preview does not change focus, exposure, or white balance. Press q in the image window to quit.")
    actual_settings = [
        read_actual_settings(camera) if camera.isOpened() else {"width": float("nan"), "height": float("nan"), "fps": float("nan")}
        for camera in cameras
    ]
    for index, actual in zip(indexes, actual_settings):
        print(f"Camera {index}: actual {actual['width']:g}x{actual['height']:g} @ {actual['fps']:g} FPS")
    screen_width, screen_height = get_screen_size()
    cell_width, cell_height = screen_width // 2, screen_height // 2
    window_name = "Camera preview"
    cv2.namedWindow(window_name, cv2.WINDOW_NORMAL)
    cv2.resizeWindow(window_name, min(screen_width, 1600), min(screen_height, 900))
    frame_counts = [0] * len(cameras)
    measured_fps = [0.0] * len(cameras)
    last_fps_time = time.perf_counter()
    try:
        while True:
            frames = []
            for index, camera in enumerate(cameras):
                ok, frame = camera.read() if camera.isOpened() else (False, None)
                frames.append(frame if ok else None)
                if ok:
                    frame_counts[index] += 1

            now = time.perf_counter()
            elapsed = now - last_fps_time
            if elapsed >= 1.0:
                measured_fps = [count / elapsed for count in frame_counts]
                frame_counts = [0] * len(cameras)
                last_fps_time = now
                actual_settings = [
                    read_actual_settings(camera) if camera.isOpened() else {"width": float("nan"), "height": float("nan"), "fps": float("nan")}
                    for camera in cameras
                ]

            labels = [f"Camera {index}" for index in indexes]
            status_lines = build_preview_status_lines(indexes, actual_settings, measured_fps)
            cv2.imshow(window_name, build_camera_grid(frames, labels, cell_width, cell_height, status_lines))
            key = cv2.waitKey(1) & 0xFF
            try:
                window_is_visible = cv2.getWindowProperty(window_name, cv2.WND_PROP_VISIBLE) >= 1
            except cv2.error:
                window_is_visible = False
            if should_close_preview(key, window_is_visible):
                break
    finally:
        for camera in cameras:
            camera.release()
        cv2.destroyAllWindows()


def main():
    parser = argparse.ArgumentParser(description="Inspect one camera or preview four cameras.")
    parser.add_argument("--index", type=int, default=2, help="Single-camera index; default: 2")
    parser.add_argument("--indexes", type=parse_camera_indexes, help="Two to four preview indexes, for example: 3,4")
    parser.add_argument("--resolution", type=parse_resolution, help="Requested camera mode")
    parser.add_argument("--fps", type=float, help="Requested capture FPS")
    parser.add_argument("--exposure", type=float, default=-6, help="Requested manual DirectShow exposure")
    parser.add_argument("--white-balance", type=float, default=4500, help="Requested manual white-balance temperature")
    parser.add_argument("--focus", type=float, help="Manual focus value. Omit until a clear value is known.")
    args = parser.parse_args()

    if args.indexes:
        resolution = args.resolution or (640, 480)
        fps = args.fps or 15
        run_camera_preview(args.indexes, resolution, fps)
    else:
        resolution = args.resolution or (1280, 720)
        fps = args.fps or 30
        run_single_camera(args, resolution, fps)


if __name__ == "__main__":
    main()
