// 運轉中的產線：依後端資料的「拍到、判定、手臂做到哪一步」，畫出 t 那一刻的物品與兩支手臂。
// 只看傳進來的 t，不累積狀態；t 停住，畫面就停住。物品離開鏡頭後用帶速推算、手臂關節是示意，都不是量到的。
import * as THREE from "three";
import { STAGE, stepAt, touchOf, USUAL } from "../flow/show-view.js";
import { ARMS, binFor, EXIT_X, laneById } from "./layout.js";
import { armLocal, armWorld, clamp01, mix, poseAt, ramp } from "./motion.js";
import { FOUND_LAYER } from "./props.js";
import { createItem } from "./workcell.js";

const M = 0.001;
const HOVER = 60, LIFT = 120, DROP = 95; // 資料裡沒有設定值時用的
const RINGS = { good: "#3ddc68", defect: "#e5484d", unknown: "#f0a91b" };
const HEAD = 2.2; // 資料比畫面早到一點，物品可以先從鏡頭前滑進來
export const LANDED = 0.55; // 「放入收集盒」開始後多久放開

/** 這次運轉的設定：吸取點（右臂雙道時每一道不同）、等待、搬運、放開的高度（mm）。 */
export const spotOf = (values, id, lane) => { const own = values?.arm?.[id] || {}; return { x: own.lines?.[lane] ?? own.pickX ?? ARMS[id].pickX, hover: own.hover ?? HOVER, lift: own.safe ?? LIFT, drop: own.release ?? DROP }; };

/** 一支手臂在 t 秒的姿勢（極座標）。物品剛好在正中間時沒有「對準物品」，就從等待或下降算起。 */
export function poseOf(id, items, t, values) {
  const own = spotOf(values, id), HOVER = own.hover, LIFT = own.lift, DROP = own.drop, base = id === "right" ? "L3" : "L2";
  const rest = (lane) => armLocal(id, [spotOf(values, id, lane).x, laneById[lane].center, HOVER]);
  let home = rest(base); // 這一件開始前等在哪；雙道時可能停在第 4 道
  const keys = [[-1e6, home]];
  for (const item of items) {
    if (item.arm !== id || item.steps.length < 2) continue;
    const at = (name) => stepAt(item, name), down = at(STAGE.down), align = at(STAGE.align) ?? at(STAGE.wait) ?? down, carry = at(STAGE.carry), drop = at(STAGE.drop), back = at(STAGE.back);
    const x = spotOf(values, id, item.lane).x, y = item.y ?? laneById[item.lane].center, p = (px, py, z) => armLocal(id, [px, py, z]);
    const above = p(x, y, HOVER), top = p(x, y, item.product === "tape" ? 16 : 15);
    if (align === null || align > t) continue;
    const touch = down === null ? null : touchOf(item), ready = Math.min(align + 1, down === null ? Infinity : Math.max(align, down)); // 對準和下降離得很近時，時間不能前後顛倒
    keys.push([align, home], [ready + 1e-4, above]);
    home = rest(back === null ? base : item.next ?? base);
    if (down === null) continue;
    keys.push([down + (touch - down) * 0.2, above], [touch, top]);
    if (carry !== null) {
      const bin = binFor(id, item.product), over = p(bin.x, bin.y, LIFT), there = drop ?? carry + USUAL[id].carry;
      keys.push([carry, top], [carry + 0.5, p(x, y, LIFT)], [there, over]);
      if (drop !== null) keys.push([drop + 0.35, p(bin.x, bin.y, DROP)], [drop + LANDED, p(bin.x, bin.y, DROP)], [drop + 0.95, over]);
      if (back !== null) keys.push([back + 0.05, over], [back + USUAL[id].carry * 0.9, home]);
    } else if (back !== null) keys.push([back, top], [back + 0.45, above], [back + 1.5, home]);
  }
  keys.sort((a, b) => a[0] - b[0]);
  return poseAt(keys, t);
}

/** 物品在皮帶上的 X：皮帶是定速，一律用設定的帶速推算，和手臂排時間用的是同一個。鏡頭測速會跳，不用。 */
export const beltX = (item, belt, t) => item.seen.x + belt * (t - item.seen.t);

export function createLine(cell, world) {
  const root = new THREE.Group();
  cell.add(root);
  const free = new Map(), used = new Map(); // 做好的物品重複使用
  function take(id, product, bad) {
    const key = `${product}.${bad}`;
    let one = used.get(id);
    if (one?.key === key) return one;
    if (one) give(id);
    one = free.get(key)?.pop();
    if (!one) {
      one = { ...createItem(product, bad), key };
      const long = product === "tape" ? [62, 24] : [31, 18];
      const frame = new THREE.Shape(), hole = new THREE.Path(), corners = (grow) => [[-1, -1], [1, -1], [1, 1], [-1, 1]].map(([x, y]) => new THREE.Vector2(x * (long[0] + grow) * M, y * (long[1] + grow) * M));
      frame.setFromPoints(corners(1.6)); hole.setFromPoints(corners(0)); frame.holes.push(hole);
      one.box = new THREE.Mesh(new THREE.ShapeGeometry(frame), new THREE.MeshBasicMaterial({ color: "#ffd400", depthTest: false, transparent: true, toneMapped: false }));
      one.box.position.z = one.height + 0.001;
      one.box.renderOrder = 30; one.box.layers.set(FOUND_LAYER);
      one.group.add(one.box);
      root.add(one.group);
    }
    one.group.visible = true;
    used.set(id, one);
    return one;
  }
  function give(id) {
    const one = used.get(id);
    one.group.visible = false;
    if (!free.has(one.key)) free.set(one.key, []);
    free.get(one.key).push(one);
    used.delete(id);
  }
  const poses = {};

  /** snap：後端那一包；t：畫到第幾秒。回傳兩臂姿勢，讓舞台接著用。 */
  function draw(snap, t) {
    const { run, items, issues, values } = snap, belt = values.belt;
    root.visible = true;
    world.setBelt(20 + belt * t);
    const clocks = {};
    for (const id of ["right", "left"]) {
      clocks[id] = Math.min(t, ...issues.filter((one) => one.arm === id).map((one) => one.t)); // 停住的手臂留在停住的地方
      poses[id] = poseOf(id, items, clocks[id], values);
      world.arms[id].pose(poses[id]);
      world.setSuction(id, "off");
    }
    const keep = new Set(), inBin = {};
    for (const item of items) {
      if (item.seen.t - HEAD > t) continue;
      const bad = item.fake ? item.fake.bad : item.verdict === "defect", live = run.live && item.fake?.held !== false;
      const touch = item.arm ? touchOf(item) : null, own = item.arm ? clocks[item.arm] : t;
      const drop = stepAt(item, STAGE.drop), open = drop === null ? Infinity : drop + LANDED, fell = item.fake?.fell ?? Infinity;
      const picked = run.live && touch !== null && own >= touch;
      if (picked && own < Math.min(open, fell) && item.result !== "missed") world.setSuction(item.arm, "on");
      let place;
      if (picked && live) {
        if (own < open && t < fell) { const [x, y, z] = armWorld(item.arm, poses[item.arm]); place = { x, y, z: z - (item.product === "tape" ? 16 : 15) }; }
        else if (t >= fell) { const [x, y, z] = armWorld(item.arm, poses[item.arm]); place = { x, y, z: mix(z - 15, 1, clamp01((t - fell) / 0.25) ** 2) }; }
        else {
          const bin = binFor(item.arm, item.product), key = `${item.arm}.${item.product}`;
          if (inBin[key] !== undefined) { keep.delete(inBin[key]); }
          inBin[key] = item.id;
          place = { x: bin.x, y: bin.y, z: mix(spotOf(values, item.arm).drop - 15, 5, clamp01((t - open) / 0.3) ** 2), bin: true };
        }
      } else {
        const x = beltX(item, belt, t);
        if (x > 1452) continue;
        place = { x, y: item.y ?? laneById[item.lane].center, z: 1, belt: true };
      }
      keep.add(item.id);
      const one = take(item.id, item.product, bad);
      one.group.position.set(place.x * M, place.y * M, place.z * M);
      one.group.scale.setScalar(Math.max(0.01, ramp(t, item.seen.t - HEAD, item.seen.t - HEAD + 0.6)));
      const amount = item.verdict && place.belt ? ramp(t, item.judgedAt, item.judgedAt + 0.6) : 0;
      one.ring.visible = amount > 0.01;
      one.ring.material.color.set(RINGS[item.verdict] || "#ffffff");
      one.ring.material.opacity = 0.95 * amount;
      one.ring.scale.setScalar(mix(0.6, 1, amount));
      one.box.visible = Boolean(place.belt) && place.x < EXIT_X + 20;
    }
    for (const id of [...used.keys()]) if (!keep.has(id)) give(id);
    return poses;
  }
  return {
    draw,
    clear() { for (const id of [...used.keys()]) give(id); root.visible = false; for (const id of ["right", "left"]) world.setSuction(id, "off"); },
  };
}
