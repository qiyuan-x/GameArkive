import * as THREE from 'three';
import { isHelperMesh, surfaceOptions } from '../../preview_materials.mjs';
import { stylized } from './surfaces.mjs';

export { outlineMaterial } from './surfaces.mjs';
export { createSurfacePass } from './fringe.mjs';

export { drawStage } from './stage.mjs';
export { collections } from './model_groups.mjs';
export { showcasePose } from './camera.mjs';
export const roots = ['Bip001'];
export const stageColor = '#101218';
export const checkStage = true;

// Face_Mask 是模板网格；部分武器带 FX/Effect 透明外框网格，名称中含 Mask 的头盔、服饰等非此类。
const HELPER_RE = /hairshadow|eyeshadow|shadowmask|outline|collider|hitbox|(?:^|_)(?:fx|eff)(?:_|$)|(?:^|_)effect$|projection|^(?:mat_)?face_?mask(?:_\d+)?$/i;
const HAIR_PART = /(?:^|[ _])(?:hair|bangs|braid|ponytail)\d*(?:[ _]|$)/i;
const HAIR_ACCESSORY = /hair_?(?:pin|band|clip|tie|ornament|accessory|deco|ring|ribbon)/i;
const ZZZ_EYE = /^MAT_.+_Eye(?:_UI)?$/i;
const BLEND_RE = /(?:^|_)(?:t|trans|transparent|alpha|glass)(?:_|$)/i;

export const isHelper = node => isHelperMesh(node, HELPER_RE);

function partKind(mesh, material) {
  const name = `${mesh} ${material}`;
  if (/eye|iris|pupil|lash|brow|mouth|tooth|teeth/i.test(name)) return 'eye';
  if (/face|blush/i.test(name)) return 'face';
  if (HAIR_ACCESSORY.test(name)) return 'accessory';
  if (HAIR_PART.test(name)) return 'hair';
  if (/(?:^|[ _])(?:socks?|stockings?|tights|pantyhose)(?:[ _]|$)/i.test(name)) return 'stocking';
  if (/weapon|gun|sword|blade|cannon|floater|wing|shield|metal|armor/i.test(name)) return 'metal';
  return 'body';
}

// 显式开关优先于 FBX 猜测和文件名。_T 也可能是写深度的衣片或刘海。
function usesBlending(source, props, hair) {
  if (props._AlphaClip === 1) return false;
  if (props._Surface === 1 || props._UseAlpha === 1) return true;
  if (props._Surface === 0 || props._UseAlpha === 0 || props._DstBlend === 0) return false;
  const hinted = Boolean(source?.transparent || source?.alphaMap);
  if (hair) return props._DstBlend == null ? hinted : props._DstBlend === 10;
  return hinted || BLEND_RE.test(source?.name);
}

export function bindHead(materials, head) {
  const list = Array.isArray(materials) ? materials : [materials];
  if (!head || !list.some(mat => mat?.headFrame)) return;
  const inverse = head.matrixWorld.clone().invert();
  const up = new THREE.Vector3(0, 1, 0).transformDirection(inverse);
  const front = new THREE.Vector3(0, 0, 1).transformDirection(inverse);
  for (const mat of list) {
    if (!mat?.headFrame) continue;
    const { headOrigin, headUp, headFront } = mat.headFrame;
    mat.onBeforeRender = (_, scene, camera) => {
      headOrigin.value.setFromMatrixPosition(head.matrixWorld).applyMatrix4(camera.matrixWorldInverse);
      headUp.value.copy(up).transformDirection(head.matrixWorld).transformDirection(camera.matrixWorldInverse);
      headFront.value.copy(front).transformDirection(head.matrixWorld).transformDirection(camera.matrixWorldInverse);
    };
  }
}

// 分区图保存的是数据。交给浏览器异步解码，不能预乘透明度或改变色域。
async function loadAtlas(loader, url, flipY) {
  // 内嵌图片只能按 img-src 读取，不能走 fetch。
  if (typeof createImageBitmap !== 'function' || /^(data|blob):/i.test(url)) return loader.loadAsync(url);
  const response = await fetch(url);
  if (!response.ok) throw new Error('贴图加载失败');
  const image = await createImageBitmap(await response.blob(), {
    imageOrientation: flipY ? 'flipY' : 'none',
    premultiplyAlpha: 'none', colorSpaceConversion: 'none',
  });
  const texture = new THREE.Texture(image);
  texture.needsUpdate = true;
  texture.addEventListener('dispose', () => image.close());
  return texture;
}

// 只读取当前 FBX 清单中的同名贴图。一个图集只解码一次，切换模型后不回填旧结果。
const readyChannel = { lightData: 'x', surfaceData: 'y', glossData: 'z' };

export async function loadMaps(materials, textures, cache, current = () => true, upload = null) {
  const urls = new Map(textures.map(t => [t.name, t.url]));
  const pending = [];
  const loader = new THREE.TextureLoader();
  for (const group of materials) {
    for (const mat of Array.isArray(group) ? group : [group]) {
      for (const [name, key, , capIndex] of mat?.dataMaps || []) {
        const url = urls.get(name);
        if (!url || mat[key]) continue;
        const isColor = capIndex !== undefined;
        const flipY = isColor || mat.map.flipY;
        const cacheKey = isColor ? 'srgb:' + url : (flipY ? 'flip:' : '') + url;
        if (!cache.has(cacheKey)) {
          cache.set(cacheKey, loadAtlas(loader, url, flipY).then(async tex => {
            tex.colorSpace = isColor ? THREE.SRGBColorSpace : THREE.NoColorSpace;
            if (!isColor) {
              tex.wrapS = mat.map.wrapS;
              tex.wrapT = mat.map.wrapT;
              tex.flipY = mat.map.flipY;
            }
            if (upload && current()) {
              try { await upload(tex); }
              catch (err) { tex.dispose(); throw err; }
            }
            if (current()) return tex;
            tex.dispose();
          }).catch(() => {
            if (current()) cache.delete(cacheKey);
          }));
        }
        pending.push({ mat, key, capIndex, texture: cache.get(cacheKey) });
      }
    }
  }

  // 同批贴图按材质声明的顺序生效。避免分区图未到时全身套用第一组反光，或逐张重编译。
  if (!pending.length) return;
  const loaded = await Promise.all(pending.map(entry => entry.texture));
  if (!current()) {
    for (const texture of new Set(loaded)) texture?.dispose();
    return;
  }
  for (const [i, { mat, key, capIndex }] of pending.entries()) {
    const tex = loaded[i];
    if (!tex || mat[key]) continue;
    mat[key] = tex;
    const u = mat.zoneUniforms;
    if (capIndex !== undefined) {
      u.zCaps.value[capIndex] = tex;
      u.zCapSettings.value[capIndex].w = 1;
    } else {
      u[key].value = tex;
      u.zReady.value[readyChannel[key]] = 1;
    }
  }
}

// 绝区零眼部图集：顶点色 R=1、2 是上眼睑的正片叠底投影带，不是白色眼球表面。
// 主材质裁掉 R=1、2 保留虹膜/高光；阴影叠加材质反向只保留 R=1、2 以 MultiplyBlending 叠加上眼睑阴影。
function eyeMaterial(options) {
  const mat = new THREE.MeshBasicMaterial({ ...options, vertexColors: true, alphaTest: 0.32 });
  mat.isAgentEye = true;
  mat.onBeforeCompile = shader => {
    shader.fragmentShader = shader.fragmentShader.replace('#include <color_fragment>', `
      float layer = vColor.r * (255.0 * 12.92);
      if (layer > 0.5 && layer < 2.5) discard;
    `);
  };
  return mat;
}

function zzzEyeShadowMaterial(source) {
  const name = source?.name || '';
  const map = source?.map || null;
  if (!map || !source?.vertexColors || !ZZZ_EYE.test(name)) {
    return new THREE.MeshBasicMaterial({ visible: false });
  }
  if (map.colorSpace !== THREE.SRGBColorSpace) {
    map.colorSpace = THREE.SRGBColorSpace;
    map.needsUpdate = true;
  }
  const mat = new THREE.MeshBasicMaterial({
    name: `${name}__eyeshadow`,
    map,
    vertexColors: true,
    transparent: true,
    depthWrite: false,
    side: THREE.DoubleSide,
    blending: THREE.MultiplyBlending,
    premultipliedAlpha: true,
    polygonOffset: true,
    polygonOffsetFactor: -1,
    polygonOffsetUnits: -1,
  });
  mat.onBeforeCompile = shader => {
    shader.fragmentShader = shader.fragmentShader.replace('#include <color_fragment>', `
      float layer = vColor.r * (255.0 * 12.92);
      if (layer <= 0.5 || layer >= 2.5) discard;
    `);
  };
  return mat;
}

export function overlayMaterials(source) {
  if (!source) return null;
  const list = Array.isArray(source) ? source : [source];
  if (!list.some(s => s?.map && s?.vertexColors && ZZZ_EYE.test(s?.name || ''))) {
    return null;
  }
  return Array.isArray(source) ? list.map(zzzEyeShadowMaterial) : zzzEyeShadowMaterial(source);
}

export function createMaterial(source, meshName, helper, materials, gameStyle) {
  const name = source?.name || '';
  const props = materials?.[name] || {};
  const kind = partKind(meshName, name);
  const aux = helper || HELPER_RE.test(name);
  const hair = kind === 'hair' && !aux;
  const lash = /lash|brow/i.test(name) || /lash|brow/i.test(meshName);
  const blend = aux || usesBlending(source, props, hair);
  const options = surfaceOptions(source, props, { aux, blend, lash, hair });
  if (!blend && props._AlphaClip !== 1) options.alphaMap = null;
  if (hair || blend && !aux) {
    if (props._ZWrite != null) options.depthWrite = props._ZWrite === 1;
    options.premultipliedAlpha = blend && props._SrcBlend === 1;
  }
  if (options.map && source.vertexColors && ZZZ_EYE.test(name)) return eyeMaterial(options);
  if (!gameStyle || kind === 'eye' || aux) return new THREE.MeshBasicMaterial(options);
  return stylized(options, kind, props);
}
