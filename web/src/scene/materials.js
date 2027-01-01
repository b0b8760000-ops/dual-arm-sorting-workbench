// 「灰變彩」與「標記顏色」做在材質裡：同一個 zone 的零件共用一組數值，改一個數字整組一起變。
import * as THREE from "three";

/**
 * zone.tint：0 灰 → 1 彩色；zone.wave：彩色沿皮帶推進到的位置（m），環境用；
 * zone.mark／zone.markColor：蓋上標記色（藍＝進行中、紅＝故障）。
 */
export function createZone({ wave = false } = {}) {
  return { tint: { value: 0 }, wave: { value: wave ? -10 : -1000 }, mark: { value: 0 }, markColor: { value: new THREE.Color("#2a78d6") } };
}

export function zoneMaterial(zone, options = {}) {
  const { surface = false, ...rest } = options;
  const material = new THREE.MeshStandardMaterial({ roughness: 0.6, metalness: 0.04, ...rest });
  material.onBeforeCompile = (shader) => {
    shader.uniforms.uTint = zone.tint;
    shader.uniforms.uWave = zone.wave;
    shader.uniforms.uMark = zone.mark;
    shader.uniforms.uMarkColor = zone.markColor;
    shader.vertexShader = shader.vertexShader
      .replace("#include <common>", `#include <common>\nvarying float vAlong;${surface ? "\nattribute vec2 surface;\nvarying vec2 vSurface;" : ""}`)
      .replace("#include <begin_vertex>", `#include <begin_vertex>\nvAlong = (modelMatrix * vec4(transformed, 1.0)).x;${surface ? "\nvSurface = surface;" : ""}`);
    shader.fragmentShader = shader.fragmentShader
      .replace("#include <common>", `#include <common>\nvarying float vAlong;\nuniform float uTint;\nuniform float uWave;\nuniform float uMark;\nuniform vec3 uMarkColor;${surface ? "\nvarying vec2 vSurface;" : ""}`)
      .replace("#include <color_fragment>", `#include <color_fragment>
        float zoneTint = max(uTint, 1.0 - smoothstep(uWave - 0.22, uWave, vAlong));
        float zoneGray = mix(dot(diffuseColor.rgb, vec3(0.3, 0.59, 0.11)), 0.4, 0.55);
        diffuseColor.rgb = mix(vec3(zoneGray), diffuseColor.rgb, zoneTint);
        diffuseColor.rgb = mix(diffuseColor.rgb, uMarkColor, uMark * 0.72);`);
    if (surface) {
      shader.fragmentShader = shader.fragmentShader
        .replace("#include <roughnessmap_fragment>", "float roughnessFactor = max(0.35, vSurface.x);")
        .replace("#include <metalnessmap_fragment>", "float metalnessFactor = vSurface.y * 0.35;");
    }
  };
  material.customProgramCacheKey = () => `zone-${surface}`;
  return material;
}
