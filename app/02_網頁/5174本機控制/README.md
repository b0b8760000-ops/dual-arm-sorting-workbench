# Conveyor Vision + Mirobot Local Control

這是 Windows 本機使用的輸送帶視覺與 WLKATA Mirobot 控制原型。每一台電腦只控制直接連到該電腦的相機與手臂；網站預設只監聽 `127.0.0.1`，不對區網公開。

## 已包含的功能

- 掃描 DirectShow 相機並在本機儲存操作名稱。
- 在最終作業平面上進行相機 pixel-to-world 平面 homography 校正。
- 掃描並選擇本機序列埠，讀取、初始化與示教右手臂。
- 將輸送帶世界座標轉換為右手臂 Cartesian 座標，提供受確認保護的移動測試。

## 重要限制

- 相機名稱、相機 homography、手臂示教點與 world-to-robot 模型都和實體位置有關，**不得沿用他人的檔案**。
- 每位使用者必須在自己的最終輸送帶平面重新掃描、校正與示教。
- 動態取放仍是後續工作；目前程式與測試不等同實體閉環抓取已驗證。
- 軟體停止不是實體急停。操作手臂前必須清空工作區並依現場安全程序處理。

## 部署

請閱讀 [GitHub 部署指南](docs/GITHUB_DEPLOYMENT.md)。完成安裝後，雙擊 [點我啟動右手臂簡易版網站.bat](%E9%BB%9E%E6%88%91%E5%95%9F%E5%8B%95%E5%8F%B3%E6%89%8B%E8%87%82%E7%B0%A1%E6%98%93%E7%89%88%E7%B6%B2%E7%AB%99.bat)，再開啟 `http://127.0.0.1:5174`。

### 08 辨識環境

08 的原生視窗另外使用 `.vision-venv`，不改動手臂後端的 `robot_control_web/.venv`。首次在本機安裝 Python 3.10 後，於網站根目錄執行：

```powershell
py -3.10 -m venv .vision-venv
& .\.vision-venv\Scripts\python.exe -m pip install --upgrade pip
& .\.vision-venv\Scripts\python.exe -m pip install -r robot_control_web\vision-requirements.txt
```

`models/best_9.pt` 是內建的專題辨識模型；08 也可上傳並選擇自己訓練的 detect `.pt`。08 從相機下拉選單選一台鏡頭並另開原生視窗。模型分類、計數、X/Y、θ、速度和 CSV 僅供驗證；目前不發出手臂抓取指令。01 保存標點，02 保存平面校正。若選擇的鏡頭已拔除，08 會要求重新偵測鏡頭；相機或解析度不符時不提供平面毫米數值。

測速時一次讓一件貨物通過鏡頭，待 08 出現完成的貨物 ID 與時刻。在輸送帶量兩個實體標記的距離，計時同一件貨物通過兩標記，在 08 選該趟並輸入距離 mm、時間 s；系統顯示與相機速率的差值。至少重做三趟檢查重複性。角度仍需另外以實物和量角器核對；測速結果本身不代表手臂已能動態抓取。

## 本機資料

下列檔案刻意由 Git 忽略：`camera_profile.json`、`camera_*_homography.json`、`camera_*_marked_points.json`、`right_arm_teaching_points.json`、`right_arm_world_to_robot_affine.json`。它們是這一台電腦與這一組硬體的定位資料，不是範例設定。
