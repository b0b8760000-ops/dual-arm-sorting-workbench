import test from "node:test";
import assert from "node:assert/strict";
import * as THREE from "three";
import { createSkeleton, solveDown } from "../src/scene/robot.js";
import { armLocal, HOME, mixPose } from "../src/scene/motion.js";
import { ARMS, BINS, LANES } from "../src/scene/layout.js";

function check(pose) {
  const arm = createSkeleton();
  arm.setAngles(solveDown(pose));
  arm.root.updateMatrixWorld(true);
  const tip = arm.tip.getWorldPosition(new THREE.Vector3());
  const want = new THREE.Vector3(pose.r * Math.cos(pose.th), pose.r * Math.sin(pose.th), pose.z);
  const down = new THREE.Vector3(0, 0, 1).transformDirection(arm.tip.matrixWorld);
  return { error: tip.distanceTo(want) * 1000, down: down.z };
}

test("原點姿勢＝六軸都是 0", () => {
  solveDown(HOME).forEach((value) => assert.ok(Math.abs(value) < 0.002, String(value)));
});

test("示範會走到的每一點都搆得到，而且吸盤朝下", () => {
  const targets = [HOME];
  for (const lane of LANES) for (const z of [14, 40, 100]) targets.push(armLocal(lane.arm, [ARMS[lane.arm].pickX, lane.center, z]));
  for (const bin of BINS) for (const z of [90, 130]) targets.push(armLocal(bin.arm, [bin.x, bin.y, z]));
  for (const pose of targets) {
    const { error, down } = check(pose);
    assert.ok(error < 1, `差 ${error.toFixed(2)} mm：${JSON.stringify(pose)}`);
    assert.ok(down < -0.999, `沒有朝下 ${down}`);
  }
});

test("從吸取點轉到收集盒：半徑不會縮進底座", () => {
  const a = armLocal("right", [840, 126, 100]), b = armLocal("right", [1100, -109, 100]);
  for (let t = 0; t <= 1; t += 0.1) assert.ok(mixPose(a, b, t).r > 0.13);
});
