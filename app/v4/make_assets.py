"""從 D 槽的現場截圖（只讀）裁出四張物品圖，給模擬鏡頭用。只需要跑一次。"""
import glob, os, sys
import cv2, numpy as np

SOURCE, HERE = sys.argv[1], os.path.dirname(os.path.abspath(__file__))
PICK = {"eraser_bad": "20261215-204547-23b7c24dbb71/0022_NG_eraser", "eraser_good": "20261215-203747-52098699d176/0052_OK_eraser",
        "tape_bad": "20261215-171924-c360bbf0957c/0003_NG_correction", "tape_good": "20261215-180708-d7e355323f46/0032_OK_correction"}
SIZE = {"eraser_bad": 49, "eraser_good": 45, "tape_bad": 112, "tape_good": 112}
for name, start in PICK.items():
    path = glob.glob(os.path.join(SOURCE, *start.split("/")) + "*")[0]
    image = cv2.imdecode(np.fromfile(path, np.uint8), 1)
    h, w = image.shape[:2]
    mask = np.full((h, w), cv2.GC_PR_BGD, np.uint8)
    mask[:16], mask[-16:], mask[:, :16], mask[:, -16:] = 0, 0, 0, 0
    mask[40:h - 40, w // 2 - 12:w // 2 + 12] = cv2.GC_FGD
    mask[24:h - 24, 24:w - 24][mask[24:h - 24, 24:w - 24] != 1] = cv2.GC_PR_FGD
    cv2.grabCut(image, mask, None, np.zeros((1, 65)), np.zeros((1, 65)), 8, cv2.GC_INIT_WITH_MASK)
    solid = np.isin(mask, (1, 3)).astype(np.uint8)
    n, labels, stats, _ = cv2.connectedComponentsWithStats(solid)
    solid = (labels == 1 + stats[1:, 4].argmax()).astype(np.uint8)
    solid = cv2.morphologyEx(solid, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))
    ys, xs = np.nonzero(solid)
    y0, y1, x0, x1 = ys.min(), ys.max() + 1, xs.min(), xs.max() + 1
    out = np.dstack([image, cv2.GaussianBlur(solid * 255, (3, 3), 0)])[y0:y1, x0:x1]
    scale = SIZE[name] * 4.0 / out.shape[0]
    out = cv2.resize(out, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    print(name, out.shape, "寬", out.shape[1] / 4.0, "mm")
    os.makedirs(os.path.join(HERE, "assets"), exist_ok=True)
    cv2.imencode(".png", out)[1].tofile(os.path.join(HERE, "assets", name + ".png"))
