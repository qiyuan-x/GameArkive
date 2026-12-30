import * as THREE from 'three';
import { toonFragment, outlineFragment } from './toon.mjs';

const channels = [
  ['_LightMap', 'hLight'], ['_NormalMap', 'hNormal'],
  ['_DiffuseRampMultiTex', 'hWarm', true, true], ['_DiffuseCoolRampMultiTex', 'hCool', true, true],
  ['_StockRangeTex', 'hStock'], ['_MatCapTex', 'hCap', true], ['_MatCapMaskTex', 'hMask'],
  ['_FaceMap', 'hFace'], ['_FaceExpression', 'hExpression'],
];

function color(rgba, fallback) {
  return rgba?.length >= 3 ? new THREE.Color().fromArray(rgba).convertSRGBToLinear() : new THREE.Color(fallback);
}

function palette(props, metal) {
  // Unity 原始 RGBAHalf：每列一个 ID。PNG 会把大于 1 的指数、强度截断。
  const raw = props._slots?._MaterialValuesPackLUT?.rgbaHalf;
  const lut = props._UseMaterialValuesLUT !== 0 && raw?.length === 256 ? raw : null;
  const row = (y, fallback) => Array.from({ length: 8 }, (_, id) =>
    lut ? new THREE.Vector3().fromArray(lut, (y * 8 + id) * 4) : fallback(id));
  return {
    hSpec: { value: row(0, i => color(props['_SpecularColor' + i] ?? props._SpecularColor, 0xffffff)) },
    hFinish: { value: row(1, i => new THREE.Vector3(
      props['_SpecularShininess' + i] ?? props._SpecularShininess ?? 8,
      props['_SpecularRoughness' + i] ?? props._SpecularRoughness ?? 0.08,
      props['_SpecularIntensity' + i] ?? props._SpecularIntensity ?? (metal ? 1.1 : 0.45),
    )) },
    hOutline: { value: row(2, i => color(props['_OutlineColor' + i] ?? props._OutlineColor, 0x463445)) },
    hRim: { value: row(3, i => color(props['_RimColor' + i], 0xbfc5da)) },
  };
}

export function stylized(options, kind, props) {
  const mat = new THREE.MeshToonMaterial(options);
  const stock = props._slots?._StockRangeTex;
  const metal = kind === 'metal';
  const u = {
    ...palette(props, metal),
    hKey: { value: new THREE.Vector3(-0.48, 0.58, 0.72).normalize() },
    hUp: { value: new THREE.Vector3(0, 1, 0) },
    hFront: { value: new THREE.Vector3(0, 0, 1) },
    hOrigin: { value: new THREE.Vector3() },
    hBase: { value: color(props._Color, 0xffffff) },
    hDark: { value: color(props._DarkColor ?? props._ShadowColor, kind === 'face' ? 0xffdbd6 : 0xc5bcd6) },
    hFaceParams: { value: new THREE.Vector3(props._ShadowThreshold ?? 0.05, props._ShadowFeather ?? 0.02,
      props._ExMapThreshold ?? 0.8) },
    hCheek: { value: color(props._ExCheekColor, 0xffbaba) },
    hShy: { value: color(props._ExShyColor, 0xffc4c4) },
    hEye: { value: color(props._ExEyeColor, 0xc0c3d3) },
    hStockST: { value: new THREE.Vector4(...(stock?.scale || [20, 20]), ...(stock?.offset || [0, 0])) },
    hFabric: { value: color(props._Stockcolor, 0x796575) },
    hFabricDark: { value: color(props._StockDarkcolor, 0x554050) },
    hWeave: { value: new THREE.Vector4(props._Stockthickness ?? 0.55, props._StockDarkWidth ?? 0.4,
      props._StockRoughness ?? 0.6, props._StockSP ?? 0.5) },
    hPower: { value: new THREE.Vector2(props._Stockpower ?? 1.5, props._Stockpower1 ?? 4) },
    hCapTint: { value: color(props._MatCapColor, 0xffffff) },
    hCapStrength: { value: new THREE.Vector2(props._MatCapStrength ?? 1, props._MatCapStrengthInShadow ?? 0.5) },
    hEdge: { value: new THREE.Vector2(props._RimWidth ?? 1, props._Rimintensity ?? 1) },
    hMetal: { value: metal ? 1 : 0 },
  };
  mat.hsr = u;
  mat.dataMaps = [];
  for (const [slot, key, color = false, ramp = false] of channels) {
    u[key] = { value: null };
    u[key + 'Ready'] = { value: false };
    const file = props[slot] || props._slots?.[slot]?.file || (key === 'hMask' && props._MaskTex);
    if (file && options.map) mat.dataMaps.push({ file, key, color, ramp });
  }
  if (kind === 'face') mat.defines.HSR_FACE = 1;
  if (kind === 'hair') mat.defines.HSR_HAIR = 1;
  if (kind === 'face' || kind === 'hair') mat.headFrame = u;
  mat.outlineWidth = THREE.MathUtils.clamp((props._OutlineWidth ?? 0.04) / 0.04, 0, 1.65);
  mat.customProgramCacheKey = () => 'hsr:surface:1';
  mat.onBeforeCompile = shader => {
    Object.assign(shader.uniforms, u);
    const uv = options.map ? 'vMapUv' : 'vec2(0.0)';
    shader.fragmentShader = toonFragment + shader.fragmentShader.replace('#include <opaque_fragment>', `
      outgoingLight = hsrLight(diffuseColor, normal, -vViewPosition, ${uv});
      #include <opaque_fragment>`);
  };
  return mat;
}

export function outlineMaterial(surface, width) {
  if (!surface.hsr || !surface.visible || !surface.depthWrite || !surface.outlineWidth) {
    return new THREE.MeshBasicMaterial({ visible: false });
  }
  const mirror = surface.defines.HSR_MIRROR;
  const mat = new THREE.MeshToonMaterial({
    map: surface.map, side: mirror ? THREE.FrontSide : THREE.BackSide, alphaTest: surface.alphaTest,
  });
  if (surface.defines.HSR_HAIR) mat.defines.HSR_HAIR = 1;
  mat.customProgramCacheKey = () => 'hsr:outline:1';
  mat.onBeforeCompile = shader => {
    const scale = surface.defines.HSR_HAIR ? 0.52 : 0.78;
    Object.assign(shader.uniforms, surface.hsr, { hWidth: { value: width * surface.outlineWidth * scale } });
    shader.vertexShader = 'uniform float hWidth;\n' + shader.vertexShader.replace('#include <project_vertex>', `
      #include <project_vertex>
      vec3 dir = normalize(transformedNormal);
      #ifdef FLIP_SIDED
        dir = -dir;
      #endif
      // 只在屏幕平面扩张，后移壳层，避免薄刘海反面穿过正面。
      mvPosition.xy += dir.xy * hWidth;
      mvPosition.z -= 1.6 * hWidth;
      gl_Position = projectionMatrix * mvPosition;`);
    const uv = surface.map ? 'vMapUv' : 'vec2(0.0)';
    shader.fragmentShader = outlineFragment + shader.fragmentShader.replace('#include <opaque_fragment>', `
      outgoingLight = hOutline[hsrZone(${uv})];
      #include <opaque_fragment>`);
  };
  return mat;
}
