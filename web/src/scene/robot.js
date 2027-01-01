// Mirobot 手臂：六軸骨架、輕量模型。算式在 arm/kinematics.js。角度只用來畫圖，不是要送給手臂的指令。
import * as THREE from "three";
import { CUP, JOINTS, solveDown as solve } from "../arm/kinematics.js";

/** 畫圖用：一律照 3D 裡的吸盤長度。 */
export const solveDown = (spot) => solve(spot, CUP);

/** 肩部油壓缸兩端接點（被動零件，只跟著 J2 轉）。 */
const CYLINDER = {
  rear: new THREE.Vector3(-0.04752010852098465, -0.029737329110503197, -0.009050250053405762),
  front: [-0.004221330862492323, -0.022611388936638832, -0.02973760850727558],
  hinge: new THREE.Vector3(0, -1, 0),
};

/** 只有骨架，不需要模型檔（測試也用這個）。 */
export function createSkeleton() {
  const root = new THREE.Group();
  const joints = [];
  let parent = root;
  for (const { xyz, rpy, axis } of JOINTS) {
    const origin = new THREE.Group();
    origin.position.fromArray(xyz);
    origin.quaternion.setFromEuler(new THREE.Euler(...rpy, "ZYX"));
    const motion = new THREE.Group();
    origin.add(motion);
    parent.add(origin);
    joints.push({ motion, axis: new THREE.Vector3(...axis) });
    parent = motion;
  }
  const tip = new THREE.Object3D();
  tip.position.set(0, 0, CUP);
  parent.add(tip);
  return { root, links: [root, ...joints.map((joint) => joint.motion)], tip,
    setAngles(angles) { joints.forEach(({ motion, axis }, index) => motion.quaternion.setFromAxisAngle(axis, angles[index])); } };
}

const PARTS = { base_link: 0, shoulder_fixed: 1, shoulder_upper: 2, link3: 3, link4: 4, link5: 5, tool: 6 };

/** 模型原本的橘色外殼改成這支手臂的代表色，其餘灰色件調亮。 */
function paint(geometry, color, name) {
  const casting = /^(base_link|link\d)$/.test(name); // 鑄件：原檔偏黑，畫面上看不出層次
  const copy = geometry.clone();
  const source = geometry.getAttribute("color");
  const values = new Float32Array(source.count * 3);
  for (let i = 0; i < source.count; i += 1) {
    const r = source.getX(i), g = source.getY(i), b = source.getZ(i);
    const shell = r > 0.5 && r > g * 2 && r > b * 3;
    const dark = Math.max(r, g, b) < 0.15;
    const rgb = shell ? [color.r, color.g, color.b] : casting ? [0.5, 0.54, 0.6] : dark ? [r + 0.03, g + 0.035, b + 0.045] : [r * 1.55, g * 1.5, b * 1.62];
    values.set(rgb.map((value) => Math.min(0.92, value)), i * 3);
  }
  copy.setAttribute("color", new THREE.BufferAttribute(values, 3));
  return copy;
}

/** geometries：arm.glb 裡以零件名稱為鍵的幾何。makeMaterial(side) 由場景提供（灰變彩、標記都在材質裡）。 */
export function createArm(geometries, color, makeMaterial) {
  const skeleton = createSkeleton();
  const tint = new THREE.Color(color);
  const skin = makeMaterial(THREE.FrontSide), shell = makeMaterial(THREE.DoubleSide);
  const add = (name, parent) => {
    if (!geometries.has(name)) throw new Error(`手臂模型缺少零件：${name}`);
    const mesh = new THREE.Mesh(paint(geometries.get(name), tint, name), name === "tool" ? shell : skin);
    mesh.name = name;
    mesh.castShadow = mesh.receiveShadow = true;
    parent.add(mesh);
    return mesh;
  };
  for (const [name, link] of Object.entries(PARTS)) add(name, skeleton.links[link]);
  const link1 = skeleton.links[1];
  const body = add("cylinder_body", link1), rod = add("cylinder_rod", link1);
  const front = new THREE.Object3D();
  front.position.fromArray(CYLINDER.front);
  skeleton.links[2].add(front);

  const target = new THREE.Vector3(), direction = new THREE.Vector3(), cross = new THREE.Vector3(), basis = new THREE.Matrix4();
  const link2Origin = skeleton.links[2].parent;
  function setAngles(angles) {
    skeleton.setAngles(angles);
    // 前接點換到 link1 座標，不必更新整個場景的矩陣
    link2Origin.updateMatrix(); skeleton.links[2].updateMatrix();
    target.copy(front.position).applyMatrix4(skeleton.links[2].matrix).applyMatrix4(link2Origin.matrix);
    direction.copy(target).sub(CYLINDER.rear).normalize();
    cross.crossVectors(direction, CYLINDER.hinge).normalize();
    basis.makeBasis(direction, CYLINDER.hinge, cross);
    body.position.copy(CYLINDER.rear);
    rod.position.copy(target);
    body.quaternion.setFromRotationMatrix(basis);
    rod.quaternion.copy(body.quaternion);
  }
  return { root: skeleton.root, tip: skeleton.tip, setAngles };
}
