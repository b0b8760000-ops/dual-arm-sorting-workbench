// 每一關的示範動畫：update(t) 只看時間，不累積狀態，所以可以直接跳到任何一秒（減少動態時只畫最後一格）。
// 都是示意動作，不是實機軌跡；帶速也加快了。
import * as THREE from "three";
import { ARMS, binFor, EXIT_X, INNER, laneById } from "./layout.js";
import { armLocal, armWorld, clamp01, HOME, mix, poseAt, ramp, REST, waiting } from "./motion.js";
import { demoRun, snapshot } from "../data/line-sim.js";
import { createItem, flat, helper } from "./workcell.js";

const M = 0.001;
const HOVER = 60, LIFT = 120, DROP = 95;
const DEMO = demoRun(0, 2.5);

/** 一次夾放：ta 秒碰到物品。回傳手臂姿勢與物品在哪裡。 */
function cycle(armId, item, at, ta, t, speed = 0) {
  const lane = laneById[item.lane], bin = binFor(armId, item.product);
  const top = item.height * 1000;
  const p = (x, y, z) => armLocal(armId, [x, y, z]);
  const lifted = at + speed * 0.25;
  const pose = poseAt([
    [ta - 1.2, waiting(armId)], [ta - 0.6, p(at, lane.center, HOVER)], [ta, p(at, lane.center, top)], [ta + 0.25, p(lifted, lane.center, top)],
    [ta + 0.7, p(lifted, lane.center, LIFT)], [ta + 1.7, p(bin.x, bin.y, LIFT)], [ta + 2.0, p(bin.x, bin.y, DROP)],
    [ta + 2.15, p(bin.x, bin.y, DROP)], [ta + 2.4, p(bin.x, bin.y, LIFT)], [ta + 3.4, waiting(armId)],
  ], t);
  const phase = t < ta ? "belt" : t < ta + 2.1 ? "held" : "bin";
  return { pose, phase, bin, fall: clamp01((t - ta - 2.1) / 0.22) };
}

/** 依 cycle 的結果擺物品。 */
function carry(armId, item, state, pose) {
  if (state.phase === "held") {
    const [x, y, z] = armWorld(armId, pose);
    item.group.position.set(x * M, y * M, z * M - item.height);
  } else if (state.phase === "bin") {
    item.group.position.set(state.bin.x * M, state.bin.y * M, mix(DROP * M - item.height, 0.005, state.fall ** 2));
  }
}

export function createDemos(world) {
  const { cell, cameras, arms } = world;
  const stageGroup = new THREE.Group();
  cell.add(stageGroup);

  function clear() {
    for (const child of [...stageGroup.children]) {
      stageGroup.remove(child);
      child.traverse((node) => { node.geometry?.dispose(); node.material?.dispose?.(); });
    }
  }
  const add = (object) => { stageGroup.add(object); return object; };
  const item = (product, bad, lane) => {
    const made = createItem(product, bad);
    add(made.group);
    return Object.assign(made, { lane });
  };
  const ringOn = (made, amount) => {
    made.ring.visible = amount > 0.01;
    made.ring.material.opacity = 0.95 * amount;
    made.ring.scale.setScalar(mix(0.6, 1, amount));
  };
  const cross = (x, y) => {
    const group = new THREE.Group();
    const material = flat("#ffffff");
    for (const size of [[0.026, 0.004], [0.004, 0.026]]) group.add(new THREE.Mesh(new THREE.PlaneGeometry(...size), material));
    group.position.set(x * M, y * M, 1.8 * M);
    group.children.forEach((mesh) => { mesh.renderOrder = 3; });
    add(group);
    return { x, y, set(done) { material.color.set(done > 0.5 ? "#2fa34a" : "#ffffff"); group.scale.setScalar(1 + 0.5 * Math.sin(Math.PI * clamp01(done))); } };
  };
  const bar = (color, width = 6, height = 3) => {
    const geometry = new THREE.BoxGeometry(1, width * M, height * M);
    geometry.translate(0.5, 0, 0);
    const mesh = add(helper(new THREE.Mesh(geometry, flat(color, 0.95))));
    mesh.renderOrder = 8;
    return { mesh, set(x0, x1, y, z = 7) { mesh.visible = x1 - x0 > 0.5; mesh.scale.x = Math.max(0.0001, (x1 - x0) * M); mesh.position.set(x0 * M, y * M, z * M); } };
  };
  const arrow = (direction) => {
    const group = new THREE.Group();
    const material = flat("#2a78d6", 1, { depthTest: false });
    const shaft = new THREE.Mesh(new THREE.CylinderGeometry(0.0035, 0.0035, 0.05, 14).translate(0, 0.05, 0), material);
    const head = new THREE.Mesh(new THREE.ConeGeometry(0.0105, 0.024, 20).translate(0, 0.087, 0), material);
    group.add(shaft, head);
    group.quaternion.setFromUnitVectors(new THREE.Vector3(0, 1, 0), new THREE.Vector3(...direction));
    helper(add(group));
    [shaft, head].forEach((mesh) => { mesh.renderOrder = 20; });
    return { set([x, y, z], on) {
      group.position.set(x * M, y * M, z * M);
      material.color.set(on ? "#2a78d6" : "#8a94a3");
      material.opacity = on ? 1 : 0.55;
      group.scale.setScalar(on ? 1.15 : 0.9);
    } };
  };

  // 每個 build() 回傳 { duration, view, grown?, update(t) }；grown 是示範時要先長好的部分。
  const builders = {
    connect() {
      const order = ["main", "left", "right"];
      return { duration: 5.6, view: "overview", tint: true, update(t) {
        order.forEach((id, index) => {
          const at = 0.3 + index * 0.5;
          cameras[id].zone.tint.value = ramp(t, at, at + 0.35);
          cameras[id].setBeam(ramp(t, at, at + 0.3) * (1 - ramp(t, at + 0.9, at + 1.4)));
        });
        ["right", "left"].forEach((id, index) => {
          const at = 2.2 + index * 0.4;
          arms[id].zone.tint.value = ramp(t, at, at + 0.4);
          arms[id].pose(poseAt([[3 + index, REST], [4.1 + index, HOME]], t));
        });
        world.setWave(mix(-0.3, 1.9, ramp(t, 4.4, 5.6)));
      } };
    },

    manual() {
      const base = [993, 246, 85]; // 左臂面向畫面，箭頭看得清楚
      const at = (dx, dy, dz) => armLocal("left", [base[0] + dx, base[1] + dy, base[2] + dz]);
      const keys = [[0.3, at(0, 0, 0)], [0.9, at(55, 0, 0)], [1.5, at(0, 0, 0)], [1.8, at(0, 0, 0)], [2.4, at(0, -55, 0)], [3, at(0, 0, 0)], [3.3, at(0, 0, 0)], [3.9, at(0, 0, 55)], [4.5, at(0, 0, 0)]];
      const arrows = [arrow([1, 0, 0]), arrow([0, -1, 0]), arrow([0, 0, 1])];
      return { duration: 4.8, view: "manual", update(t) {
        const pose = poseAt(keys, t);
        arms.left.pose(pose); arms.right.pose(HOME);
        const tip = armWorld("left", pose);
        const active = t < 1.65 ? 0 : t < 3.15 ? 1 : t < 4.6 ? 2 : -1;
        arrows.forEach((one, index) => one.set(tip, index === active));
      } };
    },

    camera() {
      const edge = bar("#ffb020", 7, 4);
      const near = [[220, 70], [220, 180], [220, 290], [312, 290], [312, 180], [312, 70]].map((p) => cross(...p));
      const far = [[690, 80], [820, 230], [960, 100], [1120, 250]].map((p) => cross(...p));
      return { duration: 6.2, view: "lens", grown: { lanes: 0 }, update(t) {
        edge.set(0, mix(0, 1480, ramp(t, 0.2, 1.3)), INNER);
        world.setLanes(ramp(t, 1.2, 2.8));
        cameras.main.setBeam(ramp(t, 2.6, 3));
        near.forEach((one, index) => one.set((t - 3 - index * 0.2) / 0.25));
        cameras.left.setBeam(0.7 * ramp(t, 4.3, 4.7)); cameras.right.setBeam(0.7 * ramp(t, 4.3, 4.7));
        far.forEach((one, index) => one.set((t - 4.8 - index * 0.2) / 0.25));
        arms.right.pose(HOME); arms.left.pose(HOME);
      } };
    },

    arm() {
      const points = { right: [[790, 60], [850, 126], [930, 90]], left: [[930, 290], [1000, 240], [1050, 300]] };
      const crosses = {}, keys = {};
      for (const [id, list] of Object.entries(points)) {
        crosses[id] = list.map((p) => cross(...p));
        keys[id] = [[0.2, HOME]];
        list.forEach(([x, y], index) => {
          const t = 0.9 + index * 1.1;
          keys[id].push([t, armLocal(id, [x, y, 45])], [t + 0.3, armLocal(id, [x, y, 3])], [t + 0.5, armLocal(id, [x, y, 3])], [t + 0.75, armLocal(id, [x, y, 45])]);
        });
        keys[id].push([5, HOME]);
      }
      return { duration: 5.8, view: "teach", grown: { lanes: 1, bins: 0 }, update(t) {
        for (const id of ["right", "left"]) {
          arms[id].pose(poseAt(keys[id], t));
          crosses[id].forEach((one, index) => one.set((t - 1.2 - index * 1.1) / 0.25));
        }
        world.setBins(ramp(t, 4.7, 5.6));
      } };
    },

    static() {
      const right = item("eraser", false, "L3"), left = item("tape", false, "L2");
      return { duration: 6.6, view: "teach", grown: { lanes: 1, bins: 1 }, update(t) {
        for (const [id, one, ta] of [["right", right, 1], ["left", left, 2.6]]) {
          const state = cycle(id, one, ARMS[id].pickX, ta, t);
          arms[id].pose(state.pose);
          ringOn(one, 0);
          if (state.phase === "belt") one.group.position.set(ARMS[id].pickX * M, laneById[one.lane].center * M, 0.001);
          else carry(id, one, state, state.pose);
        }
      } };
    },

    vision() {
      const good = item("eraser", false, "L3"), bad = item("tape", true, "L2");
      const speed = 120;
      return { duration: 5, view: "vision", grown: { lanes: 1, bins: 1 }, update(t) {
        world.setBelt(speed * t);
        cameras.main.setBeam(1);
        arms.right.pose(HOME); arms.left.pose(HOME);
        [[good, 150], [bad, 60]].forEach(([one, from]) => {
          const x = from + speed * t;
          one.group.position.set(x * M, laneById[one.lane].center * M, 0.001);
          const exit = EXIT_X + (one.product === "tape" ? 56 : 23);
          ringOn(one, ramp(x, exit, exit + 25)); // 離開鏡頭後才有判定
        });
      } };
    },

    timing() {
      const one = item("eraser", false, "L3");
      const trail = bar("#ffb020", 8, 4);
      const posts = [200, 700].map((x) => { const tick = bar("#ffb020", 40, 3); tick.set(x - 2, x + 2, 15, 8); return tick; });
      return { duration: 6, view: "timing", grown: { lanes: 1, bins: 1 }, update(t) {
        const x = mix(200, 700, clamp01((t - 0.3) / 3));
        world.setBelt(x - 200);
        one.group.position.set(x * M, laneById.L3.center * M, 0.001);
        ringOn(one, 0);
        trail.set(200, x, 15, 8);
        posts[1].mesh.material.color.set(x >= 699 ? "#2fa34a" : "#ffb020");
        ["right", "left"].forEach((id, index) => {
          const lane = laneById[id === "right" ? "L3" : "L2"], at = 3.6 + index * 1.1;
          const p = (z) => armLocal(id, [ARMS[id].pickX, lane.center, z]);
          arms[id].pose(poseAt([[at - 0.5, p(HOVER)], [at, p(15)], [at + 0.2, p(15)], [at + 0.6, p(HOVER)]], t));
        });
      } };
    },

    dynamic: () => line(16),
    show: () => line(Infinity),
  };

  /** 整條產線：和真的運轉走同一套畫法，只是資料是示範的。 */
  function line(duration) {
    const warm = 9, step = 0.5;
    let snap = null, at = -1;
    return { duration, view: "overview", grown: { lanes: 1, bins: 1 }, still: 6, update(clock) {
      const slot = Math.ceil((clock + warm) / step) * step;
      if (slot !== at) { at = slot; snap = snapshot(DEMO, slot * 1000); }
      cameras.main.setBeam(0.8);
      world.line.draw(snap, (clock + warm) * DEMO.rate);
    } };
  }

  return { build(id) { clear(); return builders[id](); }, clear() { clear(); world.line.clear(); } };
}
