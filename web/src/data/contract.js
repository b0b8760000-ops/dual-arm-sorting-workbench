// 資料來源的約定。畫面只透過這些函式拿資料、下指令，不知道背後是假資料還是真的後端。
// 之後接後端時，照同一份約定寫一個 createBackendSource()，在 data/index.js 換掉即可。
//
//   fake            true = 假資料（畫面會一直標「假資料」）
//   load()          → Promise<{ progress }>           讀回進度與設備狀態
//   saveProgress(p) 存進度
//   getState()      → DeviceState（每次改變都是新物件）
//   subscribe(fn)   → 取消函式
//
// 下面每個動作都回傳 Promise<Result>；失敗不丟例外，而是說清楚是哪一個、什麼原因：
//   { ok: true } 或 { ok: false, failures: [{ device, code, ... }] }；中途被取消是 { ok: false, cancelled: true, failures: [] }
//
// 連線
//   claim(checks)       取得控制權。checks 必須四項都是 true，照實送出，不代填。
//   scanCameras()       掃描三台鏡頭。注意：現有後端掃描時會讓兩臂斷線，所以一定排在接手臂之前。
//   connectArms(ids)    接手臂，不走位。
//   homeArms(ids, confirmed) 回原點，手臂會動；confirmed：人員已離開。右臂先、左臂後，不同時動。
//   verifyConnection()  重新核對：三台有畫面、兩臂回過原點。只讀，不動。
//   quickCheck(stageId) 沿用上次時的快速核對。
//   release()           重做第 1 關：放掉控制權與連線。
//   viewCamera(id)      開畫面來看。不掃描，不影響手臂。
//
// 手動（兩支手臂合起來一次只做一件事；正在動就回 busy，不排隊）
//   jog({ arm, dir, step, speed, confirmed })      手臂方向（例 "+X"）走 step mm
//   jogJoint({ arm, joint, step, speed, confirmed }) joint 0～5，走 step 度
//   movePose({ arm, pose, speed, confirmed })      六軸一起送
//   moveTo({ arm, xyz, speed, confirmed })         手臂座標（世界座標先由畫面換算好）
//   suction({ arm, action, confirmed })            action："on" 吸、"off" 關、"blow" 吹。只知道送出了，不知道有沒有吸到
//   jog 可以帶 zone："belt" 對十字與量皮帶高度（可以低到皮帶面）、"bin" 收集盒那一區；不帶就是一般手動範圍
//   confirmed 必須是使用者剛剛按過的確認；沒有就回 not-confirmed。
//   範圍：左右臂都檢查，超出回 out-of-range（附 name、side、limit、unit）或 unreachable，手臂不動。
//
// 第 3 關 鏡頭（只讀，不動手臂。量到的結果跟著 progress 存，不會覆蓋原本那組）
//   freezeCamera({ camera })                       拍一張來標點 → { ok, shot: { id, url, size: [寬, 高] } }，轉正後的大小（左右鏡頭是直的 720×1280）；url 是 null 就用 3D 假影像。看不到十字回 no-cross
//   refinePoint({ camera, shot, pixel })           點完自動對到十字中心 → { ok, pixel, found }；附近沒有十字 found 是 false，照原本點的位置
//   turnCamera({ camera, turn })                   這台的原始畫面要順時針轉 0／90／180／270 度才是正的。存在這個現場；量過的換算自動跟著換，定格作廢
//     畫面、標點、放大鏡、找物品一律用轉正後的座標；只有寫給動態程式的檔用原始畫面，由後端換算
//   solveCamera({ camera, shot, points, checks })        算誤差，不寫入 → { ok, result: { pass, limit, model, points: [{ id, error }], checks: [{ id, error }], blame } }
//     shot：點是在哪一張上標的；那張已經作廢回 old-shot
//   checkCamera({ camera, shot, calibration, point })    沿用上次的快速核對：量一點 → { ok, result: { pass, limit, error } }。calibration 是 null 就用這一組存的
//     points／point：{ id, pixel: [u, v], world: [x, y] }。blame：{ kind: "point" | "check", id, error } 最可能錯的那一點；怪到 point 時，points 的誤差用「不含那一點」算
//
// 第 4 關 手臂
//   goWorld({ arm, world: [x, y], height, points, saved, zone, cross, lane, speed, confirmed })
//                                                  先升高、繞過去、再降到離皮帶 height mm → { ok, want: [x, y] } 算出來的手臂座標
//     points：已經對好的點，用來推算下一點；沒有點時只能走到附近。saved：用已存的換算（快速核對，points 可以是 null）
//     cross：正要對哪一個十字（"fit.3"、"check.A"）；lane：正要量哪一道的高度
//   solveArm({ arm, points })                      { ok, result: { pass, limit, model, points: [{ id, error }], blame } }，points：{ id, world, arm: [x, y] }
//   再往下會壓到皮帶時 jog 回 touching，手臂不動。
//
// 第 5 關 靜態夾取（可以略過：沒做、略過、要重驗都不擋後面。四道 × 兩種物品各 1 次。輸送帶要人停；沒有感測器，吸到與進盒都要人看）
//   findItem({ arm, lane, product })               用同一邊的鏡頭找 → { ok, item: { product, lane, x, y } }；找不到回 not-found
//   pickOnce({ arm, item, speed, confirmed })      夾起、放盒、回來。ok 只代表動作做完，不代表真的吸到或進盒
//
// 第 6 關 辨識（輸送帶要人開；手臂不動）
//   listModels()                                   [{ id, name, classes: ["tape", "eraser", "defect"], now }]
//   importModel(file)                              匯入 .pt：打得開、三類都認得才留下，回 { id, had }；had＝本來就有。退回 model-file、model-big、model-kind、model-broken、model-short、model-save
//   useModel({ id })                               打不開回 model-broken；少了類別回 model-short（附 missing）
//   judgeNext({ expect: { product, bad, lane }, model })  等下一件離開主鏡頭 → { ok, verdict: "good" | "defect" | "unknown" }
//
// 第 7 關 時間
//   輸送帶是定速（使用者 2026-12-25）：帶速由人用碼表量，鏡頭測速只當參考，從頭到尾不能拿來跳過物品或改到達時間。
//   timeBelt({ distance, seconds })                橡皮擦走過兩個記號（mm）花幾秒 → { ok, trial: { speed, seconds, distance } }；距離 200～3000、秒數 3～600、帶速 5～80，超出回 out-of-range
//   typeBelt({ speed })                            直接輸入已知的帶速 → { ok, speed }
//   measureBelt()                                  鏡頭自己測一次 → { ok, speed }，只給人對照，不留紀錄。沒等到回 no-eraser
//   timeArm({ arm, lane, product, speed, confirmed }) 空的走一圈（不開吸盤）→ { ok, trial: { descend: 秒, cycle: 秒 } }
//     來源：timing/arm-run（現有只有右臂，左臂要新做）。descend＝下指令到吸盤到帶面。
//
// 第 8 關與展示的運轉
//   startDynamic({ mode, belt, lead: { right, left }, toBox, live, auto, confirmed, calibrated }) → { ok, run: 這次運轉的代號 }
//     mode："check" 只看（手臂不動）、"dry" 空跑、"live" 單件實吸、"mix" 混放、"show" 展示。只有 live 是 true 才開吸盤。
//     校正沒過（calibrated 不是 true）就拒絕。belt、lead 寫進這一組的設定檔再啟動，不動別組。
//     pair: true 右臂雙道（第 3、4 道各自的吸取位置，連著吸），extra 第 4 道多提前幾秒。右臂伸不到回 pair-reach。
//     auto 只有假資料用：自己一直放料。真的由人放，後端忽略它。
//     寫入前一定先回 config-confirm（附 token、changes），畫面列出每一欄、人按了確認，再帶 write: token 送一次。
//   restoreConfig()                  這一組的設定回到上一份，也要先確認 → { ok, stages: 那時候第 2～8 關的量測結果 }。沒有上一份回 no-history；「原本」那組回 read-only
//   listDevices() → { ok, cameras: [{ id, name, picture }], ports: [{ name, word }], now: { cameras: { main: id }, ports: { right: "COM3" } } }  認設備：會先全部斷線
//   setDevices({ cameras, ports })   哪個位置用哪一台、哪支手臂接哪個埠；只能在斷線時改。回 changed: { cameras, ports }
//   pointAt({ camera, x, y }) → { ok, x, y, lane }   鏡頭畫面上一點（0～1）在皮帶上的座標 mm；還沒校正回 not-calibrated
//   tryVision()                      第 6 關試看：辨識開著、主鏡頭畫面有框；每幾秒叫一次，不叫了後端自己關
//   getConf() → { ok, conf: { item, eraser, tape }, limits }   信心值 0～1：物品、兩種物品各自的瑕疵
//   setConf({ conf })                開著的辨識馬上跟著變；寫進設定檔一樣等下次啟動確認
//   getTune() → { ok, tune: { arms: { right: { travel, down, hover, safe, radius } }, first: { right: "L3" } }, limits, belt }  運轉設定；速度 mm/秒、其餘 mm
//   setLead({ lead: { right, left }, side, extra })   運轉中改提前量、左右微調（mm，正的往 Y＋）、雙道第 4 道多提前（秒），下一件就用；沒在運轉回 not-ready
//   switchRun({ mode: "check"｜"dry"｜"show", live, toBox, pair, extra, confirmed })   運轉中換模式：馬上回，手臂做完手上這件才換，換好前 snapshot 的 run.switching 是 true；從只看換成會動的要 confirmed
//   cameraWindow()                   運轉、試看時，把主鏡頭畫面另開成桌面視窗
//   setTune({ arms, first })         只記下來；下次啟動時照例列出欄位、確認了才寫進設定檔。超出回 out-of-range
//   endDynamic()                     做完手上這件才結束，最多約 45 秒。這不是急停。手臂先停、鏡頭後停。
//   readShow()                       → Promise<Snapshot>。只讀；工作台與展示網都用它，約每 0.5 秒問一次。
//
// Snapshot（t 單位秒，從這次啟動起算）。沒寫的都是現有 /api/dynamic-run/show 就有的；★ 要新做，☆ 有資料但要改介面：
//   run       null | { id, mode, live, toBox, startedAt, endedAt, ending }   時間是毫秒
//   t、rate   後端回這一包時是第幾秒；播放倍速，真後端固定 1
//   counts    { ok, ng, unknown }            ☆ 從啟動累計（現有只數最近 500 行，跑久會少）
//   arms      { right: { done, missed }, left }    ☆ 累計。done＝手臂做完一圈，不代表真的吸到
//   boxes     { "right.tape": 次數, … }       ☆ 累計「放盒動作做完」的次數，不代表真的進盒；空跑不計
//   missed    { too_late: 次數, … }  ☆ 累計。不會有「帶速不符」：皮帶是定速，不因測速跳過
//   items     最近 24 件 [{ id, eid, product, lane, y, arm,
//               seen: { t, x }               ★ 「拍到」：物品第一次完整進到主鏡頭的時間與位置（現有只走 UDP）
//               judgedAt, verdict: "good" | "defect" | "unknown", speed   離開鏡頭後才有
//               image                        ★ 按編號取截圖的網址；null 就畫示意圖
//               steps: [{ name, t }]         ★ 手臂做到哪一步的清單（現有只給目前這一步，短的會漏）。名稱見 show-view.js 的 STAGE
//               result: "done" | "missed" | null, reason, resultAt, down, cycle, lateMs, offset
//               fake                         只有假資料有：3D 用來演「其實沒吸到、早晚差幾 mm」。真後端不會有，畫面也不顯示成數據 }]
//   issues    [{ id, arm, code: "arm-stopped" | "arm-lost" | "vision-stopped" | "closed", t }]   ☆ 程式結束代碼不是 0
//   running   { vision, arm }；quiet ★ 幾秒沒收到辨識程式的消息。兩者用來判斷資料中斷
//   values    { belt, lead: { right, left }, arm: { right: { travel, down }, left } }   設定值，不是即時量測
//   unlocked  ★ 這一組的第 8 關過了沒；沒過，展示網只播示範
//   物品離開鏡頭後的位置（帶速推算）與手臂關節（照 steps 演）是示意，不是量到的。
//
// DeviceState：
//   session   這一次開機的代號；改變就表示第 1 關要重做
//   turns     { main, left, right } 每台鏡頭的畫面轉了幾度
//   replaced  true＝工作台在別的頁面打開了，這一頁不能再下指令（結束除外）
//   claimed   有沒有拿到控制權
//   cameras   { main, left, right } → { state: "idle" | "busy" | "ok" | "fail", live }   live 是 false：這台沒開著，畫面停在最後一張（真鏡頭一次只開一台）
//   arms      { right, left } → { port, link: "off" | "busy" | "on" | "fail" | "lost",
//               home: "no" | "busy" | "yes" | "fail"   yes = 這次連線回過原點，不代表現在就在原點
//               pose   停下時讀到的六軸角度（度）。home 不是 yes 時只供畫圖，不要當成讀數
//               moving null | { to, ms }  正在走去哪裡。移動中讀不到角度，3D 先照這個演示，停下再用 pose 對齊
//               suction "off" | "on" | "blow" }
//   task      正在做關卡步驟時的代號，否則 null
//   dynamic   null | { mode, ending, run }   動態運轉中；run 是這次運轉的代號。重新整理網頁不會讓它停，回來要能按結束
//   item      null | { id, product, bad, arm, lane, x, y, at: "belt" | "held" | "bin" | "floor", bin: [x, y] }   第 5 關正在處理的那一件；真後端給找到的位置就好
//   watch     null | { id, product, bad, lane, ms, verdict }   第 6 關正在經過主鏡頭的那一件；離開鏡頭後才有 verdict
//   paper     { "camera.main.4": [dx, dy] }   只有假資料用：假影像裡哪一張十字紙歪了多少
//
// device：camera.main、camera.left、camera.right、arm.right、arm.left、server
// code：  camera-missing、arm-unreachable、arm-lost、home-failed、move-failed、not-ready、not-confirmed、
//         no-cross、not-found、no-eraser、model-broken、model-short、touching、too-close、out-of-range、old-shot、old-page、no-history、read-only、config-confirm、unreachable、busy、dynamic、not-calibrated、no-answer

export const CHECK_IDS = Object.freeze(["program", "camera", "people", "estop"]);
export const CAMERA_IDS = Object.freeze(["main", "left", "right"]);
export const ARM_IDS = Object.freeze(["right", "left"]); // 回原點的順序：右先左後

export const allChecked = (checks) => CHECK_IDS.every((id) => checks?.[id] === true);
export const camerasReady = (state) => CAMERA_IDS.every((id) => state.cameras[id].state === "ok");
export const armsLinked = (state) => ARM_IDS.every((id) => state.arms[id].link === "on");
export const armsHome = (state) => armsLinked(state) && ARM_IDS.every((id) => state.arms[id].home === "yes");
export const connectionReady = (state) => state.claimed && camerasReady(state) && armsHome(state);
/** 連好之後又壞掉（斷線、停在半路、重開）。正在回原點不算。 */
export const connectionBroken = (state) => !state.claimed
  || CAMERA_IDS.some((id) => ["idle", "fail"].includes(state.cameras[id].state))
  || ARM_IDS.some((id) => !["on", "busy"].includes(state.arms[id].link) || ["no", "fail"].includes(state.arms[id].home));
export const armLost = (state) => ARM_IDS.some((id) => state.arms[id].link === "lost");
/** 有東西正在動或正在做，這時不能再送別的動作。 */
export const isBusy = (state) => Boolean(state.task) || ARM_IDS.some((id) => state.arms[id].moving || state.arms[id].home === "busy" || state.arms[id].link === "busy")
  || CAMERA_IDS.some((id) => state.cameras[id].state === "busy");
