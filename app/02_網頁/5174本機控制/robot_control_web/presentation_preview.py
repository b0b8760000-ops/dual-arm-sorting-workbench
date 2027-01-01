"""Display the annotated 08 frame in V3 without opening a second camera."""

import os
import queue
import runpy
import sys
import threading
import time
from pathlib import Path


def write_frames(cv2, frames, destination):
    staging = destination.with_suffix(".tmp")
    while True:
        frame = frames.get()
        try:
            height, width = frame.shape[:2]
            if width > 1280:
                frame = cv2.resize(frame, (1280, max(1, round(height * 1280 / width))), interpolation=cv2.INTER_AREA)
            ok, jpeg = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 78])
            if ok:
                staging.write_bytes(jpeg.tobytes())
                os.replace(staging, destination)
        except (OSError, cv2.error):
            # A late or failed preview frame never interrupts detection.
            continue


def main():
    import cv2

    destination = Path(os.environ.pop("V3_PRESENTATION_FRAME"))
    frames = queue.Queue(maxsize=1)
    thread = threading.Thread(target=write_frames, args=(cv2, frames, destination), daemon=True)
    thread.start()
    native_show = cv2.imshow
    last = 0.0

    def show(name, frame):
        nonlocal last
        if name != "YOLO -> Arm + Render":
            return native_show(name, frame)
        now = time.monotonic()
        if now - last >= 0.2 and frames.empty():
            last = now
            frames.put_nowait(frame.copy())

    cv2.imshow = show
    vision = Path.cwd() / "vision_trigger.py"
    sys.path.insert(0, str(vision.parent))
    runpy.run_path(str(vision), run_name="__main__")


if __name__ == "__main__":
    main()
