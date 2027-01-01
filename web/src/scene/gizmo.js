// 吸盤口旁邊的方向箭頭。可以有一到六支；點得到的範圍比看到的粗一點。
import * as THREE from "three";
import { flat, helper } from "./workcell.js";

const UP = new THREE.Vector3(0, 1, 0);
const TONES = { idle: ["#7d8795", 0.62], pick: ["#2a78d6", 1], bad: ["#d9292f", 1] };

export function createGizmo() {
  const group = new THREE.Group();
  const shaft = new THREE.CylinderGeometry(0.0034, 0.0034, 0.048, 14).translate(0, 0.05, 0);
  const head = new THREE.ConeGeometry(0.0105, 0.025, 20).translate(0, 0.086, 0);
  const grip = new THREE.CylinderGeometry(0.017, 0.017, 0.085, 8).translate(0, 0.063, 0);
  const pool = Array.from({ length: 6 }, () => {
    const one = new THREE.Group();
    const material = flat("#7d8795", 1, { depthTest: false });
    const parts = [new THREE.Mesh(shaft, material), new THREE.Mesh(head, material)];
    parts.forEach((mesh) => { mesh.renderOrder = 20; });
    const handle = new THREE.Mesh(grip, new THREE.MeshBasicMaterial({ transparent: true, opacity: 0, depthWrite: false, depthTest: false }));
    one.add(...parts, handle);
    one.direction = new THREE.Vector3();
    one.paint = (tone) => { material.color.set(TONES[tone][0]); material.opacity = TONES[tone][1]; parts.forEach((mesh) => { mesh.renderOrder = tone === "idle" ? 20 : 21; }); };
    group.add(one);
    return one;
  });
  helper(group);
  let shown = new Map();

  return {
    group,
    /** dirs：[{ key, v: 工作站座標的方向 }]。離鏡頭遠就畫大一點，看起來一樣大。 */
    set({ dirs, pick, tone }, tip, distance) {
      const size = distance / 1.5;
      group.position.copy(tip);
      shown = new Map();
      pool.forEach((one, index) => {
        const spec = dirs[index];
        one.visible = Boolean(spec);
        if (!spec) return;
        one.direction.set(spec.v[0], spec.v[2], -spec.v[1]);
        one.quaternion.setFromUnitVectors(UP, one.direction);
        const on = spec.key === pick;
        one.scale.setScalar(size * (on ? 1.18 : 0.92));
        one.paint(on ? tone || "pick" : "idle");
        shown.set(spec.key, one);
      });
      group.updateMatrixWorld(true);
    },
    labelAt(key, out) {
      const one = shown.get(key);
      return one ? out.copy(one.direction).multiplyScalar(0.123 * one.scale.x).add(group.position) : null;
    },
    hit(ray) {
      const at = ray.intersectObjects([...shown.values()].map((one) => one.children[2]), false)[0];
      return at ? [...shown].find(([, one]) => one.children[2] === at.object)?.[0] || null : null;
    },
  };
}
