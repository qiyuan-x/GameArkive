import * as THREE from 'three';
import { loadAtlas, surfaceOptions } from '../../preview_materials.mjs';
import { classifyPart } from './rig.mjs';
import { stylized } from './surfaces.mjs';

export { rig, isHelper } from './rig.mjs';
export { outlineMaterial } from './surfaces.mjs';
export { drawStage, createFloor, placeFloor, fitStage } from './stage.mjs';
export const roots = ['Root_M', 'Main'];
export const checkStage = true;
export const stageColor = '#131932';

const factors = [
  THREE.ZeroFactor, THREE.OneFactor, THREE.DstColorFactor, THREE.SrcColorFactor,
  THREE.OneMinusDstColorFactor, THREE.SrcAlphaFactor, THREE.OneMinusSrcColorFactor,
  THREE.DstAlphaFactor, THREE.OneMinusDstAlphaFactor, THREE.SrcAlphaSaturateFactor,
  THREE.OneMinusSrcAlphaFactor,
];

function blending(source, props, kind) {
  if (props._AlphaClip === 1) return false;
  if (props._SrcBlend != null && props._DstBlend != null) {
    return props._SrcBlend !== 1 || props._DstBlend !== 0;
  }
  if (props._Surface != null || props._UseAlpha != null) return props._Surface === 1 || props._UseAlpha === 1;
  // CharacterBase 常常只保存 _DstBlend=1；底色 A 是效果遮罩，不能当透明度。
  if (/CharacterBase$|CharacterFace$|CharacterHair$/i.test(props.shader)) return false;
  return kind === 'eyeSpecular' || /CharacterTransparent$/i.test(props.shader)
    || /(?:^|_)(?:t|trans|transparent|alpha|glass)(?:_|$)/i.test(source?.name)
    || Boolean(source?.transparent || source?.alphaMap);
}

function eyeShadow(options, props) {
  const rgba = props._EyeShadowColor || [0.68, 0.70, 0.80, 0.76];
  // 共用 Face 网格的子材质和独立眼影都只画一次透明乘色，不用整脸再叠一层。
  const mat = new THREE.MeshBasicMaterial({
    ...options, color: new THREE.Color().fromArray(rgba), opacity: rgba[3] ?? 1,
    transparent: true, depthWrite: false, alphaTest: 0, alphaMap: null,
    blending: THREE.MultiplyBlending, premultipliedAlpha: true,
    polygonOffset: true, polygonOffsetFactor: -1, polygonOffsetUnits: -1,
  });
  mat.onBeforeCompile = shader => {
    shader.fragmentShader = shader.fragmentShader.replace('#include <opaque_fragment>', `
      outgoingLight = mix(vec3(1.0), outgoingLight, diffuseColor.a);
      diffuseColor.a = 1.0;
      #include <opaque_fragment>`);
  };
  return mat;
}

// 按原 submesh 索引单独提交眼影；透明眼球高光与身体的深度写不受影响。
export function overlayMaterials(source, meshName, materials) {
  const isShadow = m => classifyPart(meshName, m?.name, materials?.[m?.name]?.shader) === 'eyeShadow';
  const list = Array.isArray(source) ? source : [source];
  if (!list.some(isShadow)) return null;
  const create = m => isShadow(m) ? createMaterial(m, meshName, false, materials, false)
    : new THREE.MeshBasicMaterial({ visible: false });
  return Array.isArray(source) ? list.map(create) : create(source);
}

export function createMaterial(source, meshName, helper, materials, gameStyle, overlay) {
  const name = source?.name || '';
  const props = materials?.[name] || {};
  const kind = classifyPart(meshName, name, props.shader);
  const blend = helper || blending(source, props, kind);
  const options = surfaceOptions(source, props, {
    aux: helper, blend, hair: kind === 'hair', lash: /lash|brow/i.test(name),
  });
  if (kind === 'eyeShadow') return overlay ? new THREE.MeshBasicMaterial({ visible: false }) : eyeShadow(options, props);
  if (!blend) options.alphaMap = null;
  if (props._AlphaClip === 1) options.alphaTest = props._Cutoff ?? props._AlphaCutoff ?? props._AlphaTestThreshold ?? 0.5;
  if (props._ZWrite != null) options.depthWrite = props._ZWrite !== 0;
  else if (/CharacterBase$/i.test(props.shader)) options.depthWrite = true;
  if (blend && props._SrcBlend != null && props._DstBlend != null) {
    options.blending = THREE.CustomBlending;
    options.blendSrc = factors[props._SrcBlend] ?? THREE.SrcAlphaFactor;
    options.blendDst = factors[props._DstBlend] ?? THREE.OneMinusSrcAlphaFactor;
    options.premultipliedAlpha = props._SrcBlend === 1;
  }
  if (!gameStyle || helper || kind === 'eye' || kind === 'eyeSpecular') return new THREE.MeshBasicMaterial(options);
  const mat = stylized(options, kind, props);
  if (/^glass(?:es)?$/i.test(meshName)) mat.outlineWidth = 0;
  return mat;
}

export function bindHead(materials, head) {
  if (!head) return;
  const inverse = head.matrixWorld.clone().invert();
  const up = new THREE.Vector3(0, 1, 0).transformDirection(inverse);
  const front = new THREE.Vector3(0, 0, 1).transformDirection(inverse);
  for (const mat of Array.isArray(materials) ? materials : [materials]) {
    // 镜像骨架的反射发生在蒙皮内部，WebGL 看不到网格矩阵的负行列式。
    if (mat?.hsr && head.name === 'Head_M_Mirror') mat.defines.HSR_MIRROR = 1;
    if (!mat?.headFrame) continue;
    const u = mat.headFrame;
    mat.onBeforeRender = (_, scene, camera) => {
      const view = camera.matrixWorldInverse;
      u.hUp.value.copy(up).transformDirection(head.matrixWorld).transformDirection(view);
      u.hFront.value.copy(front).transformDirection(head.matrixWorld).transformDirection(view);
      u.hOrigin.value.setFromMatrixPosition(head.matrixWorld).applyMatrix4(view);
    };
  }
}

// 同批按 URL 和采样方式合并，等待整批完成再发布；不把图片缓存在跨模型的全局对象上。
export async function loadMaps(materials, textures, cache, current = () => true, upload = null) {
  const urls = new Map(textures.map(t => [t.name, t.url]));
  const loader = new THREE.TextureLoader();
  const pending = [];
  for (const mat of materials.flat()) {
    for (const channel of mat?.dataMaps || []) {
      const { file, key, color, ramp } = channel;
      const url = urls.get(file);
      if (!url || mat[key]) continue;
      const flipY = ramp || (mat.map?.flipY ?? true);
      const id = [color, ramp, key === 'hCap', flipY, url].join(':');
      if (!cache.has(id)) {
        const task = loadAtlas(loader, url, flipY).then(async tex => {
          tex.colorSpace = color ? THREE.SRGBColorSpace : THREE.NoColorSpace;
          tex.flipY = flipY;
          if (ramp) {
            tex.generateMipmaps = false;
            tex.minFilter = THREE.LinearFilter;
          } else if (key !== 'hCap') {
            tex.wrapS = tex.wrapT = THREE.RepeatWrapping;
          }
          try {
            if (current()) await upload?.(tex);
            if (current()) return tex;
          } catch (err) {
            tex.dispose();
            throw err;
          }
          tex.dispose();
          if (cache.get(id) === task) cache.delete(id);
        }).catch(() => {
          if (cache.get(id) === task) cache.delete(id);
        });
        cache.set(id, task);
      }
      // 同一材质重入时，较慢的一批不能盖掉后到的新 URL。
      channel.pending = cache.get(id);
      pending.push({ mat, channel, task: channel.pending });
    }
  }
  const loaded = await Promise.all(pending.map(p => p.task));
  if (!current()) {
    for (const texture of new Set(loaded)) texture?.dispose();
    return;
  }
  pending.forEach(({ mat, channel, task }, i) => {
    if (channel.pending !== task) return;
    channel.pending = null;
    const { key } = channel;
    if (!loaded[i] || mat[key]) return;
    mat[key] = mat.hsr[key].value = loaded[i];
    mat.hsr[key + 'Ready'].value = true;
  });
}
