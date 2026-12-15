import * as THREE from 'three';
import { toonFragment, outlineFragment } from './toon.mjs';

// 第一组没有数字后缀。保留空槽：同一图集上的皮肤、服饰和金属不可互借反光图。
const SUFFIXES = ['', '2', '3', '4', '5'];
const SOCKS = /(?:socks?|stockings?|tights|pantyhose)/i;

function color(values, fallback) {
  if (!(values?.length >= 3)) return new THREE.Color(fallback);
  // HDR 参数的亮度可能大于 1，先分离强度，避免把 3 倍高光按 sRGB 曲线放大到近 13 倍。
  const c = new THREE.Color().fromArray(values);
  const intensity = Math.max(1, c.r, c.g, c.b);
  return c.multiplyScalar(1 / intensity).convertSRGBToLinear().multiplyScalar(intensity);
}

function palette(props, name, fallback) {
  return SUFFIXES.map(s => color(props[name + s] ?? props[name], fallback));
}

function configureCaps(mat, props, fabric) {
  const tints = [];
  const settings = [];
  for (const [index, s] of SUFFIXES.entries()) {
    const name = props['_MatCapTex' + s];
    tints.push(color(props['_MatCapColorTint' + s], 0xffffff).multiplyScalar(props['_MatCapColorBurst' + s] ?? 1));
    settings.push(new THREE.Vector4(
      props['_MatCapAlphaBurst' + s] ?? 1, props['_MatCapBlendMode' + s] ?? 0,
      fabric || SOCKS.test(name || '') ? 1 : 0, 0,
    ));
    if (name && (index === 0 || props._OtherDataTex)) {
      mat.dataMaps.push([name, 'matcap' + s, 'HAS_MATCAP', index]);
    }
  }
  const u = mat.zoneUniforms;
  u.zCapTint = { value: tints };
  u.zCapSettings = { value: settings };
  u.zUseCapMask = { value: props._OtherDataTex2 ? props._UseMatCapMask ?? 1 : 0 };
  u.zCaps = { value: Array(5).fill(null) };
}

export function stylized(options, kind, props) {
  const face = kind === 'face';
  const hair = kind === 'hair';
  const mat = new THREE.MeshToonMaterial(options);
  const uniforms = {
    headOrigin: { value: new THREE.Vector3() },
    headUp: { value: new THREE.Vector3() },
    headFront: { value: new THREE.Vector3() },
    zBaseTint: { value: color(props._Color, 0xffffff) },
    zIds: { value: new THREE.Vector3(props._SkinMatId ?? 5, props._HairMatId ?? 5, props._HairMatId2 ?? 5) },
    zNose: { value: new THREE.Vector2(props._NoseLineHoriDisp ?? 0.92, props._NoseLineLkDnDisp ?? 0.62) },
    zShadow: { value: palette(props, '_ShadowColor', face ? 0xeec4c4 : 0xaca4bf) },
    zShallow: { value: palette(props, '_ShallowColor', face ? 0xffdfda : 0xdbd7e7) },
    zOutline: { value: palette(props, '_OutlineColor', face ? 0xcc7777 : 0xaaaaaf) },
    zEmission: { value: SUFFIXES.map(s => color(props['_EmissionColor' + s], 0)
      .multiplyScalar(props._Emission === 1 ? props._EmissionIntensity ?? 1 : 0)) },
    zSoftness: { value: THREE.MathUtils.clamp(props._AlbedoSmoothness ?? 0.055, 0.025, 0.18) },
    zBump: { value: props._BumpScale ?? 1 },
    zGloss: { value: props._Glossiness ?? 1 },
    specLevel: { value: props._SpecIntensity ?? (kind === 'metal' ? 0.38 : hair ? 0.1 : 0.015) },
    zSpec: { value: palette(props, '_SpecularColor', 0xffffff).map((c, i) =>
      new THREE.Vector4(c.r, c.g, c.b, props['_SpecularRange' + SUFFIXES[i]] ?? 1)) },
    // X/Y/Z 分别表示光照、分区、光泽图已就绪。贴图晚到时不必换程序。
    zReady: { value: new THREE.Vector3() },
    lightData: { value: null },
    surfaceData: { value: null },
    glossData: { value: null },
  };

  if (hair) mat.defines.ZZZ_HAIR = 1;
  if (face) mat.defines.ZZZ_FACE = 1;
  if (kind === 'accessory') mat.defines.ZZZ_ACCESSORY = 1;
  if (hair || face || props._HairMatId < 5 || props._HairMatId2 < 5) mat.headFrame = uniforms;
  mat.outlineWidth = props._OutlineWidth ?? 1;
  mat.zoneUniforms = uniforms;
  mat.dataMaps = [];
  if (options.map) {
    const light = face ? props._FaceMap || props._LightTex : props._LightTex;
    if (light) mat.dataMaps.push([light, 'lightData', 'HAS_LIGHT']);
    if (!face) {
      if (props._OtherDataTex) mat.dataMaps.push([props._OtherDataTex, 'surfaceData', 'HAS_MASK']);
      if (props._OtherDataTex2) mat.dataMaps.push([props._OtherDataTex2, 'glossData', 'HAS_GLOSS']);
      if (props._MatCap !== 0) configureCaps(mat, props, kind === 'stocking');
    }
  }
  for (const [, , define] of mat.dataMaps) mat.defines[define] = 1;
  mat.customProgramCacheKey = () => 'zzz:surface:5';
  mat.onBeforeCompile = shader => {
    Object.assign(shader.uniforms, uniforms);
    const uv = options.map ? 'vMapUv' : 'vec2(0.0)';
    shader.fragmentShader = toonFragment + shader.fragmentShader.replace(
      '#include <opaque_fragment>',
      `outgoingLight = shadeSurface(diffuseColor, normal, -vViewPosition, ${uv});
       #include <opaque_fragment>`,
    );
  };
  return mat;
}

// 描边沿变形后的法线在观察空间扩张，宽度不受 FBX 层级缩放影响。
export function outlineMaterial(surface, width) {
  const u = surface.zoneUniforms;
  if (!u || surface.transparent || !surface.visible || !surface.outlineWidth) {
    return new THREE.MeshBasicMaterial({ visible: false });
  }
  const mat = new THREE.MeshToonMaterial({
    map: surface.map, side: THREE.BackSide, alphaTest: surface.alphaTest,
  });
  if (surface.defines.HAS_MASK) mat.defines.HAS_MASK = 1;
  mat.customProgramCacheKey = () => 'zzz:outline:5';
  mat.onBeforeCompile = shader => {
    shader.uniforms.zWidth = { value: width * surface.outlineWidth };
    shader.uniforms.zOutline = u.zOutline;
    shader.uniforms.surfaceData = u.surfaceData;
    shader.uniforms.zReady = u.zReady;
    shader.vertexShader = 'uniform float zWidth;\n' + shader.vertexShader.replace(
      '#include <project_vertex>',
      `#include <project_vertex>
       mvPosition.xyz -= normalize(transformedNormal) * zWidth;
       gl_Position = projectionMatrix * mvPosition;`,
    );
    const uv = surface.map ? 'vMapUv' : 'vec2(0.0)';
    shader.fragmentShader = outlineFragment + shader.fragmentShader.replace(
      '#include <opaque_fragment>',
      `outgoingLight = outlineColor(diffuseColor.rgb, normal, ${uv});
       #include <opaque_fragment>`,
    );
  };
  return mat;
}
