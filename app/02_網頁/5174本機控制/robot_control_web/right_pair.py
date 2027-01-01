"""Right paired pickup with the left arm's single-item scheduler."""
import hashlib
import json
import math
import secrets
import threading
from pathlib import Path

LINES = {"L3": 750.0, "L4": 1120.0}
# Hidden 2026-12-18 at the user's request: a saved review stays valid after
# settings or program changes; only the recognition model must still match.
# Set True to require a fresh dry run again whenever anything changes.
PAIR_DRY_RUN_REQUIRED = False
# A lone NG waits this long past the pair window for its partner, then is picked alone.
SINGLE_GRACE_S = 0.5
# L3 and L4 pick lines are 373 mm apart and the lane change runs at safe height.
# Logged 2026-12-18: 5.4-5.7 s, versus the configured 3 s lateral estimate.
PAIR_LANE_CHANGE_S = 6.0
# Jogged positions and inverse-projected world coordinates. Z is never a pick target here.
ANCHORS = {"L3": (201.76,189.10,721.8734,96.5306), "L4": (139.53,-236.41,1150.4601,34.8008)}


WINDOW_FILE = Path(__file__).resolve().parent.parent/"right_pair_reviews"/"window.json"


OFFSET_FILE = WINDOW_FILE.with_name("l4_offset.json")


def l4_offset(value=None):
    if value is None:
        value = json.loads(OFFSET_FILE.read_text(encoding="utf-8")) if OFFSET_FILE.exists() else 0.0
    if type(value) not in (int,float) or not -0.5 <= value <= 0.5:
        raise ValueError("L4 補償須在 -0.50 到 +0.50 秒之間")
    return round(value,2)


def pair_window(value=None):
    if value is None:
        value = json.loads(WINDOW_FILE.read_text(encoding="utf-8")) if WINDOW_FILE.exists() else 2.0
    if type(value) not in (int,float) or not 0.1 <= value <= 3:
        raise ValueError("雙道配對容許差需在 0.1 到 3 秒之間")
    return round(value,2)


def pair_config(raw):
    cfg = json.loads(raw)
    a = cfg["arms"]["right"]
    lanes = {l["id"]: l for l in cfg["lanes"] if l["arm"] == "right"}
    if not a.get("enabled") or set(lanes) != set(LINES) or lanes["L3"]["priority"] >= lanes["L4"]["priority"]:
        raise ValueError("需要啟用右臂並設定 L3 為內道、L4 為外道")
    for lane, (x,y,wx,wy) in ANCHORS.items():
        row = a["lanes"][lane]
        for axis, origin, dx, dy in zip(("x","y"),(x,y),a["world_x_slope"],a["world_y_slope"]):
            row[axis] = round(origin + dx*(LINES[lane]-wx) + dy*(row["world_y"]-wy), 3)
        if not math.isfinite(row["x"]+row["y"]) or math.hypot(row["x"],row["y"]) < a["min_reach_radius_mm"]:
            raise ValueError("候選點超出已設定範圍")
    a.update(follow_belt=False, continuous_path=False, stage1_dry_verified=False, lateral_move_at="safe")
    cfg["timing"]["use_item_speed"] = False
    return cfg


class RightPair:
    def __init__(self, raw, allowed=None, repeat=False):
        self.config = pair_config(raw)
        self.window = pair_window()
        self.offset = l4_offset()
        if not 0.1 <= round(self.config["timing"]["lead_time_s"]+self.offset, 3) <= 5:
            raise ValueError("共用提前量加上 L4 補償須介於 0.1 與 5 秒之間")
        self.first_cycle = None
        self.minimum_gap = 0.0
        self.allowed = allowed
        self.repeat = repeat
        self.groups_completed = 0
        self.groups_skipped = 0
        self.singles_completed = 0
        self.review_id = secrets.token_hex(16)
        self.stopped = False
        self.model_id = "configured"
        self.model_label = None
        self.model_digest = None
        self.completed = None
        self.finished = False
        self.speed_notes = {}
        self.message = "等待同批 L3、L4 兩件 NG"
        self.gap = (LINES["L4"]-LINES["L3"])/self.config["belt"]["speed_mm_s"]

    def select_model(self, folder, model_id, label, previous=None):
        path = Path(folder) / self.config["vision"]["model_path"]
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if self.allowed and (not previous or previous.model_id != model_id or previous.model_digest != digest):
            raise ValueError("辨識模型與空跑不同，請重新空跑")
        self.model_id, self.model_label, self.model_digest = model_id, label, digest

    def install(self, program):
        pair = self
        original_route = program["travel_waypoints"]
        clearance = original_route.__globals__["segment_min_radius"]
        route_scope = threading.local()

        def compact_route(start, end):
            # Retain arc points unless a shorter chord clears the base.
            route = original_route(start, end)
            result = []
            current = start
            while route:
                index = next((i for i in range(len(route)-1, 0, -1)
                              if clearance(current, route[i]) >= 170.0), 0)
                current = route[index]
                result.append(current)
                route = route[index+1:]
            return result

        def worker_route(start, end):
            if getattr(route_scope, "compact", False):
                return compact_route(start, end)
            return original_route(start, end)

        class Table(program["ItemTable"]):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                pair.speed_notes = self.speed_notes

            def _predict(self, item, pick_x):
                super()._predict(item, LINES.get(item.lane, pick_x))

        class Worker(program["ArmWorker"]):
            def __init__(self,*args,**kwargs):
                super().__init__(*args,**kwargs)
                self.l4_hover = None
                self.second = None
                self.first = None
                self.single = None
                if self.name_ != "right":
                    return
                if self.skip_box or self.scheduler.home_lane!="L3":
                    raise RuntimeError("右臂雙道需要完整送盒路線及 L3 等待點")
                self.normal_next = self.scheduler.next_job
                self.scheduler.next_job = self.next_pair

            def align_target(self, lane, item_y):
                # The camera offset is always relative to the taught lane,
                # even when our current hover point already includes it.
                hover, self.l4_hover = self.l4_hover, None
                try:
                    return super().align_target(lane, item_y)
                finally:
                    self.l4_hover = hover

            def _p(self, lane):
                nominal = super()._p(lane)
                if lane != "L4":
                    return nominal
                if self.l4_hover is not None:
                    return self.l4_hover
                return nominal

            def state(self, text, item=None):
                if self.name_ != "right":
                    return super().state(text,item)
                if text == "回等待點" and self.scheduler.home_lane == "L4" and self.second:
                    with self.table.lock:
                        y = self.second.y_mm
                        valid = self.second.status == "NG" and self.second.state == "pending"
                    if valid and y is not None and math.isfinite(y) and not self.stop_event.is_set():
                        x, target_y, offset, limited = self.align_target("L4", y)
                        if math.isfinite(x) and math.isfinite(target_y) and math.hypot(x,target_y) >= 170:
                            self.l4_hover = dict(super()._p("L4"), x=x, y=target_y)
                            pair.message = f"直接前往 L4 補償位置，橫向 {offset:+.1f} mm"
                            text = pair.message
                self.report_state(text, item)

            def queue_l4_return(self, points, label):
                if self.name_ != "right":
                    return False
                if label!="travel-home" or self.scheduler.home_lane!="L4" or len(points)<2:
                    return False
                if self.mode=="live" and (not pair.allowed or pair.minimum_gap<=0):
                    raise RuntimeError("連續搬運尚未完成同設定驗證")
                if not self.driver._last_target or self.driver._last_target[2]!=self.pts["safe_z"] or not all(z==self.pts["safe_z"] for x,y,z in points):
                    raise RuntimeError("L4 連續路線高度不符")
                self.state(f"L4 安全高度連續搬運 {len(points)} 段")
                self.driver.move_path(points,self.transfer_speed,label)
                return True

            def execute(self, job):
                if self.name_ != "right":
                    return super().execute(job)
                original = self.lead_s
                if job.lane=="L4":
                    self.lead_s += pair.offset
                try:
                    return super().execute(job)
                finally:
                    self.lead_s = original
                    self.single = None
                    if pair.repeat and self.second and self.second.state == "picked":
                        self.first = self.second = None
                        self.l4_hover = None
                        pair.message = f"已完成 {pair.groups_completed} 組，等待下一組 L3、L4 NG"

            def next_pair(self, items, now, **options):
                if pair.finished or (pair.completed and not pair.repeat):
                    return None,[]
                # Reserve time for controller settling before the existing fire deadline.
                options["prepare_s"] = 1.5
                if self.first:
                    failed = self.first if self.first.state=="missed" else self.second
                    if failed.state=="missed":
                        why = {"too_late":"對準或準備太晚","speed_mismatch":"物品速度不符"}.get(failed.reason,failed.reason)
                        if pair.repeat:
                            discarded = []
                            for item in (self.first,self.second):
                                if item.state in ("pending","assigned"):
                                    item.state,item.reason = "missed","pair_cancelled"
                                    discarded.append(item)
                            self.first = self.second = None
                            pair.groups_skipped += 1
                            pair.message = f"{failed.lane} {why}，本組略過，繼續等待下一組"
                            return None,discarded
                        pair.finished = True
                        pair.message = f"{failed.lane} 未下降（{why}）。本組已結束，不再接新件。請按停止，待收尾後重新啟動空跑。"
                        return None,[]
                    original = self.scheduler.lead_s
                    self.scheduler.lead_s += pair.offset
                    try:
                        return self.normal_next([self.second],now,**options)
                    finally:
                        self.scheduler.lead_s = original
                ready = [i for i in items if i.state=="pending" and i.status=="NG" and i.t_arrive is not None and i.lane in LINES]
                missed=[]
                for i in ready:
                    if i.t_arrive-self.lead_s-(pair.offset if i.lane=="L4" else 0)+self.late_tol_s < now:
                        i.state,i.reason="missed","too_late"
                        missed.append(i)
                if missed:
                    if not pair.message.startswith(("前後差","已配對，搬運時間不足")):
                        pair.message="已錯過下降時間，等待下一組"
                    return None,missed
                pairs=[(a,b) for a in ready for b in ready if a.lane=="L3" and b.lane=="L4"]
                if not pairs:
                    if ready: pair.message="等待另一道 NG，未等到則改單件吸取"
                    return self.next_single(ready,now,options)
                def skew(ab):
                    return abs(ab[1].t_arrive-ab[0].t_arrive-pair.gap)
                closest=min(map(skew,pairs))
                pairs=[ab for ab in pairs if skew(ab)<=pair.window+1e-6]
                if not pairs:
                    pair.message=f"前後差 {closest:.2f} 秒，超過配對上限 {pair.window:.2f} 秒"
                    return self.next_single(ready,now,options)
                if pair.allowed:
                    pairs=[(a,b) for a,b in pairs if (a.product,b.product)==pair.allowed]
                    if not pairs:
                        pair.message="產品組合與驗證不同，等待同組產品"
                        return self.next_single(ready,now,options)
                pairs=[ab for ab in pairs if all(math.isfinite(self.estimated_cycle_seconds(i)) for i in ab)]
                if not pairs:
                    pair.message="物品速度或產品檢查不符，未接續"
                    return self.next_single(ready,now,options)
                # A shorter gap means L4 is ahead. Never extend its fire deadline.
                viable=[(a,b) for a,b in pairs if b.t_arrive-pair.offset-max(a.t_arrive,now+self.lead_s)>=pair.minimum_gap]
                if not viable:
                    available=max(b.t_arrive-pair.offset-max(a.t_arrive,now+self.lead_s) for a,b in pairs)
                    pair.message=f"已配對，搬運時間不足，可用 {available:.2f} 秒，預估需 {pair.minimum_gap:.2f} 秒"
                    return self.next_single(ready,now,options)
                a,b=min(viable,key=lambda ab:(ab[0].t_arrive,skew(ab)))
                pair.message=f"已配對，兩次下降相隔 {b.t_arrive-a.t_arrive-pair.offset:.2f} 秒"
                job,missed=self.normal_next([a],now,**options)
                if job:
                    self.first,self.second=a,b
                    pair.message="已排定 L3，先對準再等待下降"
                return job,missed

            def next_single(self, ready, now, options):
                # No usable partner: after the pair window has passed, pick the
                # lone NG the way the single-item mode does, oldest arrival first.
                grace = pair.window + SINGLE_GRACE_S
                lone = sorted((i for i in ready if now >= i.t_seen + grace
                               and (not pair.allowed or i.product in pair.allowed)),
                              key=lambda i: i.t_arrive)
                missed = []
                for item in lone:
                    original = self.scheduler.lead_s, self.scheduler.lateral_s
                    if item.lane == "L4":
                        self.scheduler.lead_s += pair.offset
                    self.scheduler.lateral_s = max(self.scheduler.lateral_s, PAIR_LANE_CHANGE_S)
                    try:
                        job, more = self.normal_next([item], now, **options)
                    finally:
                        self.scheduler.lead_s, self.scheduler.lateral_s = original
                    missed += more
                    if job:
                        reason = pair.message
                        self.single = item
                        pair.message = f"{item.lane} 未能配對（{reason}），改為單件吸取"
                        return job, missed
                    if item.state == "pending":
                        break  # Too early; keep arrival order.
                return None, missed

            def back_to_centre(self, lane, at):
                super().back_to_centre(lane, at)
                # A missed single must not leave the arm parked on L4.
                if self.name_ == "right" and self.single is not None and lane != self.scheduler.home_lane:
                    self.change_lane(self.scheduler.home_lane)

            def report_state(self, text, item=None):
                if text == "等待中" and self.first and (
                    (pair.completed and not pair.repeat) or self.first.state=="missed" or self.second.state=="missed"
                ):
                    text = "本組略過，繼續等待" if pair.repeat else "本組已結束，請停止"
                if text=="等待到達" and item:
                    pair.message=f"{item.lane} 已對準，等待下降時刻"
                super().state(text,item)

            def pick_cycle(self,lane,product,at=None,item=None):
                if self.name_ != "right":
                    return super().pick_cycle(lane,product,at=at,item=item)
                if self.single is not None:
                    # Single pick: normal box route and back to the L3 hover point.
                    result=super().pick_cycle(lane,product,at=at,item=item)
                    pair.singles_completed += 1
                    pair.message=f"{lane} 單件完成，回 L3 等待"
                    return result
                # The base cycle lifts above the box then follows its normal safe-height arc.
                self.scheduler.home_lane="L4" if lane=="L3" else "L3"
                pair.message="L3 吸取、送盒後直接前往 L4" if lane=="L3" else "L4 吸取、送盒後回 L3"
                previous_route = getattr(route_scope,"compact",False)
                try:
                    route_scope.compact = lane == "L3"
                    result=super().pick_cycle(lane,product,at=at,item=item)
                finally:
                    route_scope.compact = previous_route
                    self.scheduler.home_lane="L3"
                if lane=="L3":
                    pair.first_cycle=result[1]
                if lane=="L4":
                    pair.completed=(self.first.product,product)
                    pair.groups_completed += 1
                    pair.finished=not pair.repeat
                    pair.message=("兩段完成，回 L3 接續下一組" if pair.repeat
                                  else "兩段動作完成，請停止並核對實際結果")
                return result

        program.update(ItemTable=Table, ArmWorker=Worker, travel_waypoints=worker_route,
                       load_config=lambda path:self.config)


def fingerprint(folder):
    folder=Path(folder)
    raw=(folder/"config.json").read_bytes()
    camera=json.loads(raw)["camera"]
    cal=(folder/camera["homography_file"]).read_bytes()
    digest = hashlib.sha256(raw+cal+str((pair_window(),l4_offset())).encode())
    for source in (Path(__file__), Path(__file__).with_name("retained_arm_run.py"),
                   Path(__file__).with_name("dynamic_pick_runner.py"), Path(__file__).with_name("app.py"),
                   folder/"arm_picker.py", folder/"dynamic_core.py", folder/"vision_trigger.py"):
        digest.update(hashlib.sha256(source.read_bytes()).digest())
    return raw,digest.hexdigest()


def save_review(path, runner, model_id, review_id):
    state = pair_status(runner)
    pair = getattr(runner,"pair_run",None)
    if not state["ready"] or not pair.stopped or pair.review_id != review_id or pair.model_id != model_id:
        raise ValueError("請完成該模型的雙道空跑並正常停止，再核對本組結果")
    weights = Path(runner.folder) / pair.config["vision"]["model_path"]
    if hashlib.sha256(weights.read_bytes()).hexdigest() != pair.model_digest:
        raise ValueError("模型已變更，請重新空跑")
    if not pair.first_cycle or not math.isfinite(pair.first_cycle) or pair.first_cycle <= 0:
        raise ValueError("缺少第一件搬運時間，請重新空跑")
    record = dict(version=2, first_cycle=pair.first_cycle, model_id=model_id, weights=pair.model_digest,
                  digest=runner.pair_digest, products=pair.completed)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(record), encoding="utf-8")
    temp.replace(path)


def reviewed_products(path, model_id, digest, weights, pair=None):
    try:
        row = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(row,dict) or row.get("version") != 2 or row.get("model_id") != model_id:
            return None
        products = row.get("products")
        if not isinstance(products,list) or len(products)!=2 or any(p not in ("correction-tape","eraser") for p in products):
            return None
        if (row.get("digest")==digest or not PAIR_DRY_RUN_REQUIRED) and row.get("weights")==weights:
            cycle = row.get("first_cycle")
            if type(cycle) not in (int,float) or not math.isfinite(cycle) or cycle <= 0:
                return None
            if pair is not None:
                # SDK pump_off vents 1 s. Reserve 0.15 s for dispatch overhead.
                pair.minimum_gap = cycle + 1.15
            return tuple(products)
    except (OSError, ValueError):
        pass
    return None


def pair_status(runner):
    pair=getattr(runner,"pair_run",None)
    ready=False
    if pair and pair.completed and runner.mode=="dry" and not runner.busy():
        try:
            # Completed motion and clean arm cleanup establish the dry-run
            # evidence. A later vision shutdown timeout does not erase it.
            ready=(runner.arm.status()["exit_code"]==0
                   and fingerprint(runner.folder)[1]==runner.pair_digest)
        except (ValueError,OSError,KeyError):
            pass
    return {"fixed_belt":True,"both_arms_supported":True,
            "repeating":bool(pair and pair.repeat),
            "groups_completed":pair.groups_completed if pair else 0,
            "groups_skipped":pair.groups_skipped if pair else 0,
            "singles_completed":pair.singles_completed if pair else 0,
            "speed_notes":dict(pair.speed_notes) if pair else {},
            "review_id":pair.review_id if ready and pair.stopped else None, "model_supported":True, "model_id":pair.model_id if pair else None,
            "model_label":pair.model_label if pair else None, "active":bool(pair and runner.busy()),"finished":bool(pair and pair.finished),"ready":ready,"lines":LINES,
            "products":pair.completed if pair else None,"message":pair.message if pair else ""}
