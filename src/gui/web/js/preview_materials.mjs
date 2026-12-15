import * as THREE from 'three';

// 只处理 Three.js 的通用材质属性。材质类别、透明策略和光照由各自的游戏管线决定。
export function isHelperMesh(node, pattern) {
  if (pattern.test(node.name)) return true;
  const mats = Array.isArray(node.material) ? node.material : [node.material];
  return mats.length > 0 && mats.every(m => pattern.test(m?.name));
}

export function surfaceOptions(source, props, { aux, blend, lash, hair }) {
  const name = source?.name || '';
  const map = source?.map || null;
  if (map && map.colorSpace !== THREE.SRGBColorSpace) {
    map.colorSpace = THREE.SRGBColorSpace;
    map.needsUpdate = true;
  }

  const cutout = props._AlphaClip === 1;
  const cull = props._Cull ?? props._CullMode;
  const front = cull === 2 || (cull == null && (lash || (hair && blend)));
  return {
    name, map, alphaMap: source?.alphaMap || null,
    color: map ? 0xffffff : (lash ? 0x36222b : source?.color ?? 0xdde2ec),
    side: front ? THREE.FrontSide : cull === 1 ? THREE.BackSide : THREE.DoubleSide,
    transparent: blend,
    depthWrite: !blend,
    opacity: aux ? 0.22 : source?.opacity ?? 1,
    alphaTest: cutout ? (props._Cutoff ?? 0.5) : (blend || lash ? 0.005 : 0),
  };
}

// 保留 Three 的蒙皮、表情、法线、裁剪和色彩空间处理，只替换光照。
export function toonMaterial(options, lightSource, uniforms) {
  const mat = new THREE.MeshToonMaterial(options);
  mat.customProgramCacheKey = () => lightSource;
  mat.onBeforeCompile = shader => {
    Object.assign(shader.uniforms, uniforms);
    shader.fragmentShader = lightSource + shader.fragmentShader.replace(
      '#include <opaque_fragment>',
      `outgoingLight = gameLight(diffuseColor.rgb, normal, -vViewPosition, ${mat.map ? 'vMapUv' : 'vec2(0.0)'});
       #include <opaque_fragment>`,
    );
  };
  return mat;
}
