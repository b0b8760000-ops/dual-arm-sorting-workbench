"""dynamic_core 的單元測試：python -m unittest test_dynamic_core.py"""

import math
import threading
import unittest
from unittest import mock

from dynamic_core import (resolve_arm_points, ArmScheduler, Item, Lane, SpeedEstimator, invert3, lane_for_y,
                          pixel_to_world, predict_arrival, speed_ok, box_world_size, touches_edge,
                          shape_matches, judge, find_relink, travel_waypoints, segment_min_radius, aligned_pick_xy, arrival_speed, belt_follow_points)

# 1 像素 = 0.5 mm 的簡單換算，方便算尺寸
HALF_MM = [[0.5, 0, 0], [0, 0.5, 0], [0, 0, 1]]

LANES = [
    Lane("L4", "right", 0, 60, 1),
    Lane("L3", "right", 60, 120, 0),
    Lane("L2", "left", 180, 240, 0),
    Lane("L1", "left", 240, 300, 1),
]


def ng(event_id, lane, t_arrive):
    return Item(event_id, lane, "eraser", "NG", 0, 0, 0, t_arrive=t_arrive)


def scheduler(**kw):
    args = dict(lead_s=1.0, lateral_s=1.0, tie_window_s=0.5, late_tolerance_s=0.1)
    args.update(kw)
    return ArmScheduler("right", LANES, **args)


class LaneTest(unittest.TestCase):
    def test_lane_lookup_and_disabled_middle(self):
        self.assertEqual(lane_for_y(LANES, 30).id, "L4")
        self.assertEqual(lane_for_y(LANES, 60).id, "L3")
        self.assertIsNone(lane_for_y(LANES, 150))   # 中間停用道
        self.assertIsNone(lane_for_y(LANES, 320))   # 帶子外


class GeometryTest(unittest.TestCase):
    def test_homography_round_trip(self):
        h = [[0.03, 0.25, 281.3], [0.276, -0.037, -19.0], [6.4e-6, -5.7e-5, 1.0]]
        x, y = pixel_to_world(h, 792, 705)
        u, v = pixel_to_world(invert3(h), x, y)
        self.assertAlmostEqual(u, 792, places=6)
        self.assertAlmostEqual(v, 705, places=6)


class TimingTest(unittest.TestCase):
    def test_speed_estimate(self):
        est = SpeedEstimator(window=10)
        self.assertIsNone(est.speed())
        for k in range(8):
            est.add(100 + k * 0.1, 500 + k * 2.4)
        self.assertAlmostEqual(est.speed(), 24.0, places=6)

    def test_predict_arrival(self):
        self.assertAlmostEqual(predict_arrival(800, 10.0, 920, 24.0), 15.0)
        self.assertIsNone(predict_arrival(800, 10.0, 920, 0))

    def test_speed_check(self):
        self.assertTrue(speed_ok(None, 24, 0.15))
        self.assertTrue(speed_ok(26, 24, 0.15))
        self.assertFalse(speed_ok(30, 24, 0.15))


class SchedulerTest(unittest.TestCase):
    def test_tie_uses_the_order_that_leaves_time_for_a_second_pick(self):
        outer, inner, later = ng("outer", "L4", 15), ng("inner", "L3", 15.4), ng("later", "L3", 21.2)
        job, missed = scheduler().next_job([inner, outer, later], 10, cycle_s=lambda item: 6.0)
        self.assertIs(job.item, outer)
        self.assertEqual(missed, [])
        self.assertEqual(inner.status, "NG")

    def test_future_job_stays_available_for_rescheduling(self):
        s = scheduler()
        item = ng("first", "L4", 15)
        self.assertEqual(s.next_job([item], 10, prepare_s=0.35), (None, []))
        self.assertEqual(item.state, "pending")
        self.assertIs(s.next_job([item], 12.7, prepare_s=0.35)[0].item, item)

    def test_earliest_first(self):
        s = scheduler()
        a, b = ng("a", "L3", 20), ng("b", "L3", 15)
        job, missed = s.next_job([a, b], now=10)
        self.assertEqual(job.item.event_id, "b")
        self.assertAlmostEqual(job.fire_at, 14)
        self.assertEqual(missed, [])

    def test_tie_prefers_inner_lane(self):
        s = scheduler()
        outer, inner = ng("outer", "L4", 15.0), ng("inner", "L3", 15.3)
        job, _ = s.next_job([outer, inner], now=10)
        self.assertEqual(job.item.event_id, "inner")

    def test_too_late_is_missed(self):
        s = scheduler()
        late = ng("late", "L3", 10.5)          # 需在 9.5 下降，現在已是 10
        ok = ng("ok", "L3", 13)
        job, missed = s.next_job([late, ok], now=10)
        self.assertEqual([m.event_id for m in missed], ["late"])
        self.assertEqual(late.reason, "too_late")
        self.assertEqual(job.item.event_id, "ok")

    def test_lane_change_costs_lateral_time(self):
        s = scheduler()                       # 停在內側 L3
        outer = ng("outer", "L4", 11.8)       # 下降時間 10.8，但換道要到 11.0 才就位
        job, missed = s.next_job([outer], now=10)
        self.assertIsNone(job)
        self.assertEqual(missed[0].event_id, "outer")

    def test_ignores_ok_other_arm_and_disabled(self):
        s = scheduler()
        good = Item("good", "L3", "eraser", "OK", 0, 0, 0, t_arrive=15)
        left = ng("left", "L2", 15)
        nolane = ng("nolane", None, 15)
        job, missed = s.next_job([good, left, nolane], now=10)
        self.assertIsNone(job)
        self.assertEqual(missed, [])


class ArmPointsTest(unittest.TestCase):
    ACFG = {"belt_z": 50.0, "heights_above_belt_mm": {"hover": 40, "safe": 100, "release": 90,
                                                      "pick": {"eraser": 14, "correction-tape": 15}},
            "lanes": {"L3": {"x": 195.5, "y": 72.0}, "L4": {"x": 133.3, "y": 71.1}},
            "ng_boxes": {"eraser": {"x": 51.4, "y": -191.9}, "correction-tape": {"x": None, "y": None}}}

    def test_heights_are_belt_plus_offset(self):
        pts, missing = resolve_arm_points(self.ACFG, ["L3", "L4"], ["eraser", "correction-tape"])
        self.assertEqual([], missing)
        self.assertEqual((150.0, 140.0), (pts["safe_z"], pts["release_z"]))
        self.assertEqual(90.0, pts["lanes"]["L3"]["hover_z"])
        self.assertEqual({"eraser": 64.0, "correction-tape": 65.0}, pts["lanes"]["L3"]["pick_z"])
        self.assertEqual(["eraser"], list(pts["boxes"]))

    def test_each_lane_can_have_its_own_belt_z(self):
        acfg = {**self.ACFG, "belt_z": None,
                "lanes": {"L3": {"x": 1, "y": 2, "belt_z": 37.72}, "L4": {"x": 3, "y": 4, "belt_z": 35.71}}}
        pts, _ = resolve_arm_points(acfg, ["L3", "L4"], ["eraser"])
        self.assertAlmostEqual(51.72, pts["lanes"]["L3"]["pick_z"]["eraser"])
        self.assertAlmostEqual(49.71, pts["lanes"]["L4"]["pick_z"]["eraser"])
        self.assertAlmostEqual(137.72, pts["safe_z"])   # 安全高度用較高的那道

    def test_missing_belt_z_blocks(self):
        pts, missing = resolve_arm_points({**self.ACFG, "belt_z": None}, ["L3"], ["eraser"])
        self.assertIsNone(pts)
        self.assertEqual(["lanes.L3.belt_z"], missing)

    def test_missing_lane_blocks(self):
        _, missing = resolve_arm_points(self.ACFG, ["L3", "L2"], ["eraser"])
        self.assertEqual(["lanes.L2"], missing)

    def test_pick_above_hover_rejected(self):
        bad = {**self.ACFG, "heights_above_belt_mm": {**self.ACFG["heights_above_belt_mm"], "pick": {"eraser": 45}}}
        with self.assertRaises(ValueError):
            resolve_arm_points(bad, ["L3"], ["eraser"])

class ShapeJudgeTest(unittest.TestCase):
    def test_box_size_in_mm(self):
        self.assertEqual(box_world_size(HALF_MM, (100, 100, 190, 140)), (45.0, 20.0))

    def test_edge_touch(self):
        roi = (0, 225, 1280, 720)
        self.assertTrue(touches_edge((0, 300, 80, 340), roi, 5))       # 剛進畫面，只露出一部分
        self.assertTrue(touches_edge((600, 230, 680, 270), roi, 5))
        self.assertFalse(touches_edge((600, 400, 680, 440), roi, 5))

    def test_shape_matches_either_orientation_and_rejects_half_item(self):
        eraser = [45, 20]
        self.assertTrue(shape_matches((47, 19), eraser, 0.2))
        self.assertFalse(shape_matches((25, 20), eraser, 0.2))          # 只看到一半
        self.assertFalse(shape_matches((62, 60), eraser, 0.2))          # 框太胖（被手擋住、兩件黏在一起）
        self.assertTrue(shape_matches((10, 10), None, 0.2))             # 沒尺寸資料不擋

    def test_tilted_item_is_still_complete(self):
        # 2026-12-01 實測：歪放的 NG 橡皮擦 159 張畫面 0 張完整（歪 10° 框就變 47.8 x 27.5）
        self.assertTrue(shape_matches((47.8, 27.5), [45, 20], 0.2))     # 歪 10°
        self.assertTrue(shape_matches((49.1, 34.2), [45, 20], 0.2))     # 歪 20°
        self.assertTrue(shape_matches((122, 64), [112, 30], 0.2))       # 立可帶歪 18° 左右
        self.assertFalse(shape_matches((26, 22), [45, 20], 0.2))        # 只露出一半，怎麼歪都不像
        self.assertTrue(shape_matches((46, 46), [45, 20], 0.2))         # 歪 45°（2026-12-02：歪的也要吸）
        self.assertTrue(shape_matches((47.8, 27.5), [45, 20], 0.2))     # 歪 80°
        self.assertFalse(shape_matches((62, 60), [45, 20], 0.2))        # 比任何角度的橡皮擦都大
        self.assertFalse(shape_matches((26, 22), [45, 20], 0.2, 90))    # 只露一半，任何角度都不像

    def test_judge(self):
        self.assertEqual(judge(10, 4, 5, 3, 0.25), "NG")
        self.assertEqual(judge(4, 3, 5, 3, 0.25), "NG")                  # 立可帶完整畫面少，但瑕疵清楚
        self.assertEqual(judge(70, 3, 5, 3, 0.25), "OK")                 # 70 張只有 3 張：當偶爾誤認
        self.assertEqual(judge(70, 18, 5, 3, 0.25), "NG")                # 超過 25%
        self.assertEqual(judge(10, 2, 5, 3, 0.25), "OK")                 # 不到 3 張
        self.assertEqual(judge(4, 0, 5, 3, 0.25), "UNDECIDED")           # 完整畫面不夠：不算良品


class RelinkTest(unittest.TestCase):
    def records(self):
        return {"a": {"product": "eraser", "lane": "L3", "x_mm": 500.0, "y_mm": 95.0, "t_last": 10.0, "speed": 25.0}}

    def test_same_item_continues_where_it_should_be(self):
        # 0.6 秒後應該走到 515
        self.assertEqual(find_relink(self.records(), "eraser", "L3", 517, 96, 10.6, 24.7, 25, 1.5), "a")

    def test_unknown_lane_never_relinks(self):
        records = self.records()
        self.assertIsNone(find_relink(records, "eraser", None, 515, 95, 10.6, 24.7, 25, 1.5))
        records["a"]["lane"] = None
        self.assertIsNone(find_relink(records, "eraser", "L3", 515, 95, 10.6, 24.7, 25, 1.5))

    def test_active_track_keeps_its_record_before_new_ids_can_relink(self):
        from vision_trigger import relink_candidates
        records = {**self.records(), "b": {"lane": "L3"}}
        self.assertEqual(relink_candidates(records, {10: "a", 11: "b"}, {10}, set()), {"b": records["b"]})

    def test_different_item_or_too_far_or_too_late_is_new(self):
        r = self.records()
        self.assertIsNone(find_relink(r, "correction-tape", "L3", 515, 95, 10.6, 24.7, 25, 1.5))
        self.assertIsNone(find_relink(r, "eraser", "L3", 580, 95, 10.6, 24.7, 25, 1.5))   # 太遠：另一件
        self.assertIsNone(find_relink(r, "eraser", "L3", 550, 95, 12.0, 24.7, 25, 1.5))   # 斷太久
        self.assertIsNone(find_relink(r, "eraser", "L4", 515, 35, 10.6, 24.7, 25, 1.5))   # 別的道
        self.assertIsNone(find_relink(r, "eraser", "L3", 500, 95, 10.0, 24.7, 25, 1.5))   # 同一刻剛更新過
        # 兩件並排在 L3、L4 交界：Y 只差 4 mm 也不能互相接回（2026-12-02 兩件 NG 一件變良品）
        edge = {"a": {"product": "eraser", "lane": "L3", "x_mm": 500.0, "y_mm": 69.0, "t_last": 10.0, "speed": 25.0}}
        self.assertIsNone(find_relink(edge, "eraser", "L4", 515, 65, 10.6, 24.7, 25, 1.5))


class TravelRouteTest(unittest.TestCase):
    L3, L4 = (202.2, 72.1), (138.4, 71.2)
    ERASER_BOX, TAPE_BOX = (-21.22, -188.61), (-22.76, 177.98)

    def check(self, start, end):
        route = [start] + travel_waypoints(start, end)
        self.assertEqual(route[-1], end)
        for a, b in zip(route, route[1:]):
            # 每段離底座不小於 160 mm（起點、終點本身比較近時，以它們為下限）
            floor = min(160, math.hypot(*a), math.hypot(*b))
            self.assertGreaterEqual(segment_min_radius(a, b), floor - 0.01, route)
        return route

    def test_eraser_box_goes_around_instead_of_cutting_past_the_base(self):
        self.assertLess(segment_min_radius(self.L3, self.ERASER_BOX), 140)   # 直線會切過底座旁
        for start in (self.L3, self.L4):
            self.assertGreater(len(self.check(start, self.ERASER_BOX)), 3)
            self.check(self.ERASER_BOX, start)                              # 回程也一樣

    def test_tape_box_routes_are_safe_and_far_moves_stay_straight(self):
        for start in (self.L3, self.L4):
            self.check(start, self.TAPE_BOX)
            self.check(self.TAPE_BOX, start)
        self.assertEqual(travel_waypoints((250, -100), (250, 100)), [(250, 100)])   # 遠離底座：直接走直線


class ArrivalSpeedTest(unittest.TestCase):
    def test_uses_item_speed_only_when_reliable(self):
        speed, source = arrival_speed(24.46, 25.2, 60, 3.0, 0.15)
        self.assertAlmostEqual(speed, (24.46 + 25.2) / 2)
        self.assertEqual(source, "加權")
        self.assertEqual(arrival_speed(24.46, 25.2, 8, 0.4, 0.15), (24.46, "設定"))     # 立可帶完整畫面太少
        self.assertEqual(arrival_speed(24.46, 12.3, 60, 3.0, 0.15), (24.46, "設定"))    # 量成一半：不採用
        self.assertEqual(arrival_speed(24.46, None, 0, 0.0, 0.15), (24.46, "設定"))

    def test_item_table_predicts_with_item_speed(self):
        from arm_picker import ItemTable
        cfg = {"belt": {"speed_mm_s": 24.46}, "timing": {"use_item_speed": True},
               "arms": {"right": {"pick_x_mm": 840}, "left": {"pick_x_mm": None}}}
        t = ItemTable(cfg, LANES, ["right"])
        t.handle({"type": "track", "event_id": "e", "lane": "L3", "product": "eraser", "status": "PENDING",
                  "x_mm": 330.0, "y_mm": 95, "t": 100.0, "speed_full_mm_s": 25.5, "speed_full_n": 70,
                  "speed_full_span_s": 3.2})
        item = t.items["e"]
        self.assertEqual(item.speed_source, "加權")
        self.assertAlmostEqual(item.t_arrive, 100.0 + (840 - 330) / ((24.46 + 25.5) / 2))


class VisionDetectionTest(unittest.TestCase):
    def test_defect_below_bytetrack_threshold_reaches_eraser_only(self):
        from types import SimpleNamespace
        from vision_trigger import detector_before_tracking, assign_defects
        from ultralytics.engine.results import Results
        import numpy as np
        import torch

        raw = Results(np.zeros((200, 200, 3), dtype=np.uint8), "test.jpg",
                      {0: "eraser", 1: "correction-tape", 2: "defect"}, boxes=torch.tensor([
                          [20, 20, 80, 60, .85, 0], [100, 20, 160, 60, .85, 1],
                          [30, 30, 40, 40, .18, 2], [110, 30, 120, 40, .18, 2],
                      ]))
        predictor = SimpleNamespace(results=[raw])
        detections = []
        detector_before_tracking(predictor, 2, detections)
        self.assertEqual(predictor.results[0].boxes.cls.tolist(), [0, 1])
        products = [{"box": (20, 20, 80, 60), "name": "eraser"},
                    {"box": (100, 20, 160, 60), "name": "correction-tape"}]
        assign_defects(products, detections, {"eraser": .15, "correction-tape": .25})
        self.assertEqual([p["has_defect"] for p in products], [True, False])
        self.assertAlmostEqual(products[1]["defect_conf"], .18)


class BeltFollowTest(unittest.TestCase):
    DIR = (0.004170179203155182, -0.9907808965957202)   # 世界 X +1 mm → 手臂 Y 約 −1 mm

    def test_moves_downstream_with_the_belt(self):
        fx, fy, lx, ly = belt_follow_points(202.2, 72.1, self.DIR, 7.3, 10, 137)
        self.assertAlmostEqual(fy, 72.1 - 7.23, places=1)
        self.assertAlmostEqual(ly, 72.1 - 17.14, places=1)

    def test_shortened_near_the_base(self):
        # L4 貼外側鐵邊、已收到可及極限的點：往前會更靠近底座 → 縮短，仍在 137 mm 外
        fx, fy, lx, ly = belt_follow_points(117.7, 70.9, self.DIR, 7.3, 10, 137)
        self.assertGreaterEqual(math.hypot(lx, ly), 137 - 0.01)
        self.assertGreater(ly, 70.9 - 17.14)

    def test_full_dry_cycle_confirms_safe_height_before_queueing_horizontal_moves(self):
        worker, driver = self.make_worker("dry")
        with mock.patch("arm_picker.time.sleep") as dwell, mock.patch("builtins.print"):
            worker.pick_cycle("L4", "eraser")
        dwell.assert_not_called()
        driver.pump_on.assert_not_called()
        calls = driver.mock_calls
        self.assertEqual(calls[1].args[-1], "follow-belt")
        self.assertEqual(calls[2].args[-1], "lift-forward")
        self.assertGreater(calls[2].args[2], calls[1].args[2])
        self.assertEqual(calls[3].args[-1], "up-safe")
        self.assertEqual(calls[4][0], "move_path")
        self.assertTrue(all(z == calls[3].args[2] for _, _, z in calls[4].args[0]))
        self.assertEqual(calls[5].args[-1], "down-release")

    def test_live_can_keep_the_previous_motion_until_dry_verified(self):
        worker, driver = self.make_worker("live")
        with mock.patch("arm_picker.time.sleep") as dwell, mock.patch("builtins.print"):
            worker.pick_cycle("L4", "eraser")
        dwell.assert_called_once_with(0.3)
        driver.move_path.assert_not_called()
        driver.pump_on.assert_called_once()
        driver.pump_off.assert_called_once()

    def make_worker(self, mode):
        from arm_picker import ArmWorker, arm_points
        from dynamic_core import lanes_from_config, load_config
        cfg = load_config()
        lanes = lanes_from_config(cfg)
        acfg = dict(cfg["arms"]["right"], follow_belt=True, continuous_path=True, stage1_dry_verified=False)
        driver = mock.Mock()
        worker = ArmWorker("right", acfg, arm_points("right", acfg, lanes, cfg), cfg, lanes,
                           None, None, driver, mode, False, threading.Event())
        return worker, driver


class FinalVerdictTest(unittest.TestCase):
    """手臂只依鏡頭「整件看完」後的最後判定排程。"""

    def table(self):
        from arm_picker import ItemTable
        cfg = {"belt": {"speed_mm_s": 25.0}, "arms": {"right": {"pick_x_mm": 840}, "left": {"pick_x_mm": None}}}
        return ItemTable(cfg, LANES, ["right"])

    def pass_item(self, table, eid, final):
        for i, x in enumerate((250.0, 280.0, 310.0)):
            table.handle({"type": "track", "event_id": eid, "lane": "L3", "product": "eraser",
                          "status": "PENDING", "x_mm": x, "y_mm": 95, "t": 100 + i})
        table.handle({"type": "gone", "event_id": eid, "t": 104, "status": final, "lane": "L3"})
        return table.items[eid]

    def test_only_final_ng_is_left_for_the_arm(self):
        t = self.table()
        ng, ok, unsure = (self.pass_item(t, "a", "NG"), self.pass_item(t, "b", "OK"),
                          self.pass_item(t, "c", "UNDECIDED"))
        self.assertEqual((ng.status, ng.state), ("NG", "pending"))
        self.assertAlmostEqual(ng.t_arrive, 102 + (840 - 310) / 25.0)
        self.assertEqual(ok.state, "passed")
        self.assertEqual(unsure.state, "passed")

    def test_left_arm_lane_ng_is_only_shown_not_missed(self):
        t = self.table()
        missed = []
        t.on_missed = lambda item, arm: missed.append(item)
        for i, x in enumerate((250.0, 280.0)):
            t.handle({"type": "track", "event_id": "s-1-5", "lane": "L1", "product": "eraser",
                      "status": "PENDING", "x_mm": x, "y_mm": 270, "t": 100 + i})
        t.handle({"type": "gone", "event_id": "s-1-5", "t": 103, "status": "NG", "lane": "L1"})
        self.assertEqual((t.items["s-1-5"].state, missed), ("passed", []))

    def test_item_still_under_camera_is_not_scheduled(self):
        t = self.table()
        t.handle({"type": "track", "event_id": "x", "lane": "L3", "product": "eraser", "status": "PENDING",
                  "x_mm": 250, "y_mm": 95, "t": 100})
        job, _ = scheduler().next_job(t.items.values(), 100)
        self.assertIsNone(job)


class AlignTest(unittest.TestCase):
    SLOPE = (1.0370554485878327, 0.014165296062168764)

    def test_centre_item_uses_the_checked_lane_point(self):
        self.assertEqual(aligned_pick_xy((202.2, 72.1), 96.5, 96.5, self.SLOPE, (67.5, 125.5), 137)[:2], (202.2, 72.1))

    def test_offset_item(self):
        x, y, wy, limited = aligned_pick_xy((202.2, 72.1), 96.5, 110.0, self.SLOPE, (67.5, 125.5), 137)
        self.assertAlmostEqual(x, 202.2 + 13.5 * self.SLOPE[0], places=1)
        self.assertFalse(limited)

    def test_clamped_to_lane_and_reach(self):
        # 量到在道外：收回道邊
        self.assertEqual(aligned_pick_xy((202.2, 72.1), 96.5, 140, self.SLOPE, (67.5, 125.5), 137)[2:], (125.5, True))
        # L4 貼外側鐵邊（世界 Y 8）：手臂縮不到底座旁，往道中心收到離底座 137 mm 以上
        x, y, wy, limited = aligned_pick_xy((138.4, 71.2), 35.0, 8.0, self.SLOPE, (0, 67.5), 137)
        self.assertTrue(limited)
        self.assertGreaterEqual(math.hypot(x, y), 137)
        self.assertLess(wy, 20)


class RealArmWaitTest(unittest.TestCase):
    """手臂移動自己等到位：不能太早結束，也不能永遠卡住。"""

    class FakeSdk:
        def __init__(self, script):
            self.script, self.sent = list(script), []

        def send_msg(self, cmd, wait_ok=None, wait_idle=None):
            assert wait_ok is False and wait_idle is False     # 不用套件的無限等待
            self.sent.append(cmd)

        def get_status(self, disable_debug=False):
            from types import SimpleNamespace
            state, xyz = self.script.pop(0) if len(self.script) > 1 else self.script[0]
            return SimpleNamespace(state=state, cartesian=SimpleNamespace(x=xyz[0], y=xyz[1], z=xyz[2]))

    def arm(self, script):
        from arm_picker import RealArm
        arm = RealArm.__new__(RealArm)
        arm.name, arm.arm, arm._last_target = "right", self.FakeSdk(script), (200.0, 72.0, 77.7)
        return arm

    def test_waits_until_idle_at_target(self):
        a = self.arm([("Idle", (200, 72, 77.7)), ("Run", (200, 72, 65)), ("Idle", (200, 72, 51.7))])
        a.move(200, 72, 51.7, 3000, "down-pick")
        self.assertEqual(a.arm.script, [("Idle", (200, 72, 51.7))])   # 起點的 Idle 不算到位
        self.assertEqual(a._last_target, (200, 72, 51.7))

    def test_path_is_sent_in_one_go_and_waits_only_at_the_end(self):
        from types import SimpleNamespace
        a = self.arm([("Run", (150, 0, 137.7)), ("Idle", (-21.2, -188.6, 127.7))])
        lines = iter(["ok"] * 10)
        a.arm.device = SimpleNamespace(serial_device=SimpleNamespace(readline=lambda timeout=0.1: next(lines)))
        path = [(202.0, 55.0, 137.7), (180.0, -60.0, 137.7), (-21.2, -188.6, 137.7), (-21.2, -188.6, 127.7)]
        a.move_path(path, 3000, "travel-box")
        self.assertEqual(len(a.arm.sent), 4)                           # 4 段一次送出
        self.assertEqual(a._last_target, (-21.2, -188.6, 127.7))       # 只在最後一點確認到位

    def test_times_out_instead_of_hanging(self):
        a = self.arm([("Run", (200, 72, 70))])
        a._last_target = (200, 72, 71)
        with mock.patch("arm_picker.time.time", side_effect=[0.0] + [100.0] * 10),                 mock.patch("arm_picker.time.sleep"):
            with self.assertRaises(RuntimeError):
                a.move(200, 72, 51.7, 3000, "down-pick")

    def test_missing_queue_ack_stops_sending_remaining_segments(self):
        from types import SimpleNamespace
        a = self.arm([("Idle", (200, 72, 77.7))])
        a.arm.device = SimpleNamespace(serial_device=SimpleNamespace(readline=lambda timeout: ""))
        with mock.patch("arm_picker.time.monotonic", side_effect=[0.0, 0.1, 2.0]):
            with self.assertRaisesRegex(RuntimeError, "ok"):
                a.move_path([(201, 72, 77.7), (202, 72, 77.7)], 3000)
        self.assertEqual(len(a.arm.sent), 1)


if __name__ == "__main__":
    unittest.main()
