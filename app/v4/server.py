"""V4 後端：一個程式開一個埠，同時給網站和資料。只聽本機。
python server.py [--port 埠] [--data 資料夾] [--open] [--real]
預設是模擬設備，開在 5185，不占現有網站的 5175；真設備才用 5175。真設備要同時給 --real 和環境變數 V4_DEVICES=real，少一個都不啟動。
"""

import argparse
import collections
import json
import os
import secrets
import socket
import sys
import threading
import urllib.request
import webbrowser
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import geo  # noqa: E402
import v4_guard  # noqa: E402 - 擋牆沒裝好就不啟動

import uvicorn  # noqa: E402
from fastapi import FastAPI, Request, Response  # noqa: E402
from fastapi.responses import JSONResponse  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402
from starlette.concurrency import run_in_threadpool  # noqa: E402

OLD_PORTS = (5175, 5174, 8001, 8000)  # 現有網站與手臂服務用的；真設備時全部要空著，才確定沒有別的程式在用手臂
NO_STORE = {"Cache-Control": "no-store"}
MODEL_MAX = 500 * 1024 * 1024  # 匯入的模型最大多少
OLD_PAGE = {"ok": False, "failures": [{"device": "server", "code": "old-page"}]}


def port_free(port):
    with socket.socket() as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            probe.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def already_v4(page, real):
    """這個埠上的是不是 V4，而且設備種類一樣。"""
    try:
        with urllib.request.urlopen(page + "api/v4/hello", timeout=3) as answer:
            return json.load(answer).get("mode") == ("real" if real else "sim")
    except (OSError, ValueError):
        return False


def lacking(real, data, site):
    """開之前先看少了什麼：網頁、模型；第一次開真設備還要原來那組校正。回傳缺的檔案。"""
    import store as files
    need = [Path(site) / "index.html", files.PICKING / "config.json", files.PICKING / "best (9).pt"]
    if real and not (Path(data) / "real" / "groups" / "original" / "manifest.json").exists():
        need += [files.CONTROL / name for name in ("overhead_measurement_calibrations.json", "right_arm_web_world_to_robot_affine.json", "right_arm_web_teaching_points.json", "right_arm_web_box_poses.json", "arms/left")]
    return [path for path in need if not path.exists()]


def make_app(service, port, site=None):
    import eyes
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    seen, seen_lock = collections.OrderedDict(), threading.Lock()

    @app.middleware("http")
    async def only_here(request: Request, go):
        """別的網站不能叫這台電腦的手臂動：網址要是本機，改東西的還要帶自己的標頭。"""
        if request.headers.get("host") not in hosts:
            return JSONResponse({"error": "host"}, 403)
        origin = request.headers.get("origin")
        if request.method != "GET" and (request.headers.get("x-v4") != "1" or (origin and origin.split("//")[-1] not in hosts)):
            return JSONResponse({"error": "origin"}, 403)
        return await go(request)

    @app.get("/api/v4/hello")
    def hello(page: str = ""):
        if page:  # 工作台打開：之後由這一頁操作。展示網只看，不帶
            service.take_page(page)
        return JSONResponse({"mode": "real" if service.real else "sim", "session": service.session, "tool": geo.TOOL, "progress": service.store.progress, "state": service.state()}, headers=NO_STORE)

    @app.get("/api/v4/state")
    async def state(since: int = -1):
        return JSONResponse(await run_in_threadpool(service.wait_state, since, 12.0), headers=NO_STORE)

    @app.get("/api/v4/show")
    def show():
        if "show.cut" in service.faults:  # 模擬「資料中斷」
            return JSONResponse({"error": "cut"}, 503)
        return JSONResponse(service.read_show(), headers=NO_STORE)

    @app.post("/api/v4/progress")
    async def progress(request: Request, page: str = ""):
        body = await request.json()
        if service.stale(page):
            return JSONResponse(OLD_PAGE, headers=NO_STORE)
        result = await run_in_threadpool(service.call_progress, body)
        return JSONResponse(result, headers=NO_STORE)

    @app.post("/api/v4/do/{name}")
    async def do(name: str, request: Request):
        try:
            body = await request.json()
            args, mark = body.get("args") or {}, str(body.get("id") or "")
            assert isinstance(args, dict)
        except Exception:  # noqa: BLE001
            return JSONResponse({"ok": False, "failures": [{"device": "server", "code": "bad-request"}]})
        if service.stale(str(body.get("page") or ""), name):
            return JSONResponse(OLD_PAGE, headers=NO_STORE)
        with seen_lock:  # 同一次按下重送（網路重試）只做一次
            if not mark or mark in seen:
                return JSONResponse({"ok": False, "failures": [{"device": "server", "code": "busy"}]})
            seen[mark] = True
            while len(seen) > 500:
                seen.popitem(last=False)
        return JSONResponse(await run_in_threadpool(service.call, name, args, None if name in ("endDynamic", "release") or name.startswith("sim.") else str(body.get("page") or "")), headers=NO_STORE)

    @app.post("/api/v4/models")
    async def add_model(request: Request, name: str = "", page: str = ""):
        """匯入模型：檔案邊收邊寫，不全部放進記憶體。檢查沒過就刪掉。"""
        no = lambda code: JSONResponse({"ok": False, "failures": [{"device": "server", "code": code}]}, headers=NO_STORE)
        if service.stale(page):
            return JSONResponse(OLD_PAGE, headers=NO_STORE)
        if not name.lower().endswith(".pt"):
            return no("model-file")
        if not service.claimed:
            return no("not-ready")
        if service.run or service.starting:
            return no("dynamic")
        part, size = service.store.root / "models" / "in" / f"{secrets.token_hex(6)}.pt", 0  # 先放 in，清單不會看到還沒檢查的
        try:
            part.parent.mkdir(parents=True, exist_ok=True)
            with open(part, "wb") as file:
                async for piece in request.stream():
                    size += len(piece)
                    if size > MODEL_MAX:
                        return no("model-big")
                    file.write(piece)
            if not size:
                return no("model-file")
            return JSONResponse(await run_in_threadpool(service.take_model, name, part, page), headers=NO_STORE)
        except OSError as error:
            print(f"[模型] {error!r}", flush=True)
            return no("model-save")
        finally:
            try:
                part.unlink(missing_ok=True)
            except OSError:
                pass

    def picture(data):
        return Response(data, media_type="image/jpeg", headers=NO_STORE) if data else Response(status_code=404, headers=NO_STORE)

    @app.get("/api/v4/cameras/{camera}.jpg")
    def camera(camera: str, w: int = 0, lines: int = 0):
        return picture(service.picture(camera, w if 160 <= w <= 1280 else 0, bool(lines)))

    @app.get("/api/v4/found/{key}.jpg")
    def found(key: str):
        return picture(service.found_shots.get(key))

    @app.get("/api/v4/shots/{shot}.jpg")
    def shot(shot: str):
        kept = service.shots.get(shot)
        return picture(None if kept is None else eyes.jpeg(kept[0], 95))

    @app.get("/api/v4/runs/{run}/items/{number}.jpg")
    def item(run: str, number: int):
        now = service.show_run
        return picture(now.image(number) if now and now.id == run else None)

    if site and Path(site).is_dir():
        app.mount("/", StaticFiles(directory=site, html=True), name="site")
    return app


ASK = """
  真設備：手臂真的會動

    1. 一個人站在實體急停旁邊
    2. 其他手臂控制程式、WLKATA Studio、相機程式都關了
    3. 手臂、鏡頭、氣源都接好了

  都好了，輸入 YES 再按 Enter："""


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=int(os.environ.get("V4_PORT", 0)))
    parser.add_argument("--data", default=str(HERE.parent / "v4_data"))
    parser.add_argument("--site", default=str(HERE.parent.parent / "web" / "site_v3"))
    parser.add_argument("--open", action="store_true", help="開好後打開網頁；已經開著就只打開網頁")
    parser.add_argument("--real", action="store_true")
    parser.add_argument("--ask", action="store_true", help="真設備：先在視窗裡問過才開")
    args = parser.parse_args()
    args.port = args.port or (5175 if args.real else 5185)
    page = f"http://127.0.0.1:{args.port}/"
    if args.open and not port_free(args.port) and already_v4(page, args.real):
        print(f"\n  已經開著了，只幫你打開網頁。\n  {'真設備' if args.real else '模擬設備'}在先前那個視窗裡跑；這個視窗可以關，關了不會停。\n")
        webbrowser.open(page)
        return
    if args.real != v4_guard.real():
        raise SystemExit("要用真設備，--real 和 V4_DEVICES=real 必須一起給；現在只有一個，不啟動。")
    gone = lacking(args.real, args.data, args.site)
    if gone:
        raise SystemExit("\n  缺少檔案，先不開：\n" + "\n".join(f"    {path}" for path in gone) + "\n")
    if args.real and args.ask and input(ASK).strip().upper() != "YES":
        print("\n  沒有開啟。")
        return
    if args.real:
        taken = [port for port in OLD_PORTS if not port_free(port)]
        if taken:
            raise SystemExit(f"其他程式正在用 {taken}，可能也在用手臂。先關掉它，再開 V4。")
    # 先占住網址，再碰設備：占不到就代表已經開了一個
    holds = []
    for port in {args.port, *(OLD_PORTS if args.real else ())}:
        hold = socket.socket()
        hold.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            hold.bind(("127.0.0.1", port))
        except OSError:
            raise SystemExit(f"{port} 已經有程式在用，不啟動。") from None
        holds.append((port, hold))
    import store as files
    from service import Service
    try:
        service = Service(args.data, args.real)
    except files.Damaged as error:
        raise SystemExit(f"\n  存檔壞了，先不開，也沒有覆蓋任何東西。\n    {error}\n  整個 {args.data} 不要動。\n") from None
    app = make_app(service, args.port, args.site)
    main_socket = next(hold for port, hold in holds if port == args.port)
    print(f"V4 後端｜{'真設備' if args.real else '模擬設備'}｜{page}", flush=True)
    if args.open:
        threading.Timer(1.0, webbrowser.open, (page,)).start()
    try:
        uvicorn.Server(uvicorn.Config(app, log_level="warning")).run(sockets=[main_socket])
    finally:
        service.close()


if __name__ == "__main__":
    main()
