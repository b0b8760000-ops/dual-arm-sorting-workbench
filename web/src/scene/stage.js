// 3D 舞台：載入模型、視角、灰變彩、示範播放、鏡頭小畫面、3D 上的狀態圓點。
// 只在畫面真的有變化時才重畫；分頁在背景時停止。
import * as THREE from "three";
import { GLTFLoader } from "three/examples/jsm/loaders/GLTFLoader.js";
import { RoomEnvironment } from "three/examples/jsm/environments/RoomEnvironment.js";
import { ARMS, BINS, CAMERAS, VIEWS } from "./layout.js";
import { frameOf } from "./lens.js";
import { clamp01, ease } from "./motion.js";
import { createArm, solveDown } from "./robot.js";
import { createGizmo } from "./gizmo.js";
import { createDemos } from "./demos.js";
import { createLine } from "./line.js";
import { createProps, FOUND_LAYER } from "./props.js";
import { buildWorkcell, helper, HELPER_LAYER } from "./workcell.js";

const M = 0.001;
const BLUE = new THREE.Color("#2a78d6"), RED = new THREE.Color("#e02d33");
const DEVICES = ["camera.main", "camera.left", "camera.right", "arm.right", "arm.left"];
const WAVE_END = 1.9, WAVE_START = -0.3;

export function createStage(container, { modelUrl, onReady, onError, onDemoEnd, onPickArm, onPickDir }) {
  let renderer;
  try {
    renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true, powerPreference: "high-performance" });
  } catch {
    onError?.("webgl");
    return null;
  }
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  renderer.shadowMap.enabled = true;
  renderer.shadowMap.type = THREE.PCFSoftShadowMap;
  renderer.shadowMap.autoUpdate = false;
  container.appendChild(renderer.domElement);

  const scene = new THREE.Scene();
  const pmrem = new THREE.PMREMGenerator(renderer);
  const environment = pmrem.fromScene(new RoomEnvironment(), 0.04).texture;
  scene.environment = environment;
  scene.environmentIntensity = 0.55;
  pmrem.dispose();
  scene.add(new THREE.HemisphereLight("#ffffff", "#a9b4c4", 0.75));
  const sun = new THREE.DirectionalLight("#ffffff", 1.75);
  sun.position.set(0.1, 1.9, 0.95);
  sun.target.position.set(0.74, 0, -0.18);
  sun.castShadow = true;
  sun.shadow.mapSize.set(2048, 2048);
  Object.assign(sun.shadow.camera, { left: -1.05, right: 1.05, top: 0.85, bottom: -0.85, near: 0.6, far: 3.4 });
  sun.shadow.bias = -0.0004;
  sun.shadow.normalBias = 0.0015;
  sun.shadow.radius = 5;
  scene.add(sun, sun.target);
  const floor = new THREE.Mesh(new THREE.PlaneGeometry(6, 6), new THREE.ShadowMaterial({ opacity: 0.2 }));
  floor.rotation.x = -Math.PI / 2;
  floor.position.set(0.74, -0.041, -0.18);
  floor.receiveShadow = true;
  scene.add(floor);

  // 工作站座標（Z 朝上）→ three（Y 朝上）
  const cell = new THREE.Group();
  cell.rotation.x = -Math.PI / 2;
  scene.add(cell);

  const camera = new THREE.PerspectiveCamera(22, 1, 0.05, 30);
  camera.layers.enable(HELPER_LAYER);

  let world = null, demos = null, demo = null, extras = null, disposed = false, reduced = false, raf = 0, last = 0;
  let props = null; // 畫面目前要呈現的狀態
  let width = 1, height = 1;
  let safe = { left: 0, right: 0, top: 0, bottom: 0 };
  let feed = null, unfeed = null; // 運轉資料：每一格問它播到第幾秒
  let pips = {}, dots = {}, labels = {}, marks = {}, pins = {}, big = null; // big：放大看的那一台 { id, element }
  let loupe = null; // 放大鏡 { element, at: [u, v], zoom }
  const orbit = { yaw: 0, pitch: 0, zoom: 1 };
  const eye = { yaw: 0, pitch: 34, target: new THREE.Vector3(), dist: 3, shiftX: 0, shiftY: 0, ready: false };

  // ---- 會慢慢變的數值 ----
  const values = new Map();
  function aim(key, to, rate = 5) {
    const row = values.get(key) || { now: to, to, rate };
    row.to = to; row.rate = rate;
    values.set(key, row);
  }
  const value = (key) => values.get(key)?.now ?? 0;
  function settleValues(dt) {
    let moving = false;
    for (const row of values.values()) {
      if (row.now === row.to) continue;
      row.now = reduced ? row.to : row.now + (row.to - row.now) * (1 - Math.exp(-row.rate * dt));
      if (Math.abs(row.now - row.to) < 0.0015) row.now = row.to; else moving = true;
    }
    return moving;
  }

  // ---- 視角 ----
  const corner = new THREE.Vector3();
  function boxCorners([x0, x1, y0, y1, z0, z1]) {
    const list = [];
    for (const x of [x0, x1]) for (const y of [y0, y1]) for (const z of [z0, z1]) list.push(new THREE.Vector3(x * M, z * M, -y * M));
    return list;
  }
  function eyeBasis(yaw, pitch) {
    const a = THREE.MathUtils.degToRad(yaw), b = THREE.MathUtils.degToRad(pitch);
    const back = new THREE.Vector3(Math.sin(a) * Math.cos(b), Math.sin(b), Math.cos(a) * Math.cos(b));
    const right = new THREE.Vector3(Math.cos(a), 0, -Math.sin(a));
    return { back, right, up: new THREE.Vector3().crossVectors(back, right) };
  }
  /** 找出剛好讓整個範圍都落在「沒被介面蓋住的區域」裡的距離與中心。 */
  function fitView(name) {
    const view = typeof name === "string" ? VIEWS[name] || VIEWS.overview : name;
    const yaw = view.yaw + orbit.yaw, pitch = view.pitch + orbit.pitch;
    const { back, right, up } = eyeBasis(yaw, pitch);
    const corners = boxCorners(view.box);
    const center = corners.reduce((sum, p) => sum.add(p), new THREE.Vector3()).multiplyScalar(1 / corners.length);
    const w = Math.max(200, width - safe.left - safe.right), h = Math.max(140, height - safe.top - safe.bottom);
    const focal = height / 2 / Math.tan(THREE.MathUtils.degToRad(camera.fov / 2)); // px
    let low = 0.3, high = 16, bounds = null;
    const measure = (dist) => {
      let x0 = Infinity, x1 = -Infinity, y0 = Infinity, y1 = -Infinity;
      for (const p of corners) {
        corner.copy(p).sub(center);
        const depth = dist - corner.dot(back);
        if (depth < 0.05) return null;
        const px = (corner.dot(right) / depth) * focal, py = (corner.dot(up) / depth) * focal;
        x0 = Math.min(x0, px); x1 = Math.max(x1, px); y0 = Math.min(y0, py); y1 = Math.max(y1, py);
      }
      return { x0, x1, y0, y1 };
    };
    for (let i = 0; i < 26; i += 1) {
      const half = (low + high) / 2, m = measure(half);
      if (!m || m.x1 - m.x0 > w || m.y1 - m.y0 > h) low = half; else high = half;
    }
    bounds = measure(high);
    // 投影範圍的中心要落在安全區中心
    const wantX = safe.left + w / 2 - width / 2, wantY = height / 2 - (safe.top + h / 2);
    return { yaw, pitch, target: center, dist: high * orbit.zoom,
      shiftX: wantX - (bounds.x0 + bounds.x1) / 2, shiftY: wantY - (bounds.y0 + bounds.y1) / 2 };
  }
  function moveEye(dt) {
    const want = fitView(currentView());
    const k = reduced || !eye.ready ? 1 : 1 - Math.exp(-(dragging ? 18 : 3.6) * dt);
    let rest = 0;
    for (const key of ["yaw", "pitch", "dist", "shiftX", "shiftY"]) {
      const gap = want[key] - eye[key];
      rest = Math.max(rest, Math.abs(gap) * (key === "dist" ? 100 : 1));
      eye[key] += gap * k;
    }
    rest = Math.max(rest, eye.target.distanceTo(want.target) * 1000);
    eye.target.lerp(want.target, k);
    eye.ready = true;
    const { back } = eyeBasis(eye.yaw, eye.pitch);
    camera.position.copy(eye.target).addScaledVector(back, eye.dist);
    camera.lookAt(eye.target);
    camera.setViewOffset(width, height, -eye.shiftX, eye.shiftY, width, height);
    return rest > 0.3;
  }
  const currentView = () => (demo ? demo.view : props?.look || props?.view) || "overview";

  // ---- 手臂姿勢：資料說要去哪就平順地走過去；停下時的角度就是讀到的角度 ----
  const RAD = Math.PI / 180;
  const travel = {};
  function moveArms(dt) {
    let moving = false;
    for (const id of ["right", "left"]) {
      const want = props.arms[id], key = want.to.join();
      const row = travel[id] ||= { key, now: [...want.to], from: null };
      if (row.key !== key) Object.assign(row, { key, from: [...row.now], t: 0, time: (want.ms || 400) / 1000 });
      if (row.from) {
        row.t = reduced ? row.time : row.t + dt;
        const k = ease(clamp01(row.t / row.time));
        row.now = row.from.map((value, index) => value + (want.to[index] - value) * k);
        if (row.t >= row.time) row.from = null; else moving = true;
      }
      world.arms[id].setAngles(row.now.map((value) => value * RAD));
      world.setSuction(id, want.suction);
    }
    return moving;
  }

  // ---- 運轉中：物品與兩臂照後端資料畫 ----
  let onLineNow = false;
  function moveLine() {
    const on = Boolean(props.line && feed?.snap?.run) && (!props.line.run || feed.snap.run.id === props.line.run);
    if (!on) {
      if (onLineNow) { onLineNow = false; world.line.clear(); }
      return null;
    }
    if (!onLineNow) { onLineNow = true; for (const row of values.values()) row.now = row.to; } // 從示範接過來時不要再從灰色變一次
    const held = props.line.hold, { snap } = feed;
    // 不看後端這一刻的時間，看畫面播到哪；hold 是停在某一件被吸盤碰到的那一刻
    const poses = world.line.draw(snap, held ?? feed.playhead());
    for (const id of ["right", "left"]) travel[id] = { key: null, from: null, now: solveDown(poses[id]).map((value) => value / RAD) };
    return held === null && !feed.broken && snap.run.endedAt === null;
  }

  // ---- 方向箭頭、預覽用的半透明手臂 ----
  const gizmo = createGizmo();
  scene.add(gizmo.group);
  const tipAt = new THREE.Vector3();
  function placeGizmo() {
    const spec = demo ? null : props?.gizmo;
    gizmo.group.visible = Boolean(spec);
    if (!spec) return;
    world.arms[spec.arm].tip.getWorldPosition(tipAt);
    gizmo.set(spec, tipAt, eye.dist);
  }
  const ghosts = {};
  function placeGhost() {
    const spec = demo ? null : props?.ghost;
    for (const [id, ghost] of Object.entries(ghosts)) ghost.root.visible = spec?.arm === id;
    if (!spec) return;
    const { x, y, yaw, color } = ARMS[spec.arm];
    const ghost = ghosts[spec.arm] ||= (() => {
      const made = createArm(world.geometries, color, (side) => new THREE.MeshStandardMaterial({ vertexColors: true, side, transparent: true, opacity: 0.42, roughness: 0.7 }));
      made.root.position.set(x * M, y * M, 0);
      made.root.rotation.z = yaw * RAD;
      made.root.traverse((node) => { node.castShadow = node.receiveShadow = false; node.renderOrder = 9; });
      cell.add(helper(made.root));
      return made;
    })();
    ghost.root.visible = true;
    ghost.setAngles(spec.pose.map((value) => value * RAD));
  }

  // ---- 每一格 ----
  function applyLive(dt, now) {
    const pulse = reduced ? 1 : 0.8 + 0.2 * Math.sin(now / 260);
    let pulsing = false;
    for (const key of DEVICES) {
      const mode = props.devices[key] || "off"; // off | busy | on | fail
      const zone = world.zones[key];
      aim(`tint.${key}`, mode === "on" || props.colored ? 1 : 0, 4);
      aim(`mark.${key}`, mode === "fail" ? 1 : mode === "busy" ? 0.75 : 0, 9);
      zone.tint.value = value(`tint.${key}`);
      zone.markColor.value.copy(mode === "fail" ? RED : mode === "busy" ? BLUE : zone.markColor.value);
      zone.mark.value = value(`mark.${key}`) * (mode === "busy" || mode === "fail" ? pulse : 1);
      if (mode === "busy" || (mode === "fail" && !reduced)) pulsing = !reduced;
      if (key.startsWith("camera.")) {
        aim(`beam.${key}`, props.beams?.includes(key) ? 1 : 0, 6);
        world.cameras[key.slice(7)].setBeam(value(`beam.${key}`));
      }
    }
    aim("wave", props.colored ? WAVE_END : WAVE_START, 1.9);
    aim("lanes", props.grown.lanes ? 1 : 0, 3);
    aim("bins", props.grown.bins ? 1 : 0, 4);
    world.setWave(value("wave"));
    world.setLanes(value("lanes"));
    world.setBins(value("bins"));
    const running = moveLine();
    return (running === null ? moveArms(dt) : running && !reduced) || pulsing;
  }

  function startDemoFrame() {
    world.setSuction("right", "off"); world.setSuction("left", "off");
    for (const key of DEVICES) { world.zones[key].mark.value = 0; world.zones[key].tint.value = demo.tint ? 0 : 1; }
    for (const row of Object.values(world.cameras)) row.setBeam(0);
    world.setWave(demo.tint ? WAVE_START : WAVE_END);
    world.setLanes(demo.grown?.lanes ?? 0);
    world.setBins(demo.grown?.bins ?? 0);
  }

  function frame(now) {
    raf = 0;
    if (disposed || document.hidden || !world || !props) return;
    const dt = Math.min(0.05, (now - last) / 1000 || 0.016);
    last = now;
    let moving = false;
    if (demo) {
      startDemoFrame();
      if (reduced) {
        demo.t = demo.still ?? demo.duration;
      } else {
        demo.t += dt;
        moving = true;
      }
      if (demo.t >= demo.duration) {
        demo.t = demo.duration;
        moving = false;
        if (!demo.ended) { demo.ended = true; queueMicrotask(() => onDemoEnd?.(props.demoKey)); }
      } else if (reduced && !demo.ended && demo.duration !== Infinity) {
        demo.ended = true;
        queueMicrotask(() => onDemoEnd?.(props.demoKey));
      }
      demo.update(demo.t);
    } else {
      moving = applyLive(dt, now);
      moving = settleValues(dt) || moving;
    }
    moving = extras.update(dt, reduced, Boolean(demo)) || moving;
    moving = moveEye(dt) || moving;
    placeGizmo();
    placeGhost();
    draw(!moving); // 停下來的那一格三台都更新，不留舊畫面
    if (moving) schedule();
  }
  function schedule() { if (!raf && !disposed) raf = requestAnimationFrame(frame); }

  // ---- 畫面＋鏡頭小畫面（假影像：從 3D 裡同一個位置看過去）----
  const pipCameras = {};
  for (const [id, spec] of Object.entries(CAMERAS)) {
    const [wide, high] = frameOf(id), cam = new THREE.PerspectiveCamera(spec.fov, wide / high, 0.03, 6); // 左右鏡頭直著裝，畫面是直的
    const flip = (p) => new THREE.Vector3(p[0] * M, p[2] * M, -p[1] * M);
    cam.position.copy(flip(spec.at));
    cam.up.copy(new THREE.Vector3(spec.up[0], spec.up[2], -spec.up[1]));
    cam.lookAt(flip(spec.look));
    cam.layers.enable(FOUND_LAYER);
    // 各自畫在小張的圖上，一格只更新一台；主畫面每格只要把圖貼上去
    const target = new THREE.WebGLRenderTarget(wide / 4, high / 4, { samples: 4, type: THREE.HalfFloatType });
    const quad = new THREE.Mesh(new THREE.PlaneGeometry(2, 2), new THREE.MeshBasicMaterial({ map: target.texture, depthTest: false, depthWrite: false, toneMapped: false }));
    const paper = new THREE.Scene();
    paper.add(quad);
    pipCameras[id] = { cam, target, paper, fresh: false, wide, high };
  }
  /** 放大看：同一台鏡頭，另外畫在大張的圖上。 */
  const bigs = [[1280, 720], [720, 1280]].map(([wide, high]) => {
    const target = new THREE.WebGLRenderTarget(wide, high, { samples: 4, type: THREE.HalfFloatType }), paper = new THREE.Scene();
    paper.add(new THREE.Mesh(new THREE.PlaneGeometry(2, 2), new THREE.MeshBasicMaterial({ map: target.texture, depthTest: false, depthWrite: false, toneMapped: false })));
    return { target, paper };
  });
  const bigOf = (id) => bigs[pipCameras[id].high > pipCameras[id].wide ? 1 : 0];
  const flatCamera = new THREE.OrthographicCamera(-1, 1, 1, -1, 0, 1), loupeCamera = new THREE.OrthographicCamera(-1, 1, 1, -1, 0, 1);
  let turn = 0, bigTurn = 0;
  function updatePips(all) {
    if (big?.element && (all || !onLineNow || (bigTurn += 1) % 2)) { // 運轉中的大畫面一秒 30 張就夠
      renderer.setRenderTarget(bigOf(big.id).target);
      renderer.setClearColor("#dfe4ea", 1);
      renderer.render(scene, pipCameras[big.id].cam);
      renderer.setRenderTarget(null);
    }
    const shown = Object.keys(pips).filter((id) => pips[id]);
    if (!shown.length) return;
    turn += 1;
    shown.forEach((id, index) => {
      const pip = pipCameras[id];
      if (!all && pip.fresh && index !== turn % shown.length) return;
      renderer.setRenderTarget(pip.target);
      renderer.setClearColor("#dfe4ea", 1);
      renderer.render(scene, pip.cam);
      pip.fresh = true;
    });
    renderer.setRenderTarget(null);
  }
  function draw(last) {
    renderer.shadowMap.needsUpdate = true;
    updatePips(last);
    renderer.setScissorTest(false);
    renderer.setViewport(0, 0, width, height);
    renderer.setClearColor("#000000", 0);
    renderer.render(scene, camera);
    renderer.shadowMap.needsUpdate = false;
    const origin = container.getBoundingClientRect();
    const paste = (element, paper, lens = flatCamera) => {
      const rect = element.getBoundingClientRect();
      if (rect.width < 8) return;
      const x = rect.left - origin.left, y = height - (rect.bottom - origin.top);
      renderer.setScissorTest(true);
      renderer.setViewport(x, y, rect.width, rect.height);
      renderer.setScissor(x, y, rect.width, rect.height);
      renderer.render(paper, lens);
    };
    for (const [id, element] of Object.entries(pips)) if (element) paste(element, pipCameras[id].paper);
    if (big?.element) paste(big.element, bigOf(big.id).paper);
    if (big?.element && loupe?.element) { // 放大鏡：同一張圖，只看游標附近
      const { wide, high } = pipCameras[big.id], [u, v] = loupe.at, half = 720 / high / loupe.zoom, across = half * (high / wide), x = (u / wide) * 2 - 1, y = 1 - (v / high) * 2;
      Object.assign(loupeCamera, { left: x - across, right: x + across, top: y + half, bottom: y - half });
      loupeCamera.updateProjectionMatrix();
      paste(loupe.element, bigOf(big.id).paper, loupeCamera);
    }
    renderer.setScissorTest(false);
    placeDots();
  }

  const anchor = new THREE.Vector3();
  const anchors = {
    "camera.main": [266, 180, 462], "camera.left": [380, 346, 335], "camera.right": [393, 41, 322],
    "arm.right": [ARMS.right.x, ARMS.right.y, 335], "arm.left": [ARMS.left.x, ARMS.left.y, 335],
  };
  // 展示網的字要標在哪：手臂旁、收集盒上、四道的下游端
  const pinAt = { "arm.right": [610, ARMS.right.y - 30, 0], "arm.left": [1240, ARMS.left.y + 40, 0], lanes: [1500, 180, 0],
    ...Object.fromEntries(BINS.map((bin) => [`bin.${bin.arm}.${bin.product}`, [bin.x, bin.y, 60]])) };
  function placeDots() {
    for (const [key, element] of Object.entries(labels)) {
      if (!element) continue;
      const at = gizmo.group.visible && gizmo.labelAt(key, anchor);
      element.style.visibility = at ? "visible" : "hidden";
      if (!at) continue;
      anchor.project(camera);
      element.style.transform = `translate(${((anchor.x + 1) / 2) * width}px, ${((1 - anchor.y) / 2) * height}px) translate(-50%, -50%)`;
    }
    for (const [key, element] of Object.entries(marks)) {
      if (!element) continue;
      const at = extras?.anchor(key, anchor);
      element.style.visibility = at ? "visible" : "hidden";
      if (!at) continue;
      cell.localToWorld(anchor).project(camera);
      element.style.transform = `translate(${((anchor.x + 1) / 2) * width}px, ${((1 - anchor.y) / 2) * height}px) translate(-50%, -160%)`;
    }
    for (const [key, element] of Object.entries(pins)) {
      if (!element) continue;
      const [x, y, z] = pinAt[key];
      anchor.set(x * M, z * M, -y * M).project(camera);
      element.style.transform = `translate(${((anchor.x + 1) / 2) * width}px, ${((1 - anchor.y) / 2) * height}px)`;
    }
    for (const [key, element] of Object.entries(dots)) {
      if (!element) continue;
      const [x, y, z] = anchors[key];
      anchor.set(x * M, z * M, -y * M).project(camera);
      element.style.transform = `translate(${((anchor.x + 1) / 2) * width}px, ${((1 - anchor.y) / 2) * height}px) translate(-50%, -50%)`;
    }
  }

  // ---- 拖曳轉動、滾輪縮放、點兩下回到原本視角 ----
  let dragging = null;
  const element = renderer.domElement;
  // 點箭頭＝選方向、點手臂＝選手臂；拖空白處＝轉視角
  const ray = new THREE.Raycaster(), pointer = new THREE.Vector2();
  ray.layers.enable(HELPER_LAYER);
  function hit(event) {
    if (!world || demo) return null;
    const rect = element.getBoundingClientRect();
    pointer.set(((event.clientX - rect.left) / rect.width) * 2 - 1, 1 - ((event.clientY - rect.top) / rect.height) * 2);
    ray.setFromCamera(pointer, camera);
    const dir = gizmo.group.visible && props.gizmo?.pickable ? gizmo.hit(ray) : null;
    if (dir) return { dir };
    if (!props.pickArms) return null;
    let best = null;
    for (const id of ["right", "left"]) {
      const at = ray.intersectObject(world.arms[id].root, true)[0];
      if (at && (!best || at.distance < best.distance)) best = { arm: id, distance: at.distance };
    }
    return best;
  }
  const onDown = (event) => {
    if (event.button !== 0) return;
    const target = hit(event);
    if (target?.dir) { onPickDir?.(target.dir); return; }
    dragging = { x: event.clientX, y: event.clientY, far: 0, arm: target?.arm };
    element.setPointerCapture(event.pointerId);
  };
  const onMove = (event) => {
    if (!dragging) { element.style.cursor = hit(event) ? "pointer" : ""; return; }
    const dx = event.clientX - dragging.x, dy = event.clientY - dragging.y;
    dragging.far += Math.abs(dx) + Math.abs(dy);
    if (dragging.far < 4) return;
    orbit.yaw = THREE.MathUtils.clamp(orbit.yaw - dx * 0.25, -75, 75);
    orbit.pitch = THREE.MathUtils.clamp(orbit.pitch + dy * 0.18, -18, 42);
    Object.assign(dragging, { x: event.clientX, y: event.clientY });
    schedule();
  };
  const onUp = () => { if (dragging?.arm && dragging.far < 4) onPickArm?.(dragging.arm); dragging = null; schedule(); };
  const onWheel = (event) => { event.preventDefault(); orbit.zoom = THREE.MathUtils.clamp(orbit.zoom * (1 + event.deltaY * 0.0008), 0.6, 1.4); schedule(); };
  const resetOrbit = () => { orbit.yaw = orbit.pitch = 0; orbit.zoom = 1; schedule(); };
  element.addEventListener("pointerdown", onDown);
  element.addEventListener("pointermove", onMove);
  element.addEventListener("pointerup", onUp);
  element.addEventListener("pointercancel", onUp);
  element.addEventListener("wheel", onWheel, { passive: false });
  element.addEventListener("dblclick", resetOrbit);

  function resize() {
    width = Math.max(1, container.clientWidth);
    height = Math.max(1, container.clientHeight);
    renderer.setSize(width, height, false);
    camera.aspect = width / height;
    camera.updateProjectionMatrix();
    eye.ready = false; // 視窗大小改變時直接對好，不要慢慢飄
    schedule();
  }
  const observer = new ResizeObserver(resize);
  observer.observe(container);
  const onVisible = () => { if (!document.hidden) { last = performance.now(); schedule(); } };
  document.addEventListener("visibilitychange", onVisible);

  new GLTFLoader().loadAsync(modelUrl).then((file) => {
    if (disposed) return;
    const geometries = new Map();
    file.scene.traverse((object) => {
      if (!object.isMesh) return;
      object.geometry.setAttribute("surface", object.geometry.getAttribute("_surface"));
      geometries.set(object.name, object.geometry);
    });
    const built = buildWorkcell(cell, geometries);
    for (const arm of Object.values(built.arms)) arm.pose = (pose) => arm.setAngles(solveDown(pose));
    built.cell = cell;
    built.geometries = geometries;
    built.setWave = (x) => { built.zones.env.wave.value = x; };
    built.line = createLine(cell, built);
    world = built;
    demos = createDemos(world);
    extras = createProps(cell, world);
    if (props) { applyDemo(props.demoKey, props.demoId); applyWork(null, props); }
    onReady?.();
    schedule();
  }).catch((error) => { console.error(error); onError?.("model"); });

  function applyWork(before, next) {
    if (!world) return;
    extras.set(next.work);
    if (before?.work?.watch && !next.work?.watch) world.setBelt(20);
    if (JSON.stringify(before?.edge) !== JSON.stringify(next.edge)) world.setEdge(next.edge);
    if (JSON.stringify(before?.lanes) !== JSON.stringify(next.lanes)) world.setLaneRanges(next.lanes);
  }
  function applyDemo(key, id) {
    if (!world) return;
    if (!id) {
      if (demo) { demos.clear(); world.setBelt(20); }
      demo = null;
      return;
    }
    if (onLineNow || demo) { onLineNow = false; world.line.clear(); }
    demo = { ...demos.build(id), t: 0 };
  }

  return {
    /**
     * next：{ view, look, devices, arms, colored, beams, grown, lanes, work, demoId, demoKey, gizmo, ghost, pickArms, line }
     * look：不用現成視角時給 { box, yaw, pitch }。lanes：量到的四道 { L4: [y0, y1], … }。edge：輸送帶尺寸 { near, far, total }。work：做事時才有的東西，見 props.js。
     * arms：每支 { to（度）, ms, suction }。gizmo：{ arm, dirs: [{ key, v }], pick, tone, pickable }。ghost：{ arm, pose }。
     * line：{ run, hold } 運轉中照 setFeed 的資料畫；run 是哪一次運轉（不給就不管）；hold 是要停在第幾秒（null＝跟著播）。
     * demoKey 改變就從頭播一次。
     */
    set(next) {
      const before = props;
      props = next;
      if (before?.demoKey !== next.demoKey) applyDemo(next.demoKey, next.demoId);
      applyWork(before, next);
      if (before && before.view !== next.view) { orbit.yaw = orbit.pitch = 0; orbit.zoom = 1; }
      last = performance.now();
      schedule();
    },
    setSafe(next) { if (Object.keys(next).some((key) => Math.abs(next[key] - safe[key]) > 1)) { safe = next; schedule(); } },
    setPips(next) { pips = next; schedule(); },
    setBig(next) { big = next; schedule(); },
    setLabels(next) { labels = next; schedule(); },
    setMarks(next) { marks = next; schedule(); },
    setPins(next) { pins = next; schedule(); },
    /** 運轉資料（flow/feed.js）。少動畫時只在收到新資料時重畫。 */
    setFeed(next) { unfeed?.(); feed = next; unfeed = next?.subscribe(schedule); schedule(); },
    setLoupe(next) { loupe = next; schedule(); },
    setDots(next) { dots = next; schedule(); },
    setReduced(next) { reduced = next; schedule(); },
    resetView: resetOrbit,
    dispose() {
      disposed = true;
      unfeed?.();
      cancelAnimationFrame(raf);
      observer.disconnect();
      document.removeEventListener("visibilitychange", onVisible);
      scene.traverse((object) => { object.geometry?.dispose(); if (object.material) [].concat(object.material).forEach((material) => material.dispose()); });
      for (const { target, paper } of Object.values(pipCameras)) { target.dispose(); paper.children[0].geometry.dispose(); paper.children[0].material.dispose(); }
      bigs.forEach(({ target, paper }) => { target.dispose(); paper.children[0].geometry.dispose(); paper.children[0].material.dispose(); });
      environment.dispose();
      renderer.dispose();
      element.remove();
    },
  };
}
