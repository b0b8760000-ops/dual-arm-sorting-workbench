"""手臂：一支手臂一條序列埠。模擬與真設備都走這裡，差別只在 open_port 給的是哪一種埠。

指令格式和現有程式（wlkata SDK、08 的 RealArm）相同；不直接用 SDK，因為 SDK：
  - 出錯時會讓整個後端結束（SystemExit）
  - 等狀態、等 ok、關吸盤都沒有時間上限，回覆掉一次就永遠卡住
這裡每一個等待都有期限；報警、逾時、斷線都變成 ArmError，後端照常活著，重新連線或回原點就能恢復。
"""

import math
import re
import threading
import time

import geo

FRAME = re.compile(r"<\s*([A-Za-z]+)[^,]*,\s*Angle\(ABCDXYZ\):([^C]+?),\s*Cartesian[^:]*:([^P]+?),\s*Pump PWM:(\d+),\s*Valve PWM:(\d+)[^>]*>")
HOME_LIMIT, LINK_LIMIT, QUIET_LIMIT = 60.0, 6.0, 3.0
NEAR = 1.0  # 離目標幾 mm 內算到了
HOME_START = 8.0  # 送出回原點後，幾秒內一定要看得出來有開始
HOME_POSE = 3.0  # 回到原點時每一軸離 0 幾度以內
SETTLE = 0.4  # 小步：還沒貼近目標時，要停著不動這麼久才算走完。控制器可能先回上一個位置的 Idle


class ArmError(Exception):
    """code：arm-unreachable、arm-lost、home-failed、move-failed、not-moved、cancelled。detail 給紀錄看。"""

    def __init__(self, code, detail=""):
        super().__init__(detail or code)
        self.code, self.detail = code, detail


def parse(line):
    """狀態那一行 → {mode, pose, xyz, spin, pump}；看不懂回傳 None。"""
    found = FRAME.search(line)
    if not found:
        return None
    try:
        angle = [float(v) for v in found[2].split(",")]
        place = [float(v) for v in found[3].split(",")]
    except ValueError:
        return None
    if len(angle) != 7 or len(place) != 6 or not all(map(math.isfinite, angle + place)):
        return None
    return {"mode": found[1].lower(), "pose": [*angle[4:7], *angle[0:3]], "xyz": dict(zip("xyz", place)), "spin": place[3:6], "pump": int(found[4])}


class ArmLink:
    def __init__(self, arm, port_name, open_port, on_change=lambda: None):
        self.arm, self.port_name, self.open_port, self.changed = arm, port_name, open_port, on_change
        self.io = threading.RLock()
        self.port = None
        self.link, self.home, self.suction, self.moving = "off", "no", "off", None
        self.pose, self.xyz = geo.solve_down(150.0, 0.0, 170.0), None
        self.last_error = None
        self.running = False  # 動態運轉中：停在半路先不說要回原點，讓另一支做完、人能按結束，由運轉收尾時再說
        self.stuck = False  # 送了指令卻一直沒走到：回原點也不會理，要重新接上控制器
        self.halted = False  # 解除連線了：還沒送出去的下一段不准再送
        self.commands = 0  # 送過幾個會讓手臂動的指令；測試用來證明「被拒絕時手臂沒動」

    # ---- 埠 ----
    def _guard(self, work):
        """讀寫埠時的任何意外都當成斷線。"""
        try:
            return work()
        except ArmError:
            raise
        except BaseException as error:  # noqa: BLE001 - SDK 或驅動程式丟什麼都不能讓後端結束
            if isinstance(error, KeyboardInterrupt):
                raise
            self.lose(repr(error))
            raise ArmError("arm-lost", repr(error)) from None

    def lose(self, why):
        self.last_error = why
        port, self.port = self.port, None
        # 線斷了就關不到吸盤：原本開著的，現在開著還是關著不知道，不能說「關」
        self.link, self.home, self.moving, self.suction = "lost", "no", None, "off" if self.suction == "off" else "unknown"
        if port is not None:
            try:
                port.close()
            except BaseException:  # noqa: BLE001
                pass
        self.changed()

    def _send(self, line):
        if self.port is None:
            raise ArmError("arm-lost", "沒有連線")
        self._guard(lambda: self.port.write((line + "\r\n").encode()))

    def _line(self):
        if self.port is None:
            raise ArmError("arm-lost", "沒有連線")
        return self._guard(lambda: self.port.readline()).decode("utf-8", "ignore").strip()

    def ask(self, limit=1.0):
        """問一次狀態。期限內沒有完整回覆就回傳 None。順便看有沒有報警。"""
        with self.io:
            self._send("?")
            until, alarm = time.monotonic() + limit, False
            while time.monotonic() < until:
                line = self._line()
                if not line:
                    continue
                alarm = alarm or "alarm:" in line.lower() or line.lower().startswith("error")
                seen = parse(line)
                if seen:
                    seen["alarm"] = alarm or seen["mode"] == "alarm"
                    self.pose, self.xyz = seen["pose"], seen["xyz"]
                    return seen
            return None

    def must_ask(self):
        until = time.monotonic() + QUIET_LIMIT
        while time.monotonic() < until:
            seen = self.ask()
            if seen:
                return seen
        self.lose("沒有回應")
        raise ArmError("arm-lost", "沒有回應")

    # ---- 連線 ----
    def connect(self):
        """只接上，不走位。真的控制器接上會重新啟動，所以之後一定要回原點。"""
        unsure = self.suction != "off"  # 上次斷線時吸盤沒確認關掉
        self.disconnect()
        self.halted = False
        self.link, self.home, self.suction = "busy", "no", "unknown" if unsure else "off"
        self.changed()
        try:
            port = self.open_port(self.port_name)
            port.open()
            self.port = port
            time.sleep(1.0)
            self._send("%")
            until = time.monotonic() + LINK_LIMIT
            while time.monotonic() < until:
                seen = self.ask()
                if seen:
                    self.link, self.stuck = "on", False
                    if unsure or seen["pump"] > 0:
                        try:
                            self._close_valve()
                        except ArmError as error:
                            if error.code != "suction-on":  # 接上了只是吸盤還開著：照實顯示，讓人再按一次關
                                raise
                    self.changed()
                    return
            raise ArmError("arm-unreachable", "接上了但沒有回應")
        except BaseException as error:  # noqa: BLE001
            if isinstance(error, KeyboardInterrupt):
                raise
            left = self.suction
            self.disconnect()
            self.link, self.last_error, self.suction = "fail", str(error), left
            self.changed()
            raise ArmError("arm-unreachable", str(error)) from None

    def halt(self):
        """不等手上這一段走完，先擋住後面的。這一段已經在控制器裡，收不回來。"""
        self.halted = True

    def _go(self):
        if self.halted:
            self.moving = None
            raise ArmError("cancelled", "已經解除連線，後面的不送")

    def disconnect(self):
        with self.io:
            port, self.port = self.port, None
            left = self.suction
            if port is not None:
                try:
                    if self.suction != "off":  # 斷線前先關幫浦，不然會一直吸
                        for line in (b"M3S0\r\n", b"M4E40\r\n"):
                            port.write(line)
                            time.sleep(0.1)
                        time.sleep(0.8)
                        port.write(b"M4E65\r\n")
                        time.sleep(0.1)
                        left = "off"
                except BaseException:  # noqa: BLE001
                    pass
                try:
                    port.close()
                except BaseException:  # noqa: BLE001
                    pass
            self.link, self.home, self.moving, self.suction = "off", "no", None, left
        self.changed()

    def beat(self):
        """閒著時看線還在不在。正在做事就跳過。運轉中也會叫：報警時回傳 "alarm"。"""
        if self.link != "on" or not self.io.acquire(blocking=False):
            return None
        try:
            before = (self.pose, self.xyz)
            seen = self.must_ask()
            if seen["alarm"] and self.home == "yes" and not self.running:  # 運轉中的由運轉自己收尾
                self.home, self.last_error = "fail", "手臂報警"
                self.changed()
            elif seen["alarm"]:
                return "alarm"
            elif max(abs(a - b) for a, b in zip(before[0], self.pose)) > 0.05:
                self.changed()
        except ArmError:
            pass
        finally:
            self.io.release()
        return None

    # ---- 動作 ----
    def fail(self, code, why):
        """停在半路：不知道在哪，要重新回原點。"""
        self.home, self.moving, self.last_error = self.home if self.running else "fail", None, why
        self.changed()
        raise ArmError(code, why)

    def go_home(self):
        with self.io:
            self._go()
            self.home, self.moving, self.last_error = "busy", {"to": [0.0] * 6, "ms": 12000}, None
            self.changed()
            self.commands += 1
            self._send("$X")
            time.sleep(0.3)
            self._guard(self.port.reset_input_buffer)  # 報警時送的指令會留下錯誤回覆，不清掉會以為又報警
            first = self.must_ask()["pose"]
            self._send("$H")
            begun, started, calm = time.monotonic(), False, None
            while time.monotonic() - begun < HOME_LIMIT:
                time.sleep(0.15)
                seen = self.ask()  # 回原點途中控制器可能不回話，等到期限為止
                if seen is None:
                    started, calm = True, None
                    continue
                if seen["alarm"]:
                    self.fail("home-failed", "回原點時報警")
                # 送出前就是 Idle，所以光看到 Idle 不算：要先看到它離開 Idle、不回話，或關節真的動了
                moved = max(abs(a - b) for a, b in zip(first, seen["pose"])) > 1.0
                started = started or seen["mode"] != "idle" or moved
                if not started:
                    if time.monotonic() - begun > HOME_START:
                        self.stuck = True
                        self.fail("home-failed", "控制器沒有開始回原點")
                    continue
                if seen["mode"] != "idle" or (calm and max(abs(a - b) for a, b in zip(calm[0], seen["pose"])) > 0.05):
                    calm = None
                elif calm is None:
                    calm = (seen["pose"], time.monotonic())
                elif time.monotonic() - calm[1] >= SETTLE:  # 停穩了才算到
                    break
            else:
                self.stuck = True
                self.fail("home-failed", "回原點超過時間")
            self._send("M20")
            self._send("G90")
            time.sleep(0.1)
            last = self.must_ask()
            if last["alarm"] or last["mode"] != "idle":
                self.fail("home-failed", "回原點後還沒停好")
            if not all(abs(v) <= 0.5 for v in last["spin"]):
                self.fail("home-failed", "回原點後吸盤沒有朝下")
            if any(abs(v) > HOME_POSE for v in last["pose"]):
                self.fail("home-failed", "停下的地方不是原點：" + " ".join(f"{v:.1f}" for v in last["pose"]))
            self.home, self.moving = "yes", None
            self.changed()

    def _fresh(self):
        """上一個動作留下的 ok、error 先丟掉，不會算到這一次頭上。真的報警時，狀態本身就會說。"""
        if self.port is None:
            raise ArmError("arm-lost", "沒有連線")
        self._guard(self.port.reset_input_buffer)

    def _wait(self, gap, near, travel, seconds, label, there=False):
        """there：去一個固定位置，本來就差不到 near、手臂不用動，也算到了（小步的手動不行，沒動要說）。
        gap(狀態)：離目標多遠；near：多近算到。小步還沒貼近時，停穩了才算，不把出發前的位置當成走完。"""
        until, tight, still = time.monotonic() + seconds * 2 + 4.0, min(near, max(0.05, travel * 0.3)), None
        near = near if there else min(near, max(tight, travel * 0.7))  # 步距比「算到了」還小時，沒動也會被當成到了：至少要走掉三成
        while True:
            seen = self.must_ask()
            if seen["alarm"]:
                self.fail("move-failed", f"{label}：手臂報警")
            off = gap(seen) if seen["mode"] == "idle" else math.inf
            if off <= tight:
                break
            if off > near:
                still = None
            elif still is None or max(abs(a - b) for a, b in zip(still[0], seen["pose"])) > 0.02:
                still = (seen["pose"], time.monotonic())
            elif time.monotonic() - still[1] >= SETTLE:
                break
            if time.monotonic() > until:
                if seen["mode"] == "idle" and abs(off - travel) <= max(0.05, travel * 0.1):  # 一直停在出發的地方：知道在哪，不必重新回原點
                    self.moving, self.last_error = None, f"{label}：手臂沒有動"
                    self.changed()
                    raise ArmError("not-moved", self.last_error)
                self.stuck = True
                self.fail("move-failed", f"{label}：時間到了還沒走到")
            time.sleep(0.02)
        self.moving = None
        self.changed()

    def line_to(self, x, y, z, feed, label="移動", there=False):
        """直線走到手臂座標。feed：mm/min。"""
        self.lines_to([(x, y, z)], feed, label, there)

    def lines_to(self, points, feed, label="移動", there=False):
        """連續走幾段，最後一點才確認到位。中間每一段都要收到 ok 才送下一段。"""
        with self.io:
            self._fresh()
            if self.xyz is None:
                self.must_ask()
            at, total = tuple(self.xyz.values()), 0.0
            seconds = lambda length: length * 60 / max(60.0, float(feed))
            goal = geo.move_tip(self.pose, *points[-1])
            full = sum(math.dist(a, b) for a, b in zip([at, *points], points))
            self.moving = {"to": goal or self.pose, "ms": round(seconds(full) * 1000 + 150)}
            self.changed()
            for index, point in enumerate(points):
                self._go()
                self.commands += 1
                self._send("M20 G90 G1 X{:.3f} Y{:.3f} Z{:.3f} F{}".format(*point, int(feed)))
                length = math.dist(at, point)
                total, at = total + length, point
                if index < len(points) - 1:
                    self._ok(max(1.5, seconds(length) * 2 + 0.5), label)
            self._wait(lambda seen: math.dist(tuple(seen["xyz"].values()), points[-1]), NEAR, full, seconds(total), label, there)

    def _ok(self, limit, label):
        until = time.monotonic() + limit
        while time.monotonic() < until:
            line = self._line().lower()
            if "alarm" in line or "error" in line:
                self.fail("move-failed", f"{label}：{line}")
            if line == "ok":
                return
        self.fail("move-failed", f"{label}：沒有收到 ok，後面的路線不送")

    def joints_to(self, pose, feed, label="關節"):
        with self.io:
            self._fresh()
            self._go()
            travel = max(abs(a - b) for a, b in zip(self.pose, pose))
            self.moving = {"to": list(pose), "ms": round(travel * 60 / feed * 1000 + 150)}
            self.changed()
            self.commands += 1
            self._send("M21 G90 G1 " + " ".join(f"{axis}{value:.3f}" for axis, value in zip("XYZABC", pose)) + f" F{int(feed)}")
            self._wait(lambda seen: max(abs(a - b) for a, b in zip(seen["pose"], pose)), 0.5, travel, travel * 60 / feed, label)
            self._send("M20")
            self._send("G90")

    def blow(self, action):
        """on 吸、off 關、blow 吹。只知道送出了。"""
        with self.io:
            if action in ("on", "blow"):
                self._go()
                self._send("M3S1000" if action == "on" else "M3S500")
                self.suction = action
            else:
                self._close_valve()
            self.changed()

    def _close_valve(self):
        """關幫浦、放氣。報警時控制器什麼都不收，先解鎖（不會動；要動仍然得回原點）。關完看一次是不是真的關了。"""
        self._fresh()
        if self.must_ask()["alarm"]:
            self._send("$X")
            time.sleep(0.3)
        self._send("M3S0")
        self._send("M4E40")
        time.sleep(1.0)
        self._send("M4E65")
        time.sleep(0.05)
        self.suction = "off" if self.must_ask()["pump"] == 0 else "on"
        if self.suction != "off":
            self.changed()
            raise ArmError("suction-on", "送了關吸盤，幫浦還開著")

    def view(self):
        return {"port": self.port_name, "link": self.link, "home": self.home, "pose": [round(v, 3) for v in self.pose],
                "xyz": self.xyz and {axis: round(v, 3) for axis, v in self.xyz.items()}, "moving": self.moving, "suction": self.suction, "error": self.last_error}


class PickDriver:
    """給 08 arm_picker 的 ArmWorker 用的手臂：同一條連線，做完不斷線。"""

    # 和現有程式一樣：只有「高處平著往返盒子」開到 4800，其他（包含垂直升降）最多 3000 mm/min
    FAST = ("travel-box", "travel-home")

    def __init__(self, link):
        self.link = link
        self.transfer = None  # 平著往返盒子的速度；由 Worker 給

    def status(self):
        seen = self.link.must_ask()
        place = type("Cartesian", (), {**seen["xyz"], **dict(zip("abc", seen["spin"]))})
        return type("Status", (), {"state": seen["mode"], "cartesian": place})

    def _feed(self, speed, label, points):
        level = label in self.FAST and self.link.xyz and all(abs(p[2] - self.link.xyz["z"]) <= NEAR for p in points)
        return min(float(self.transfer or speed), 4800.0) if level else min(float(speed), 3000.0)

    def move(self, x, y, z, speed, label=""):
        self.link.line_to(float(x), float(y), float(z), self._feed(speed, label, [(float(x), float(y), float(z))]), label, there=True)

    def move_path(self, points, speed, label=""):
        points = [tuple(map(float, p)) for p in points]
        self.link.lines_to(points, self._feed(speed, label, points), label, there=True)

    def pump_on(self):
        self.link.blow("on")

    def pump_off(self):
        self.link.blow("off")

    def close(self):
        self.pump_off()
