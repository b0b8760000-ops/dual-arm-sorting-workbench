# 雙手臂分流 工作台

把設備連線到動態夾取整理成八個步驟，每一步都有 3D 操作示範與通過條件：連線、手動、鏡頭、手臂、靜態夾取、辨識、時間、動態夾取。

- 前端 React 19 + Three.js + Vite（`web/`），後端 Python 3.10（`app/v4`）
- 預設使用模擬設備，不需要手臂也能走完流程

## 開啟（Windows）

```powershell
powershell -ExecutionPolicy Bypass -File app/tools/install_v4.ps1
cd web; npm install; npm run build; cd ..
app/.venv-web/Scripts/python.exe app/v4/server.py --open
```

加上 `--real` 才會連接真的手臂。

## 辨識模型

| 檔案 | 模型 |
|---|---|
| `app/08_動態吸取/best (9).pt` | YOLOv8n 原版 |
| `app/02_網頁/5174本機控制/models/presentation/YOLOv8n-20261209-s0.pt` | YOLOv8n 重新訓練 |
| `app/02_網頁/5174本機控制/models/presentation/YOLO11n-20261209-s0.pt` | YOLO11n |

模型只認得立可帶、橡皮擦與外殼上的黑線瑕疵。

## 沒有放進來的東西

- 訓練照片、現場紀錄
- 鏡頭裝置資料與雲端網址（已換成空白或範例值），金鑰一律由環境變數 `DEVICE_API_KEY` 提供
- 設定檔裡的座標與校正值屬於我們的工作站，換設備要重新校正

## 安全

軟體停止不等於實體急停。接真手臂前請清空工作範圍，並準備好實體急停。

## 維護者

沈麒瑋　｜　國立虎尾科技大學 自動化工程系

## 授權

AGPL-3.0。辨識使用 Ultralytics YOLO（AGPL-3.0），手臂模型資料來自 [WLKATA Mirobot ROS2](https://github.com/wlkata/Wlkata_Mirobot_Ros2)，權利屬原作者。
