import unittest,threading
from types import SimpleNamespace
from pathlib import Path
from .retained_arm_run import load_program
from .right_pair import RightPair,fingerprint

class RightPairTests(unittest.TestCase):
    def setUp(self):
        folder=Path(__file__).resolve().parents[3]/"08_動態吸取"
        self.m=m=load_program(folder)
        raw,_=fingerprint(folder)
        self.pair=RightPair(raw)
        self.pair.offset=0.0
        self.original_route=m["travel_waypoints"]
        self.pair.install(m)
        cfg=self.pair.config
        self.cfg=cfg
        lanes=m["lanes_from_config"](cfg)
        self.table=m["ItemTable"](cfg,lanes,["right"])
        a=cfg["arms"]["right"]
        pts=m["arm_points"]("right",a,lanes,cfg)
        self.moves=[]
        driver=SimpleNamespace(move=lambda *args:self.moves.append(args))
        self.worker=m["ArmWorker"]("right",a,pts,cfg,lanes,self.table,None,driver,"dry",False,threading.Event())
        self.worker.report_state=lambda *args:None
        m["time"]=SimpleNamespace(time=lambda:0,sleep=lambda _:None)
        for lane in ("L4","L3"):
            self.table.handle(dict(type="track",event_id=lane,lane=lane,product="eraser",status="PENDING",speed_mm_s=self.table.belt_speed,speed_full_mm_s=self.table.belt_speed,x_mm=280,y_mm=a["lanes"][lane]["world_y"],t=100))
            self.table.handle(dict(type="gone",event_id=lane,status="NG"))
        self.a,self.b=[self.table.items[k] for k in ("L3","L4")]
    def next(self,t):
        return self.worker.scheduler.next_job(self.table.items.values(),t,prepare_s=.35,alignment_s=self.worker.alignment_seconds)[0]
    def test_both_directions(self):
        self.assertAlmostEqual(self.b.t_arrive-self.a.t_arrive,self.pair.gap)
        for first in ("eraser","correction-tape"):
            self.a.product=first
            self.assertEqual(self.next(self.a.t_arrive-self.worker.lead_s-.2).lane,"L3")
            self.worker.pick_cycle("L3",first)
            self.a.state="picked"
            self.assertEqual(self.worker.scheduler.current_lane,"L4")
            self.assertEqual(self.moves[-1][0],self.worker._p("L4")["x"])
            self.assertEqual(self.next(self.b.t_arrive-self.worker.lead_s-.2).lane,"L4")
            self.worker.pick_cycle("L4",self.b.product)
            self.assertEqual(self.worker.scheduler.current_lane,"L3")
            self.assertIsNone(self.next(self.b.t_arrive))
            self.setUp()
    def test_first_transfer_clearance(self):
        import math
        for product in ("correction-tape", "eraser"):
            self.setUp()
            original = self.original_route
            installed = self.m["travel_waypoints"]
            self.worker.pick_cycle("L3", product)
            self.assertIs(self.m["travel_waypoints"], installed)
            label = "travel-home" if product == "correction-tape" else "travel-box"
            points = [m[:2] for m in self.moves if m[-1] == label]
            start = self.moves[next(i for i,m in enumerate(self.moves) if m[-1]==label)-1][:2]
            old = original(start, points[-1])
            self.assertLess(len(points), len(old))
            for a,b in zip([start]+points, points):
                self.assertGreaterEqual(original.__globals__["segment_min_radius"](a,b),170)
            def length(route):
                return sum(math.dist(a,b) for a,b in zip([start]+route, route))
            self.assertLess(length(points), length(old))
            print(product,len(old),len(points),length(old)-length(points))

    def test_live_loop_accepts_next_group(self):
        self.pair.repeat=True
        worker=self.worker
        worker.results=SimpleNamespace(add=lambda *args,**kwargs:None)
        self.m["sleep_until"]=lambda _:None
        for group in range(2):
            if group:
                self.a=self.track_sample("L3",24.46,24.46,25,1.2,t=200)
                self.b=self.track_sample("L4",24.46,24.46,25,1.2,t=200)
            for item in (self.a,self.b):
                fire=item.t_arrive-worker.lead_s
                job=self.next(fire-1)
                self.assertIsNotNone(job)
                self.m["time"].time=lambda:fire
                worker.execute(job)
                self.assertEqual(item.state,"picked")
            self.assertEqual(self.pair.groups_completed,group+1)
            self.assertFalse(self.pair.finished)
            self.assertIsNone(worker.first)
            self.assertIsNone(worker.second)
            self.assertEqual(worker.scheduler.current_lane,"L3")

    def test_public_start_selects_both_arms_and_live_loop(self):
        import json
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from fastapi.testclient import TestClient
        from .app import create_app
        from .hardware import HardwareManager
        from .retained_arm_run import RetainedArmProcess
        from .dynamic_pick_runner import DynamicPickRunner
        from .test_initialization_api import FakeStore
        def forbidden(*args,**kwargs):
            raise AssertionError("test attempted hardware access")
        source=Path(__file__).resolve().parents[3]/"08_動態吸取"
        config=json.loads((source/"config.json").read_text(encoding="utf-8"))
        config["camera"]["homography_file"]=str(source/config["camera"]["homography_file"])
        config["vision"]["model_path"]=str(source/config["vision"]["model_path"])
        captured={}
        def prepare(process,ports):
            captured["ports"]=ports
            process.program=load_program(source)
        def start(runner,mode,**options):
            captured.update(mode=mode,plan=options["plan"],repeat=runner.pair_run.repeat)
        with TemporaryDirectory() as folder:
            root=Path(folder)/"host/web/site"
            root.mkdir(parents=True)
            dynamic=root.parent.parent/"08_動態吸取"
            dynamic.mkdir()
            (dynamic/"config.json").write_text(json.dumps(config),encoding="utf-8")
            for name in ("arm_picker.py","dynamic_core.py","vision_trigger.py"):
                (dynamic/name).write_text("# offline fixture",encoding="utf-8")
            hardware=HardwareManager(forbidden,lambda:[],arm_factory=forbidden)
            app=create_app(project_root=root,store=FakeStore(root/"store"),hardware=hardware,
                           retain_arm_connection=True)
            with TestClient(app) as client, patch.object(RetainedArmProcess,"prepare",prepare), \
                 patch.object(DynamicPickRunner,"start",start), \
                 patch("robot_control_web.app.reviewed_products",return_value=("correction-tape",)*2):
                response=client.post("/api/quick/right-pair/start",json={"mode":"live","confirmed":True,
                    "route_confirmed":True,"dry_verified":True,"model_id":"configured"})
                self.assertEqual(response.status_code,201,response.text)
            self.assertEqual(set(captured["ports"]),{"left","right"})
            self.assertEqual(set(captured["plan"][0]),{"left","right"})
            self.assertEqual(captured["plan"][1],{"L1":"left","L2":"left","L3":"right","L4":"right"})
            self.assertTrue(captured["repeat"])

    def test_loop_skips_failed_pair_then_accepts_next(self):
        self.pair.repeat=True
        self.assertIsNotNone(self.next(self.a.t_arrive-self.worker.lead_s-1))
        self.a.state,self.a.reason="missed","too_late"
        job,discarded=self.worker.next_pair(list(self.table.items.values()),self.a.t_arrive)
        self.assertIsNone(job)
        self.assertEqual(discarded,[self.b])
        self.assertEqual(self.b.reason,"pair_cancelled")
        self.assertFalse(self.pair.finished)
        self.assertEqual(self.pair.groups_skipped,1)
        a=self.track_sample("L3",24.46,24.46,25,1.2,t=200)
        self.track_sample("L4",24.46,24.46,25,1.2,t=200)
        self.assertEqual(self.next(a.t_arrive-self.worker.lead_s-1).item,a)

    def test_left_arm_uses_single_item_scheduler_during_right_pair(self):
        self.assertIsNotNone(self.next(self.a.t_arrive-self.worker.lead_s-1))
        message=self.pair.message
        config=self.cfg
        lanes=self.m["lanes_from_config"](config)
        table=self.m["ItemTable"](config,lanes,["left","right"])
        settings=dict(config["arms"]["left"],follow_belt=False,continuous_path=False)
        points=self.m["arm_points"]("left",settings,lanes,config)
        moves=[]
        worker=self.m["ArmWorker"]("left",settings,points,config,lanes,table,
            SimpleNamespace(add=lambda *args,**kwargs:None),
            SimpleNamespace(move=lambda *args:moves.append(args)),"dry",False,threading.Event())
        self.m["sleep_until"]=lambda _:None
        for index in range(2):
            table.handle(dict(type="track",event_id=f"left-{index}",lane="L1",product="correction-tape",
                status="PENDING",x_mm=280,y_mm=settings["lanes"]["L1"]["world_y"],t=100+index*100))
            table.handle(dict(type="gone",event_id=f"left-{index}",status="NG"))
            item=table.items[f"left-{index}"]
            fire=item.t_arrive-worker.lead_s
            job,missed=worker.scheduler.next_job(table.items.values(),fire-8)
            self.assertFalse(missed)
            self.assertIsNotNone(job)
            self.m["time"].time=lambda:fire
            worker.execute(job)
            self.assertEqual(item.state,"picked")
        self.assertEqual(sum(move[-1]=="down-pick" for move in moves),2)
        self.assertEqual(self.pair.message,message)
        self.assertIsNone(self.pair.completed)

    def test_right_route_selection_does_not_change_other_threads(self):
        entered,release=threading.Event(),threading.Event()
        errors=[]
        def move(*args):
            self.moves.append(args)
            if args[-1]=="down-pick":
                entered.set()
                if not release.wait(3):
                    raise RuntimeError("test synchronization timed out")
        self.worker.driver.move=move
        def run():
            try:
                self.worker.pick_cycle("L3","correction-tape")
            except Exception as error:
                errors.append(error)
        thread=threading.Thread(target=run)
        thread.start()
        try:
            self.assertTrue(entered.wait(3))
            start,end=(-22.76,177.98),(139.61,-206.228)
            self.assertEqual(self.m["travel_waypoints"](start,end),self.original_route(start,end))
        finally:
            release.set()
            thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertFalse(errors)
    def test_direct_l4(self):
        for product in ("eraser","correction-tape"):
            for delta in (-10,0,14.1):
                self.setUp()
                w=self.worker
                self.a.product=product
                self.next(self.a.t_arrive-w.lead_s-.2)
                self.b.y_mm+=delta
                expected=w.align_target("L4",self.b.y_mm)
                original=dict(w.pts["lanes"]["L4"])
                w.pick_cycle("L3",product)
                self.assertEqual(self.moves[-1][:2],expected[:2])
                self.assertEqual(self.moves[-1][-1],"down-hover")
                self.assertEqual(w.alignment_seconds(self.b),0)
                self.assertEqual(w.align_target("L4",self.b.y_mm),expected)
                self.assertEqual(w.pts["lanes"]["L4"],original)
                self.b.y_mm+=3
                self.assertGreater(w.alignment_seconds(self.b),0)
                self.assertAlmostEqual(w.align_target("L4",self.b.y_mm)[2],delta+3)
    def test_execute_direct_and_stop(self):
        for mode,stop,late in (("dry",False,False),("live",False,False),("dry",True,False),("dry",False,True)):
            self.setUp()
            w=self.worker
            w.mode=mode
            pump=[]
            w.driver.pump_on=lambda:pump.append("on")
            w.driver.pump_off=lambda:pump.append("off")
            w.results=SimpleNamespace(add=lambda *args,**kwargs:None)
            self.a.product=self.b.product="correction-tape"
            self.next(self.a.t_arrive-w.lead_s-.2)
            self.b.y_mm+=14.1
            self.b.measured_speed=44.16  # The short reading must not veto the fire command.
            target=w.align_target("L4",self.b.y_mm)
            w.pick_cycle("L3",self.a.product)
            self.a.state="picked"
            self.moves.clear()
            pump.clear()
            fire=self.b.t_arrive-w.lead_s
            job=self.next(fire-.05)
            waits=[]
            self.m["sleep_until"]=waits.append
            self.m["time"].time=lambda:fire+(1 if late else 0)
            if stop:
                w.stop_event.set()
            w.execute(job)
            if late or stop:
                self.assertFalse(self.moves or waits or pump or self.pair.completed)
            else:
                self.assertEqual(waits,[fire])
                self.assertEqual(self.moves[0][-1],"down-pick")
                self.assertEqual(self.moves[0][:2],target[:2])
                self.assertEqual(pump,["on","off"] if mode=="live" else [])
    def test_model_bound_to_dry_run(self):
        from tempfile import TemporaryDirectory
        folder=Path(__file__).resolve().parents[3]/"08_動態吸取"
        raw,_=fingerprint(folder)
        with TemporaryDirectory() as d:
            path=Path(d)/"mock.pt"
            path.write_bytes(b"one")
            live=RightPair(raw,("eraser","eraser"))
            for pair in (self.pair,live):
                pair.config["vision"]["model_path"]=str(path)
            self.pair.select_model(d,"first","First")
            live.select_model(d,"first","First",self.pair)
            with self.assertRaises(ValueError):
                live.select_model(d,"second","Second",self.pair)
            path.write_bytes(b"two")
            with self.assertRaises(ValueError):
                live.select_model(d,"first","First",self.pair)
            self.assertEqual(fingerprint(folder)[0],raw)
    def test_saved_review_after_restart(self):
        from unittest import mock
        with mock.patch("robot_control_web.right_pair.PAIR_DRY_RUN_REQUIRED",True):
            self._saved_review_after_restart()
    def _saved_review_after_restart(self):
        from tempfile import TemporaryDirectory
        from .right_pair import save_review,reviewed_products
        folder=Path(__file__).resolve().parents[3]/"08_動態吸取"
        digest=fingerprint(folder)[1]
        pair=self.pair
        pair.select_model(folder,"configured","default")
        proc=SimpleNamespace(status=lambda:dict(exit_code=0))
        runner=SimpleNamespace(folder=folder,pair_run=pair,pair_digest=digest,mode="dry",
                               arm=proc,vision=proc,busy=lambda:False)
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/"record.json"
            def save():
                save_review(path,runner,"configured",pair.review_id)
            with self.assertRaises(ValueError): save()
            pair.completed=("eraser","correction-tape")
            pair.first_cycle=13.161
            with self.assertRaises(ValueError): save()
            pair.stopped=True
            with self.assertRaises(ValueError): save_review(path,runner,"configured","stale")
            runner.busy=lambda:True
            with self.assertRaises(ValueError): save()
            runner.busy=lambda:False
            runner.arm=SimpleNamespace(status=lambda:dict(exit_code=1))
            with self.assertRaises(ValueError): save()
            runner.arm=proc
            runner.vision=SimpleNamespace(status=lambda:dict(exit_code=1))
            save()
            runner.pair_run=None
            reviewed_products(path,"configured",digest,pair.model_digest,pair)
            self.assertAlmostEqual(pair.minimum_gap,14.311)
            self.assertEqual(reviewed_products(path,"configured",digest,pair.model_digest),pair.completed)
            for args in [("other",digest,pair.model_digest),("configured","changed",pair.model_digest),
                         ("configured",digest,"changed")]:
                self.assertIsNone(reviewed_products(path,*args))
            path.write_text("{")
            self.assertIsNone(reviewed_products(path,"configured",digest,pair.model_digest))

    def track_sample(self,lane,recent,full,n,span,x=280,t=100,status="NG"):
        key=str(len(self.table.items))
        self.table.handle(dict(type="track",event_id=key,lane=lane,product="correction-tape",
            status="PENDING",x_mm=x,y_mm=104.5 if lane=="L3" else 56.0,t=t,speed_mm_s=recent,
            speed_full_mm_s=full,speed_full_n=n,speed_full_span_s=span))
        self.table.handle(dict(type="gone",event_id=key,status=status))
        return self.table.items[key]

    def test_fixed_belt_both_lanes(self):
        for lane in ("L3","L4"):
            for span in (.95,1.01):
                item=self.track_sample(lane,25.4,27.357,21,span)
                self.assertEqual(item.speed_used,self.table.belt_speed)
                self.assertEqual(item.t_arrive,item.belt_only_arrival)

    def test_last_pair_replay(self):
        self.table.items.clear()
        a=self.track_sample("L3",28.24,26.718,23,.9,281.99,1797323859.3453925)
        b=self.track_sample("L4",25.49,26.08,22,.9,279.25,1797323858.9686687)
        self.assertEqual(a.measured_speed,28.24)
        self.assertEqual(a.speed_used,self.table.belt_speed)
        self.assertAlmostEqual(b.t_arrive,1797323893.3411136,places=4)
        self.assertIsNone(self.next(1797323864.47))
        self.assertEqual(self.next(a.t_arrive-self.worker.lead_s-1.5).item,a)

    def test_recent_dry_run_replay(self):
        for row in [
            (29.6,24.645,23,282.07,1797324465.371317,28.15,27.342,21,279.69,1797324465.2482982),
            (26.83,26.893,20,281.13,1797324503.0845842,44.16,44.161,9,276.78,1797324502.5709949),
        ]:
            self.setUp()
            self.table.items.clear()
            recent, full, frames, x, seen, l4_recent, l4_full, l4_frames, l4_x, l4_seen = row
            a = self.track_sample("L3", recent, full, frames, 1.1, x, seen)
            b = self.track_sample("L4", l4_recent, l4_full, l4_frames, 1.1, l4_x, l4_seen)
            self.assertEqual(a.measured_speed, recent)
            self.assertEqual(b.measured_speed, l4_recent)
            self.assertEqual(a.speed_used, b.speed_used, self.table.belt_speed)
            self.assertEqual(self.next(a.t_arrive-self.worker.lead_s-1).item,a)

    def test_camera_speeds_only_recorded(self):
        self.table.items.clear()
        for recent,full in [(10.93,10.934),(24,0),(25,31),(25,-2),(44.16,44.161),(None,None)]:
            item=self.track_sample("L4",recent,full,23,1.1)
            self.assertEqual(item.state,"pending")
            self.assertEqual(item.measured_speed,recent)
            self.assertEqual(item.full_speed,full)
            self.assertEqual(item.speed_used,self.table.belt_speed)
            self.assertEqual(item.t_arrive,item.belt_only_arrival)
        for recent,full,n,span in [(44.16,44.16,9,1.1),(0,10,20,.65),(22,None,5,.2)]:
            item=self.track_sample("L4",recent,full,n,span)
            self.assertEqual(item.state,"pending")
            self.assertEqual(item.speed_used,self.table.belt_speed)
        undecided=self.track_sample("L3",None,None,2,.1,status="UNDECIDED")
        self.assertEqual(undecided.state,"passed")
        self.assertIsNone(self.next(100))

    def test_invalid_tracking_still_blocks_dispatch(self):
        item=self.track_sample("L4",24.46,24.46,23,1.1,x=float("nan"))
        self.assertEqual((item.state,item.reason),("missed","invalid_tracking"))

    def test_l4_only_queue(self):
        w=self.worker
        queued=[]
        z=w.pts["safe_z"]
        w.transfer_speed=4800
        w.driver._last_target=(-22.76,177.98,z)
        w.driver.move_path=lambda *args:queued.append(args)
        pts=[(96.4,163.73,z),(176.49,70.35,z),(182.6,-52.51,z),(150.71,-206.08,z)]
        self.assertFalse(w.queue_l4_return(pts,"travel-home"))
        w.scheduler.home_lane="L4"
        self.assertFalse(w.queue_l4_return(pts,"travel-box"))
        with self.assertRaises(RuntimeError):w.queue_l4_return(pts+[(150,-206,75)],"travel-home")
        self.assertTrue(w.queue_l4_return(pts,"travel-home"))
        self.assertEqual(queued,[(pts,4800,"travel-home")])
        w.mode="live"
        with self.assertRaises(RuntimeError):w.queue_l4_return(pts,"travel-home")
        self.pair.allowed=("correction-tape",)*2
        self.pair.minimum_gap=14
        self.assertTrue(w.queue_l4_return(pts,"travel-home"))

    def test_offset_fire_and_restore(self):
        for delta in (.2,-.2):
            self.setUp()
            w=self.worker
            lead=w.lead_s
            self.pair.offset=delta
            first=self.next(self.a.t_arrive-lead-.05)
            self.assertEqual(first.fire_at,self.a.t_arrive-lead)
            w.pick_cycle("L3",self.a.product)
            self.a.state="picked"
            fire=self.b.t_arrive-(lead+delta)
            job=self.next(fire-.05)
            self.assertAlmostEqual(job.fire_at,fire)
            self.assertEqual(w.scheduler.lead_s,lead)
            waits=[]
            self.m["sleep_until"]=waits.append
            self.m["time"].time=lambda:fire
            w.results=SimpleNamespace(add=lambda *args,**kwargs:None)
            w.execute(job)
            self.assertEqual(waits,[fire])
            self.assertEqual(w.lead_s,lead)

    def test_lone_l4_picked_alone(self):
        self.a.status="OK"
        lead=self.worker.lead_s
        self.pair.offset=.3
        fire=self.b.t_arrive-lead-.3
        from .right_pair import PAIR_LANE_CHANGE_S
        lateral=PAIR_LANE_CHANGE_S+self.worker.alignment_seconds(self.b)
        self.assertIsNone(self.next(fire-lateral-1.6))
        self.assertEqual(self.b.state,"pending")
        self.assertEqual(self.worker.scheduler.lateral_s,self.cfg["timing"]["lateral_move_s"])
        job=self.next(fire-lateral-1.4)
        self.assertEqual((job.item,job.lane),(self.b,"L4"))
        self.assertIs(self.worker.single,self.b)
        self.assertAlmostEqual(job.fire_at,self.b.t_arrive-lead-.3)
        self.assertEqual(self.worker.scheduler.lead_s,lead)
        self.assertIn("單件",self.pair.message)
        self.worker.pick_cycle("L4",self.b.product)
        self.assertEqual(self.worker.scheduler.current_lane,"L3")
        self.assertEqual(self.worker.scheduler.home_lane,"L3")
        self.assertIsNone(self.pair.completed)
        self.assertEqual(self.pair.singles_completed,1)
    def test_lone_l3_waits_for_partner_then_picked_alone(self):
        self.b.status="OK"
        t_seen=self.a.t_seen
        self.assertIsNone(self.next(t_seen+self.pair.window))
        self.assertIn("等待另一道",self.pair.message)
        self.assertEqual(self.a.state,"pending")
        self.assertIsNone(self.worker.single)
        job=self.next(self.a.t_arrive-self.worker.lead_s-.2)
        self.assertEqual(job.item,self.a)
        self.assertIs(self.worker.single,self.a)
        installed=self.m["travel_waypoints"]
        self.worker.pick_cycle("L3",self.a.product)
        self.assertEqual(self.worker.scheduler.current_lane,"L3")
        self.assertEqual(self.moves[-1][:2],(self.worker._p("L3")["x"],self.worker._p("L3")["y"]))
        self.assertIs(self.m["travel_waypoints"],installed)
        self.assertIsNone(self.pair.first_cycle)
        self.assertIsNone(self.worker.first)
    def test_lone_l4_too_late_for_lane_change(self):
        self.a.status="OK"
        from .right_pair import PAIR_LANE_CHANGE_S
        fire=self.b.t_arrive-self.worker.lead_s-self.pair.offset
        self.assertIsNone(self.next(fire-PAIR_LANE_CHANGE_S+1))
        self.assertEqual((self.b.state,self.b.reason),("missed","too_late"))
    def test_missed_single_returns_to_l3(self):
        self.a.status="OK"
        w=self.worker
        w.change_lane("L4")
        w.single=self.b
        w.back_to_centre("L4",(0,0))
        self.assertEqual(w.scheduler.current_lane,"L3")
        self.assertEqual(self.moves[-1][:3],(w._p("L3")["x"],w._p("L3")["y"],w._p("L3")["hover_z"]))
    def test_single_execute_clears_flag(self):
        self.b.status="OK"
        w=self.worker
        fire=self.a.t_arrive-w.lead_s
        job=self.next(fire-.2)
        self.m["sleep_until"]=lambda _:None
        self.m["time"].time=lambda:fire
        w.results=SimpleNamespace(add=lambda *args,**kwargs:None)
        w.execute(job)
        self.assertEqual(self.a.state,"picked")
        self.assertIsNone(w.single)
        self.assertEqual(self.pair.singles_completed,1)
    def test_live_single_only_verified_products(self):
        self.b.status="OK"
        self.pair.allowed=("correction-tape","correction-tape")
        self.a.product="eraser"
        self.assertIsNone(self.next(self.a.t_arrive-self.worker.lead_s-.2))
        self.a.product="correction-tape"
        self.assertEqual(self.next(self.a.t_arrive-self.worker.lead_s-.2).item,self.a)
    def test_lone_items_in_arrival_order(self):
        self.b.t_arrive+=self.pair.window+.01
        lead=self.worker.lead_s
        self.assertIsNone(self.next(self.a.t_arrive-lead-5))
        self.assertEqual((self.a.state,self.b.state),("pending","pending"))
        self.assertEqual(self.next(self.a.t_arrive-lead-.2).item,self.a)
    def test_no_stale(self):
        self.assertIsNone(self.next(self.b.t_arrive+1))
    def test_short_speed_ignored_by_scheduler(self):
        self.b.measured_speed=44.16
        self.assertEqual(self.next(self.a.t_arrive-self.worker.lead_s-.5).item,self.a)
    def test_pair_window_and_live_time(self):
        for offset, minimum, accepted in [(-.76,0,True),(-.76,14.311,True),(-.76,14.5,False),
                                         (-1.9,14.311,False),(2,14.311,True),(2.01,0,False)]:
            self.setUp()
            self.pair.window=2
            self.pair.minimum_gap=minimum
            self.b.t_arrive+=offset
            job=self.next(self.a.t_arrive-self.worker.lead_s-.2)
            self.assertAlmostEqual(job.fire_at,self.a.t_arrive-self.worker.lead_s)
            self.assertEqual(self.worker.single is None,accepted)
            if not accepted:
                self.assertIs(job.item,self.a)
                self.assertIn("單件",self.pair.message)
                if offset<0:
                    self.assertIn("搬運時間不足",self.pair.message)

    def test_hidden_dry_run_keeps_old_review(self):
        import json,tempfile
        from . import right_pair
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/"configured.json"
            path.write_text(json.dumps(dict(version=2,first_cycle=11.989,model_id="configured",weights="w",
                                            digest="old",products=["correction-tape"]*2)),encoding="utf-8")
            original=right_pair.PAIR_DRY_RUN_REQUIRED
            try:
                right_pair.PAIR_DRY_RUN_REQUIRED=True
                self.assertIsNone(right_pair.reviewed_products(path,"configured","new","w"))
                right_pair.PAIR_DRY_RUN_REQUIRED=False
                self.assertIsNone(right_pair.reviewed_products(path,"configured","new","other-model"))
                self.assertEqual(right_pair.reviewed_products(path,"configured","new","w",self.pair),("correction-tape",)*2)
                self.assertAlmostEqual(self.pair.minimum_gap,11.989+1.15)
            finally:
                right_pair.PAIR_DRY_RUN_REQUIRED=original
    def test_window_validation(self):
        from .right_pair import pair_window
        for val in (0,True,-1,3.01,"2",float("nan")):
            with self.assertRaises(ValueError): pair_window(val)
        self.assertEqual(pair_window(.5),.5)

    def test_wrong_batch(self):
        self.b.t_arrive+=self.pair.window+.01
        job=self.next(self.a.t_arrive-self.worker.lead_s)
        self.assertIs(job.item,self.a)
        self.assertIs(self.worker.single,self.a)
        self.assertIsNone(self.worker.first)
    def test_prepare_early_without_changing_fire(self):
        fire=self.a.t_arrive-self.worker.lead_s
        self.a.y_mm+=10
        job=self.next(fire-1.5)
        self.assertIsNotNone(job)
        self.assertEqual(job.fire_at,fire)
        self.worker.pick_cycle("L3",self.a.product)
        self.a.state="picked"
        fire=self.b.t_arrive-self.worker.lead_s
        self.b.y_mm+=10
        self.assertEqual(self.next(fire-1.5).fire_at,fire)

    def test_terminal_miss_no_unexpected_restart(self):
        self.next(self.a.t_arrive-self.worker.lead_s-.2)
        self.a.state="missed"
        self.a.reason="too_late"
        self.assertIsNone(self.next(self.b.t_arrive))
        self.assertTrue(self.pair.finished)
        self.assertIn("太晚",self.pair.message)

