// 工作站的零件：皮帶、鐵邊、工作桌、四道、鏡頭架、三台鏡頭、收集盒、兩支手臂。
// cell 群組的座標就是 layout.js 的座標（X 下游、Y 往內、Z 往上），單位 m。
import * as THREE from "three";
import { RoundedBoxGeometry } from "three/examples/jsm/geometries/RoundedBoxGeometry.js";
import { ARMS, BELT, BIN, BINS, CAMERAS, EDGE, LANES, RAILS, RIG } from "./layout.js";
import { createZone, zoneMaterial } from "./materials.js";
import { createArm } from "./robot.js";

const M = 0.001;
export const HELPER_LAYER = 1; // 輔助標示放這層，鏡頭小畫面看不到

export function helper(object) {
  object.traverse((child) => child.layers.set(HELPER_LAYER));
  return object;
}
export const flat = (color, opacity = 1, extra = {}) => new THREE.MeshBasicMaterial({
  color, transparent: true, opacity, depthWrite: false, side: THREE.DoubleSide, toneMapped: false, ...extra });

export function buildWorkcell(cell, geometries) {
  const zones = {
    env: createZone({ wave: true }),
    "arm.right": createZone(), "arm.left": createZone(),
    "camera.main": createZone(), "camera.left": createZone(), "camera.right": createZone(),
  };
  const box = (x0, x1, y0, y1, z0, z1, material, { parent = cell, radius = 0, shadow = true } = {}) => {
    const size = [(x1 - x0) * M, (y1 - y0) * M, (z1 - z0) * M];
    const mesh = new THREE.Mesh(radius ? new RoundedBoxGeometry(...size, 3, radius * M) : new THREE.BoxGeometry(...size), material);
    mesh.position.set(((x0 + x1) / 2) * M, ((y0 + y1) / 2) * M, ((z0 + z1) / 2) * M);
    mesh.castShadow = mesh.receiveShadow = shadow;
    parent.add(mesh);
    return mesh;
  };
  const env = (color, extra) => zoneMaterial(zones.env, { color, ...extra });

  // ---- 皮帶、鐵邊、工作桌 ----
  const steel = env("#c4ccd6", { roughness: 0.42, metalness: 0.35 });
  const frame = env("#8b95a3", { roughness: 0.5, metalness: 0.2 });
  const table = env("#b3bfce");
  const cloth = box(0, BELT.length, BELT.y0, BELT.y1, -14, 0, env("#2f7d54", { roughness: 0.85 }));
  const rails = [RAILS.right, RAILS.left].map(([y0, y1]) => box(0, BELT.length, y0, y1, -40, 5, steel, { radius: 2 }));
  const under = box(6, BELT.length - 6, BELT.y0 + 2, BELT.y1 - 2, -36, -16, frame);
  box(600, 1240, -330, RAILS.right[0] - 4, -40, 0, table, { radius: 8 });
  const farTable = box(600, 1240, RAILS.left[1] + 4, 690, -40, 0, table, { radius: 8 });
  const rollers = [];
  // 皮帶兩端的滾筒
  for (const x of [0, BELT.length]) {
    const roller = new THREE.Mesh(new THREE.CylinderGeometry(0.018, 0.018, 0.3, 28), frame);
    roller.position.set(x * M, ((BELT.y0 + BELT.y1) / 2) * M, -0.018);
    roller.castShadow = true;
    cell.add(roller);
    rollers.push(roller);
  }

  // 皮帶上的細線：皮帶動的時候看得出來
  const markGeometry = new THREE.BoxGeometry(2.4 * M, 296 * M, 0.4 * M);
  const markMaterial = env("#56a078", { roughness: 0.9 });
  const gap = 74, count = BELT.length / gap;
  const marks = new THREE.InstancedMesh(markGeometry, markMaterial, count);
  marks.receiveShadow = true;
  marks.frustumCulled = false;
  cell.add(marks);
  const markMatrix = new THREE.Matrix4();
  let edge = EDGE, travelled = 20;
  const beltMid = () => (edge.near + edge.far) / 2, beltWide = () => (edge.far - edge.near) / (BELT.y1 - BELT.y0);
  const markSize = new THREE.Matrix4();
  function setBelt(travel) {
    travelled = travel;
    for (let i = 0; i < count; i += 1) {
      markMatrix.makeTranslation((((i * gap + travel) % BELT.length + BELT.length) % BELT.length) * M, beltMid() * M, 0.2 * M).multiply(markSize.makeScale(1, beltWide(), 1));
      marks.setMatrixAt(i, markMatrix);
    }
    marks.instanceMatrix.needsUpdate = true;
  }
  setBelt(20);

  // ---- 四道：平常只有淡淡的邊線，第 3 關過了才上色 ----
  const lanes = LANES.map((lane) => {
    const outline = new THREE.LineSegments(new THREE.BufferGeometry().setFromPoints([lane.y0 + 2, lane.y1 - 2].flatMap((y) =>
      [new THREE.Vector3(0, y * M, 0.8 * M), new THREE.Vector3(BELT.length * M, y * M, 0.8 * M)])),
    new THREE.LineBasicMaterial({ color: "#ffffff", transparent: true, opacity: 0.3 }));
    const geometry = new THREE.PlaneGeometry(BELT.length * M, 1);
    geometry.translate((BELT.length * M) / 2, 0, 0); // 從上游端開始長
    const fill = new THREE.Mesh(geometry, flat(lane.color, 0));
    fill.renderOrder = 1;
    cell.add(outline, fill);
    return { ...lane, fill, outline };
  });
  /** 第 3 關量到的範圍；沒量過就是畫圖用的尺寸。 */
  let laneRanges = null;
  function setLaneRanges(ranges) {
    laneRanges = ranges;
    const inBelt = (y) => Math.min(edge.far, Math.max(edge.near, y + edge.near - EDGE.near));
    for (const lane of lanes) {
      const [y0, y1] = ranges?.[lane.id] || [inBelt(lane.y0), inBelt(lane.y1)];
      lane.fill.position.set(0, ((y0 + y1) / 2) * M, 0.9 * M);
      lane.fill.scale.y = Math.max(1, y1 - y0 - 4) * M;
      const points = lane.outline.geometry.getAttribute("position");
      [y0 + 2, y0 + 2, y1 - 2, y1 - 2].forEach((y, index) => points.setY(index, y * M));
      points.needsUpdate = true;
    }
  }
  setLaneRanges(null);
  /** 輸送帶的尺寸：綠帶從、綠帶到、全寬。沒給就用預設。 */
  function setEdge(next) {
    const { near, far, total } = { ...EDGE, ...Object.fromEntries(Object.entries(next || {}).filter(([, value]) => Number.isFinite(value))) };
    if (!(near > 0 && far > near + 1)) return; // 打到一半的數字先不畫
    edge = { near, far, total: Math.max(total, far + 1) };
    const fit = (mesh, y0, y1, was) => { mesh.position.y = ((y0 + y1) / 2) * M; mesh.scale.y = (y1 - y0) / was; };
    const wide = BELT.y1 - BELT.y0;
    fit(cloth, near, far, wide); fit(under, near + 2, far - 2, wide - 4);
    fit(rails[0], near - RAILS.right[1], near, RAILS.right[1] - RAILS.right[0]); fit(rails[1], far, far + RAILS.right[1], RAILS.left[1] - RAILS.left[0]);
    rollers.forEach((roller) => { roller.position.y = beltMid() * M; roller.scale.y = beltWide(); });
    const outer = far + RAILS.right[1];
    farTable.position.y = ((outer + 4 + 690) / 2) * M; farTable.scale.y = Math.max(0.1, (690 - outer - 4) / (690 - RAILS.left[1] - 4));
    setBelt(travelled); setLaneRanges(laneRanges);
  }
  /** grow 0～1：四道依序從上游往下游鋪滿。 */
  function setLanes(grow) {
    lanes.forEach((lane, index) => {
      const g = Math.min(1, Math.max(0, grow * 2.2 - index * 0.4));
      lane.fill.visible = g > 0.002;
      lane.fill.scale.x = Math.max(0.001, g);
      lane.fill.material.opacity = 0.8 * Math.min(1, g * 3);
    });
  }
  setLanes(0);

  // ---- 收集盒：平常只有外框，第 4 關過了才長出來 ----
  const bins = BINS.map((bin) => {
    const group = new THREE.Group();
    group.position.set(bin.x * M, bin.y * M, 0);
    cell.add(group);
    const half = BIN.size / 2, wall = 5;
    const edges = new THREE.LineSegments(new THREE.EdgesGeometry(new THREE.BoxGeometry(BIN.size * M, BIN.size * M, BIN.height * M)),
      new THREE.LineBasicMaterial({ color: "#7d8795", transparent: true, opacity: 0.55 }));
    edges.position.z = (BIN.height / 2) * M;
    group.add(edges);
    const body = new THREE.Group();
    group.add(body);
    const material = env(bin.product === "tape" ? "#dfae62" : "#8fc4b7");
    const parent = { parent: body };
    box(-half, half, -half, half, 0, 4, material, parent);
    for (const side of [-1, 1]) {
      box(side * half - (side > 0 ? wall : 0), side * half + (side < 0 ? wall : 0), -half, half, 4, BIN.height, material, parent);
      box(-half + wall, half - wall, side * half - (side > 0 ? wall : 0), side * half + (side < 0 ? wall : 0), 4, BIN.height, material, parent);
    }
    return { ...bin, body, edges };
  });
  function setBins(grow) {
    for (const bin of bins) {
      bin.body.visible = grow > 0.01;
      bin.body.scale.z = Math.max(0.01, grow);
      bin.edges.material.opacity = 0.55 * (1 - grow);
    }
  }
  setBins(0);

  // ---- 鏡頭架與三台鏡頭 ----
  const post = env("#aab3bf", { metalness: 0.3, roughness: 0.45 });
  const mid = (BELT.y0 + BELT.y1) / 2;
  const slot = env("#59636f", { roughness: 0.8 }), clamp = env("#3b4552", { roughness: 0.6 });
  const { x: rigX, top } = RIG, main = CAMERAS.main.at;
  // 兩根立柱與橫樑：沖孔角鋼，一片正面、一片側面
  for (const [y, out] of [[RIG.right, -1], [RIG.left, 1]]) {
    box(rigX - 2, rigX + 2, y - 18, y + 18, -40, top, post);
    box(rigX - 34, rigX - 2, y + out * 16 - 2, y + out * 16 + 2, -40, top, post);
    for (let z = 0; z < top - 60; z += 62) {
      box(rigX - 2.6, rigX + 2.6, y - 5, y + 5, z, z + 30, slot, { shadow: false });
      box(rigX - 23, rigX - 13, y + out * 16 - 2.6, y + out * 16 + 2.6, z, z + 30, slot, { shadow: false });
    }
  }
  box(rigX + 2, rigX + 6, RIG.right - 26, RIG.left + 26, top - 36, top, post);
  box(rigX - 32, rigX + 6, RIG.right - 26, RIG.left + 26, top, top + 3, post);
  for (let y = RIG.right + 42; y < RIG.left - 60; y += 62) box(rigX + 1.4, rigX + 6.6, y, y + 30, top - 23, top - 13, slot, { shadow: false });
  // 往上游伸的短臂，吊著主鏡頭
  box(main[0] - 34, rigX + 40, mid - 18, mid + 18, top + 3, top + 6, post);
  box(main[0] - 34, rigX + 40, mid + 15, mid + 18, top + 6, top + 36, post);
  box(main[0] - 10, main[0] + 10, mid - 10, mid + 10, main[2] + 16, top + 3, clamp);
  // 左右鏡頭夾在立柱內側
  for (const id of ["right", "left"]) {
    const [x, y, z] = CAMERAS[id].at, side = id === "right" ? 1 : -1;
    box(x - 20, x - 8, Math.min(y, RIG[id] + side * 18), Math.max(y, RIG[id] + side * 18), z - 6, z + 6, clamp);
    box(rigX - 34, rigX - 2, Math.min(RIG[id] + side * 2, RIG[id] + side * 24), Math.max(RIG[id] + side * 2, RIG[id] + side * 24), z - 18, z + 18, clamp, { radius: 2 });
  }
  const cameras = {};
  for (const [id, spec] of Object.entries(CAMERAS)) {
    const zone = zones[`camera.${id}`];
    const group = new THREE.Group();
    group.position.set(...spec.at.map((value) => value * M));
    // 鏡頭的 −Z 對準看的地方
    const forward = new THREE.Vector3(...spec.look).sub(new THREE.Vector3(...spec.at)).normalize();
    const right = new THREE.Vector3().crossVectors(forward, new THREE.Vector3(...spec.up)).normalize();
    const up = new THREE.Vector3().crossVectors(right, forward);
    group.quaternion.setFromRotationMatrix(new THREE.Matrix4().makeBasis(right, up, forward.clone().negate()));
    const body = new THREE.Mesh(new RoundedBoxGeometry(0.056, 0.038, 0.036, 3, 0.007), zoneMaterial(zone, { color: "#2b3440", roughness: 0.4 }));
    body.position.z = 0.018;
    const barrel = new THREE.Mesh(new THREE.CylinderGeometry(0.013, 0.014, 0.014, 28), zoneMaterial(zone, { color: "#2b3440", roughness: 0.35 }));
    barrel.rotation.x = Math.PI / 2; barrel.position.z = -0.006;
    const glass = new THREE.Mesh(new THREE.CircleGeometry(0.0095, 28), zoneMaterial(zone, { color: "#3aa0ff", roughness: 0.15 }));
    glass.rotation.y = Math.PI; glass.position.z = -0.0135;
    if (id !== "main") body.rotation.z = Math.PI / 2; // 左右鏡頭是直著裝的
    for (const mesh of [body, barrel, glass]) { mesh.castShadow = true; group.add(mesh); }
    cell.add(group);

    // 看得到的範圍：四角光束＋地上的框
    const [x0, x1, y0, y1] = spec.area;
    const corners = [[x0, y0], [x1, y0], [x1, y1], [x0, y1]].map(([x, y]) => new THREE.Vector3(x * M, y * M, 1.4 * M));
    const apex = new THREE.Vector3(...spec.at).multiplyScalar(M);
    const cone = new THREE.BufferGeometry().setFromPoints(corners.flatMap((corner, index) => [apex, corner, corners[(index + 1) % 4]]));
    const ground = new THREE.BufferGeometry().setFromPoints([corners[0], corners[1], corners[2], corners[0], corners[2], corners[3]]);
    const beam = new THREE.Group();
    const cloth = new THREE.Mesh(cone, flat("#4aa3f0", 0.1)), floor = new THREE.Mesh(ground, flat("#4aa3f0", 0.2));
    const line = new THREE.LineLoop(new THREE.BufferGeometry().setFromPoints(corners), new THREE.LineBasicMaterial({ color: "#2a78d6", transparent: true }));
    cloth.renderOrder = 6; floor.renderOrder = 5; line.renderOrder = 7;
    beam.add(cloth, floor, line);
    helper(beam);
    beam.visible = false;
    cell.add(beam);
    cameras[id] = { ...spec, group, zone, setBeam(amount) {
      beam.visible = amount > 0.01;
      cloth.material.opacity = 0.1 * amount; floor.material.opacity = 0.2 * amount; line.material.opacity = 0.9 * amount;
    } };
  }

  // ---- 兩支手臂 ----
  const arms = {};
  for (const [id, spec] of Object.entries(ARMS)) {
    const zone = zones[`arm.${id}`];
    const arm = createArm(geometries, spec.color, (side) => zoneMaterial(zone, { surface: true, vertexColors: true, side }));
    arm.root.position.set(spec.x * M, spec.y * M, 0);
    arm.root.rotation.z = (spec.yaw * Math.PI) / 180;
    cell.add(arm.root);
    // 底座外圈：遠看也分得出左右
    const ring = new THREE.Mesh(new THREE.RingGeometry(0.088, 0.1, 64), zoneMaterial(zone, { color: spec.color, roughness: 0.8 }));
    ring.position.set(spec.x * M, spec.y * M, 0.8 * M);
    ring.receiveShadow = true;
    cell.add(ring);
    arms[id] = { ...arm, ...spec, zone };
  }

  // ---- 吸盤的氣流：藍色往上收＝吸，白色往下散＝吹 ----
  const air = Object.fromEntries(Object.entries(arms).map(([id, arm]) => {
    const cone = new THREE.Mesh(new THREE.CylinderGeometry(0.007, 0.022, 0.03, 28, 1, true).rotateX(-Math.PI / 2).translate(0, 0, 0.017), flat("#2a78d6", 0.5));
    cone.renderOrder = 10;
    cone.visible = false;
    arm.tip.add(helper(cone));
    return [id, cone];
  }));
  function setSuction(id, mode) {
    air[id].visible = mode === "on" || mode === "blow";
    air[id].material.color.set(mode === "blow" ? "#ffffff" : "#2a78d6");
    air[id].scale.set(mode === "blow" ? 1.5 : 1, mode === "blow" ? 1.5 : 1, 1);
  }

  return { setSuction, zones, setEdge, setBelt, setLanes, setLaneRanges, setBins, bins, cameras, arms, box, env };
}

/** 皮帶上的產品。bad：有瑕疵（黑線）。ring 是腳下的判定圈。 */
export function createItem(product, bad) {
  const group = new THREE.Group();
  const add = (geometry, color, [x, y, z], extra) => {
    const mesh = new THREE.Mesh(geometry, new THREE.MeshStandardMaterial({ color, roughness: 0.5, ...extra }));
    mesh.position.set(x, y, z);
    mesh.castShadow = mesh.receiveShadow = true;
    group.add(mesh);
  };
  const height = product === "tape" ? 0.016 : 0.015;
  if (product === "tape") {
    add(new RoundedBoxGeometry(0.095, 0.03, 0.014, 3, 0.006), "#bfe2f5", [0.006, 0, 0.0075]);
    add(new RoundedBoxGeometry(0.026, 0.026, 0.0155, 3, 0.005), "#ffffff", [-0.044, 0, 0.008]);
    add(new THREE.CylinderGeometry(0.0095, 0.0095, 0.0162, 24).rotateX(Math.PI / 2), "#4d9fd0", [0.022, 0, 0.0081]);
  } else {
    add(new RoundedBoxGeometry(0.045, 0.02, 0.014, 3, 0.003), "#ffffff", [0, 0, 0.007]);
    add(new RoundedBoxGeometry(0.027, 0.0208, 0.0148, 3, 0.002), "#49a6a0", [0.0085, 0, 0.0074]);
  }
  if (bad) add(new THREE.BoxGeometry(0.003, 0.018, 0.0006), "#1c1c1c", [product === "tape" ? 0.044 : -0.013, 0, product === "tape" ? 0.0148 : 0.0143]);
  const outer = product === "tape" ? 0.066 : 0.034;
  const ring = new THREE.Mesh(new THREE.RingGeometry(outer - 0.0075, outer, 56), flat(bad ? "#e5484d" : "#3ddc68", 0));
  ring.position.z = 0.0016;
  ring.renderOrder = 4;
  helper(ring);
  group.add(ring);
  return { group, ring, height, product, bad };
}
