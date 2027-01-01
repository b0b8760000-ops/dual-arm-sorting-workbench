"""手臂：模擬的序列埠 + 真的驅動程式。壞掉的情況都要回得來，不能讓後端結束。"""
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import geo  # noqa: E402
from arms import ArmError, ArmLink, PickDriver, parse  # noqa: E402
from simworld import PORT_OF, SimSerial, World  # noqa: E402


def make(arm="right"):
    world = World()
    return world, ArmLink(arm, PORT_OF[arm], lambda name: SimSerial(world, name))


class Arms(unittest.TestCase):
    def test_already_there(self):
        """真的手臂停下來會差一點點。運轉再開始時已經在等待點，不用動，不能當成停住；手動小步沒動還是要說。"""
        world, link = make()
        world.arms["right"].bias = 0.3
        link.connect()
        link.go_home()
        driver = PickDriver(link)
        for _ in range(3):
            driver.move(200, 50, 120, 3000, "travel-start")
            driver.move_path([(200, 50, 120)], 3000, "travel-home")
        self.assertEqual((link.home, link.stuck), ("yes", False))
        with self.assertRaises(ArmError) as stop:
            link.line_to(200, 50, 120, 3000)
        self.assertEqual(stop.exception.code, "not-moved")

    def test_home_and_move(self):
        world, link = make()
        link.connect()
        self.assertEqual((link.link, link.home), ("on", "no"))
        link.go_home()
        self.assertEqual(link.home, "yes")
        link.line_to(200, 50, 120, 6000)
        self.assertLess(abs(link.xyz["y"] - 50), 1)
        link.lines_to([(180, 100, 120), (100, 180, 120), (-20, 180, 120)], 4800)
        self.assertLess(abs(link.xyz["x"] + 20), 1)
        link.joints_to([0] * 6, 6000)
        self.assertLess(max(map(abs, link.pose)), 0.6)
        link.blow("on"); self.assertEqual(world.arms["right"].pump, 1000)
        link.blow("off"); self.assertEqual(world.arms["right"].pump, 0)

    def test_small_steps_wait_for_the_move(self):
        """控制器先回舊位置的 Idle、過一下才開始動：小步也要等走完，連走 6 次不能少走。"""
        world = World()

        class Slow(SimSerial):
            late = None

            def write(self, data):
                if b"G1" in data:
                    self.late = (time.monotonic() + 0.12, data)
                    return len(data)
                if self.late and time.monotonic() >= self.late[0]:
                    held, self.late = self.late[1], None
                    super().write(held)
                return super().write(data)

        link = ArmLink("right", PORT_OF["right"], lambda name: Slow(world, name))
        link.connect(); link.go_home()
        link.line_to(200, 0, 150, 6000)
        for step in (0.5, 1.0, 0.1):
            for _ in range(6):
                before = dict(link.xyz)
                link.line_to(before["x"], before["y"], before["z"] - step, 1200)
                self.assertAlmostEqual(before["z"] - link.xyz["z"], step, delta=0.06)
        pose = list(link.pose)
        pose[0] += 0.4
        link.joints_to(pose, 1200)
        self.assertAlmostEqual(link.pose[0], pose[0], delta=0.05)

    def test_leftover_answers_are_dropped(self):
        world, link = make()
        link.connect(); link.go_home()
        link.port._out += b"error:9\r\nok\r\nok\r\n"
        link.lines_to([(200, 0, 150), (200, 40, 150)], 6000)
        self.assertLess(abs(link.xyz["y"] - 40), 1)

    def test_pump_stops_before_unplugging(self):
        world, link = make()
        link.connect(); link.go_home(); link.blow("on")
        link.disconnect()
        self.assertEqual(world.arms["right"].pump, 0)

    def test_only_level_transfer_is_fast(self):
        world, link = make()
        link.connect(); link.go_home()
        link.line_to(200, 0, 150, 6000)
        driver = PickDriver(link)
        driver.transfer = 4800
        self.assertEqual(driver._feed(3000, "travel-box", [(100, 150, 150), (0, 200, 150)]), 4800)
        self.assertEqual(driver._feed(3000, "travel-home", [(200, 0, 100)]), 3000)
        self.assertEqual(driver._feed(4800, "align", [(200, 20, 150)]), 3000)

    def test_missing(self):
        world, link = make("left")
        world.arms["left"].plugged = False
        with self.assertRaises(ArmError) as got:
            link.connect()
        self.assertEqual((got.exception.code, link.link), ("arm-unreachable", "fail"))
        world.arms["left"].plugged = True
        link.connect()
        self.assertEqual(link.link, "on")

    def test_unplugged_while_idle_and_moving(self):
        import threading
        for moving in (False, True):
            world, link = make()
            link.connect(); link.go_home()
            if moving:
                threading.Timer(0.4, lambda: setattr(world.arms["right"], "plugged", False)).start()
                with self.assertRaises(ArmError) as got:
                    link.line_to(200, -150, 120, 1200)
                self.assertEqual(got.exception.code, "arm-lost")
            else:
                world.arms["right"].plugged = False
                link.beat()
            self.assertEqual((link.link, link.home, link.moving), ("lost", "no", None))
            world.arms["right"].plugged = True
            link.connect(); link.go_home()
            self.assertEqual((link.link, link.home), ("on", "yes"))

    def test_faults(self):
        for fault, code in (("home", "home-failed"), ("alarm", "move-failed"), ("move", "move-failed")):
            world, link = make()
            link.connect()
            if fault != "home":
                link.go_home()
            world.arms["right"].fault = fault
            started = time.monotonic()
            with self.assertRaises(ArmError) as got:
                link.go_home() if fault == "home" else link.line_to(200, 60, 150, 3000)
            self.assertEqual((got.exception.code, link.home, link.link), (code, "fail", "on"), fault)
            self.assertLess(time.monotonic() - started, 15)
            link.connect() if fault == "move" else None  # 卡死的控制器要重接才會重新啟動
            link.go_home()
            self.assertEqual(link.home, "yes", fault)

    def test_same_words_as_sdk(self):
        """和廠商 SDK 送出的字比對：接上、回原點、直線、關節、吸盤。"""
        import wlkata_mirobot.wlkata_mirobot_serial as module
        from wlkata_mirobot import WlkataMirobot
        world, link = make()
        real, module.serial = module.serial, type("fake", (), {"Serial": lambda *a, **k: SimSerial(world, "COM3")})
        try:
            sdk = WlkataMirobot(portname="COM3", debug=False)
            sdk.send_msg("$X", wait_ok=False, wait_idle=False); sdk.send_msg("$H", wait_ok=False, wait_idle=False)
            time.sleep(3)
            theirs = sdk.get_status(disable_debug=True)
            world.arms["right"].log.clear()
            sdk.pump_suction(); sdk.pump_off()
            sent = [one for one in world.arms["right"].log if one != "?"]
            sdk.disconnect()
        finally:
            module.serial = real
        self.assertEqual(sent, ["M3S1000", "M3S0", "M4E40", "M4E65"])
        link.connect(); link.go_home()
        self.assertAlmostEqual(float(theirs.cartesian.x), link.xyz["x"], 1)
        self.assertAlmostEqual(float(theirs.angle.x), link.pose[3], 1)
        world.arms["right"].log.clear()
        link.blow("on"); link.blow("off")
        self.assertEqual([one for one in world.arms["right"].log if one != "?"], sent)

    def test_parse_rejects_mixed_lines(self):
        self.assertIsNone(parse("<Idle,Angle(ABCDXYZ):0,0,0,0,0<Idle"))
        self.assertIsNone(parse("ok"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
