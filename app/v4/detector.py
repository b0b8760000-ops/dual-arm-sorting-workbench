"""在辨識環境裡待命：讀模型有哪些類別、在一張影像上找物品。一行 JSON 進、一行 JSON 出。"""
import json
import sys

sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
sys.stdin.reconfigure(encoding="utf-8")
answer = sys.stdout
sys.stdout = sys.stderr  # 套件自己印的字不能混進回覆
models = {}


def load(path):
    if path not in models:
        from ultralytics import YOLO
        models.clear()
        models[path] = YOLO(path)
    return models[path]


for line in sys.stdin:
    try:
        job = json.loads(line)
        model = load(job["model"])
        reply = {"ok": True, "task": model.task, "names": [str(name) for name in model.names.values()]}
        if job.get("image"):
            import cv2
            import numpy as np
            frame = cv2.imdecode(np.fromfile(job["image"], np.uint8), cv2.IMREAD_COLOR)
            boxes = model.predict(frame, conf=job.get("conf", 0.25), imgsz=640, verbose=False)[0].boxes
            reply["found"] = [{"name": model.names[int(one.cls)], "conf": float(one.conf), "box": one.xyxy[0].tolist()} for one in boxes]
    except Exception as error:  # noqa: BLE001 - 壞模型要回得來
        reply = {"ok": False, "error": f"{type(error).__name__}: {error}"}
    answer.write(json.dumps(reply, ensure_ascii=False) + "\n")
    answer.flush()
