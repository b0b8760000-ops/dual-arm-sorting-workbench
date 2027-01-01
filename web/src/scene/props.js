// 第 3～6 關做事時才出現的東西：十字紙、尺、量到的線、吸取範圍、正在夾的那一件、正在過鏡頭的那一件。
// 每一格都由「要呈現的狀態」算出位置；十字與物品鏡頭看得到，圈圈、線與亮框只有人看得到。
import * as THREE from "three";
import { BELT, EXIT_X, INNER, laneById } from "./layout.js";
import { clamp01, ramp } from "./motion.js";
import { createItem, flat, helper } from "./workcell.js";

const M = 0.001;
export const FOUND_LAYER = 2; // 辨識框：只有鏡頭畫面看得到
const TONES = { wait: "#ffffff", now: "#2a78d6", ok: "#2fa34a", bad: "#e02d33" };
const WATCH = { from: 70, to: 430 };

function paperCross() {
  const group = new THREE.Group(), white = new THREE.MeshStandardMaterial({ color: "#ffffff", roughness: 0.9 }), black = new THREE.MeshBasicMaterial({ color: "#15181d", toneMapped: false });
  const add = (w, h, z, material) => { const mesh = new THREE.Mesh(new THREE.PlaneGeometry(w * M, h * M), material); mesh.position.z = z * M; mesh.receiveShadow = true; group.add(mesh); };
  add(38, 38, 1.2, white);
  add(28, 1.8, 1.5, black); add(1.8, 28, 1.5, black);
  const ring = new THREE.Mesh(new THREE.RingGeometry(22 * M, 26 * M, 56), flat("#ffffff"));
  ring.position.z = 1.8 * M; ring.renderOrder = 7;
  group.add(helper(ring));
  return { group, ring };
}

export function createProps(cell, world) {
  const root = new THREE.Group();
  cell.add(root);
  let spec = null, last = null;
  const drop = (object) => { object.parent?.remove(object); object.traverse((node) => { node.geometry?.dispose(); [].concat(node.material || []).forEach((material) => material.dispose()); }); };

  // ---- 十字紙 ----
  const crosses = new Map();
  function placeCrosses(list = []) {
    const keep = new Set(list.map((one) => one.id));
    for (const [id, one] of crosses) if (!keep.has(id)) { drop(one.group); crosses.delete(id); }
    for (const { id, x, y, shift = [0, 0], state } of list) {
      let one = crosses.get(id);
      if (!one) { one = paperCross(); crosses.set(id, one); root.add(one.group); }
      one.group.position.set((x + shift[0]) * M, (y + shift[1]) * M, 0);
      one.ring.material.color.set(TONES[state] || TONES.wait);
      one.ring.material.opacity = state === "wait" ? 0.55 : 1;
      one.ring.scale.setScalar(state === "now" ? 1.12 : 1);
    }
  }

  // ---- 尺、鐵邊內側（Y＝0）、量到的線 ----
  const ruler = new THREE.Group();
  const block = (parent, x0, x1, y0, y1, z0, z1, material) => {
    const mesh = new THREE.Mesh(new THREE.BoxGeometry((x1 - x0) * M, (y1 - y0) * M, (z1 - z0) * M), material);
    mesh.position.set(((x0 + x1) / 2) * M, ((y0 + y1) / 2) * M, ((z0 + z1) / 2) * M);
    parent.add(mesh);
    return mesh;
  };
  const wood = new THREE.MeshStandardMaterial({ color: "#ffd35c", roughness: 0.6 }), ink = new THREE.MeshStandardMaterial({ color: "#3b3f46" });
  const stick = block(ruler, 300, 330, 0, 1, 5.5, 8, wood); // 長度跟著輸送帶全寬
  stick.castShadow = true;
  const ticks = Array.from({ length: 61 }, (_, index) => index * 10).map((y) => ({ y, mesh: block(ruler, 300, y % 50 ? 308 : 316, y - 0.6, y + 0.6, 8, 8.4, ink) }));
  root.add(ruler);
  const zero = helper(block(root, 0, BELT.length, INNER - 3, INNER + 3, 5, 9, flat("#ffb020", 0.95)));
  zero.renderOrder = 8;
  const lines = Array.from({ length: 8 }, () => { const mesh = helper(block(root, 0, BELT.length, -1.4, 1.4, 1, 3, flat("#ffffff", 0.95))); mesh.renderOrder = 8; return mesh; });

  // ---- 量帶速的兩個記號 ----
  const gates = [0, 1].map(() => { const gate = helper(block(root, -3, 3, BELT.y0, BELT.y1, 2, 6, flat("#ffb020", 1))); gate.renderOrder = 9; return gate; });

  // ---- 吸盤對準用的垂直線 ----
  const plumb = helper(new THREE.Mesh(new THREE.CylinderGeometry(0.0007, 0.0007, 1, 8).rotateX(Math.PI / 2).translate(0, 0, 0.5), flat("#2a78d6", 0.9, { depthTest: false })));
  const dot = helper(new THREE.Mesh(new THREE.RingGeometry(0.0016, 0.0034, 28), flat("#2a78d6", 1, { depthTest: false })));
  plumb.renderOrder = 18; dot.renderOrder = 19;
  root.add(plumb, dot);

  // ---- 吸取線與搆得到的範圍、要放東西的地方 ----
  const reach = helper(block(root, 0, 1, 0, 1, 1.6, 2, flat("#2fa34a", 0.45))), pick = helper(block(root, -2, 2, 0, 1, 2, 5, flat("#ffb020", 1)));
  reach.renderOrder = 7; pick.renderOrder = 9;
  const spot = helper(new THREE.LineLoop(new THREE.BufferGeometry().setFromPoints([[-1, -1], [1, -1], [1, 1], [-1, 1]].map(([x, y]) => new THREE.Vector3(x, y, 0))), new THREE.LineBasicMaterial({ color: "#ffd400" })));
  const pad = helper(new THREE.Mesh(new THREE.PlaneGeometry(2, 2), flat("#ffd400", 0.35)));
  spot.renderOrder = pad.renderOrder = 8;
  root.add(spot, pad);
  const stretch = (mesh, y0, y1) => { mesh.scale.y = (y1 - y0) / 1; mesh.position.y = ((y0 + y1) / 2) * M; };

  // ---- 物品 ----
  function shown(slot, want) {
    if (slot.key === (want?.id || null)) return;
    if (slot.made) drop(slot.made.group);
    slot.key = want?.id || null; slot.made = null; slot.t = 0; slot.at = null;
    if (!want) return;
    slot.made = createItem(want.product, want.bad);
    const long = want.product === "tape" ? [62, 24] : [31, 18];
    const box = new THREE.LineLoop(new THREE.BufferGeometry().setFromPoints([[-1, -1], [1, -1], [1, 1], [-1, 1]].map(([x, y]) => new THREE.Vector3(x * long[0] * M, y * long[1] * M, slot.made.height + 0.001))), new THREE.LineBasicMaterial({ color: "#ffd400", depthTest: false }));
    box.renderOrder = 30;
    box.layers.set(FOUND_LAYER);
    slot.made.group.add(box); slot.made.box = box;
    root.add(slot.made.group);
  }
  const held = { key: null }, passing = { key: null };
  const spotOf = new THREE.Vector3();
  function moveItem(dt, reduced) {
    const want = spec?.item || null;
    shown(held, want);
    if (!held.made) return false;
    const { group, ring, height, box } = held.made;
    if (held.at !== want.at) { held.at = want.at; held.t = 0; held.from = group.position.clone(); }
    held.t += reduced ? 1 : dt;
    ring.visible = want.at === "belt";
    ring.material.color.set("#ffd400"); ring.material.opacity = 0.95;
    box.visible = want.at === "belt";
    if (want.at === "belt") group.position.set(want.x * M, want.y * M, 0.001);
    else if (want.at === "held") {
      cell.worldToLocal(world.arms[want.arm].tip.getWorldPosition(spotOf));
      group.position.set(spotOf.x, spotOf.y, spotOf.z - height);
    } else {
      const fall = clamp01(held.t / 0.24), floor = want.at === "bin" ? 0.005 : 0.001;
      const to = want.at === "bin" ? [want.bin[0] * M, want.bin[1] * M] : [held.from.x, held.from.y];
      group.position.set(to[0], to[1], held.from.z + (floor - held.from.z) * fall ** 2);
      return fall < 1;
    }
    return want.at === "held";
  }
  function movePassing(dt, reduced) {
    const want = spec?.watch || null;
    shown(passing, want);
    if (!passing.made) return false;
    const time = want.ms / 1000, more = 0.45;
    passing.t = reduced ? time + more : Math.min(time + more, passing.t + dt);
    const from = want.from ?? WATCH.from, to = want.to ?? WATCH.to, x = Math.min(from + ((to - from) * passing.t) / time, to + 30);
    const { group, ring, box } = passing.made;
    group.position.set(x * M, (want.y ?? laneById[want.lane].center) * M, 0.001);
    world.setBelt(20 + x);
    box.visible = x < EXIT_X;
    const amount = want.verdict ? Math.max(reduced ? 1 : 0, ramp(passing.t, time, time + 0.3)) : 0;
    ring.visible = amount > 0.01;
    ring.material.color.set({ good: "#3ddc68", defect: "#e5484d", unknown: "#f0a91b" }[want.verdict] || "#ffffff");
    ring.material.opacity = 0.95 * amount;
    return passing.t < time + more;
  }

  return {
    set(next) { spec = next || null; },
    /** 回傳還有沒有東西在動。hidden：示範播放中，全部收起來。 */
    update(dt, reduced, hidden) {
      root.visible = !hidden && Boolean(spec);
      if (!root.visible) return false;
      if (spec !== last) {
        last = spec;
        placeCrosses(spec.crosses);
        ruler.visible = Boolean(spec.ruler);
        if (spec.ruler) { const { at, to } = spec.ruler, long = Math.max(10, to - at); ruler.position.y = at * M; stick.scale.y = long; stick.position.y = (long / 2) * M; for (const { y, mesh } of ticks) mesh.visible = y <= long; }
        zero.visible = Boolean(spec.zero);
        lines.forEach((mesh, index) => { const y = spec.lines?.[index]; mesh.visible = Number.isFinite(y); if (mesh.visible) mesh.position.y = y * M; });
        gates.forEach((mesh, index) => { mesh.visible = Boolean(spec.gates); if (mesh.visible) mesh.position.x = spec.gates[index] * M; });
        const band = spec.reach;
        reach.visible = Boolean(band) && band.to > band.from; pick.visible = Boolean(band);
        if (band) { reach.scale.x = band.to - band.from; reach.position.x = ((band.from + band.to) / 2) * M; stretch(reach, band.y0, band.y1); stretch(pick, band.y0, band.y1); pick.position.x = band.x * M; }
        const place = spec.place;
        spot.visible = pad.visible = Boolean(place);
        if (place) for (const mesh of [spot, pad]) { mesh.position.set(place.x * M, place.y * M, 1.6 * M); mesh.scale.set((place.product === "tape" ? 68 : 38) * M, 27 * M, 1); }
      }
      plumb.visible = dot.visible = Boolean(spec.plumb);
      if (spec.plumb) {
        cell.worldToLocal(world.arms[spec.plumb].tip.getWorldPosition(spotOf));
        plumb.position.set(spotOf.x, spotOf.y, 0.002); plumb.scale.z = Math.max(0.001, spotOf.z - 0.002);
        dot.position.set(spotOf.x, spotOf.y, 0.0025);
      }
      const a = moveItem(dt, reduced), b = movePassing(dt, reduced);
      return a || b;
    },
    /** 十字編號要標在哪裡（工作站座標，m）。 */
    anchor(id, out) { const one = crosses.get(id); return root.visible && one ? out.copy(one.group.position) : null; },
    clear() { spec = null; },
  };
}
