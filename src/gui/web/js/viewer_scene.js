import * as THREE from 'three';
import { MToonMaterial, MToonMaterialOutlineWidthMode } from '@pixiv/three-vrm-materials-mtoon';
import { meshRig, prepareRig } from './rig_binding.mjs';
import { checkTextures } from './formats.mjs';

export const EMPTY_IMAGE = 'data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7';

const LOD_PROXY_RE = /(?:_lod[1-9](?:$|_)|characterproxyshadow|proxyshadow)/i;

export function classifyMeshLayer(name, isHelper, isLodProxy) {
  if (isLodProxy) return '低模与代理';
  if (isHelper) return '辅助网格';
  const n = (name || '').toLowerCase();
  if (/(?:hair|bangs|braid|ponytail)/.test(n)) return '头发';
  if (/(?:face|head|eye|brow|mouth|tooth|teeth|mask|ear)/.test(n)) return '头部与面部';
  if (/(?:weapon|gun|sword|blade|cannon|floater|wing|shield|hammer|drone|prop|bag|tail|accessory|acc_|maozi|hat)/.test(n)) return '武器与挂件';
  if (/(?:body|cloth|dress|skirt|coat|jacket|shirt|pants|leg|arm|hand|shoe|boot|sock|glove|torso)/.test(n)) return '身体与服饰';
  return '其他部件';
}

export function isLodProxyMesh(node) {
  const meshName = node.name || '';
  if (LOD_PROXY_RE.test(meshName)) return true;
  const mats = Array.isArray(node.material) ? node.material : (node.material ? [node.material] : []);
  return mats.length > 0 && mats.every(m => LOD_PROXY_RE.test(m?.name || ''));
}

export function countTriangles(geometry) {
  if (!geometry) return 0;
  if (geometry.index) return Math.floor(geometry.index.count / 3);
  const pos = geometry.attributes?.position;
  return pos ? Math.floor(pos.count / 3) : 0;
}

export function releaseObject(object, materials = new Set(), textures = new Set(), retained = null) {
  const geometries = new Set();
  const skeletons = new Set();
  object?.traverse(node => {
    if (node.geometry) geometries.add(node.geometry);
    if (node.skeleton) skeletons.add(node.skeleton);
    if (node.material) {
      for (const mat of Array.isArray(node.material) ? node.material : [node.material]) {
        if (mat && !retained?.has(mat)) materials.add(mat);
      }
    }
  });
  for (const material of materials) {
    for (const value of Object.values(material)) {
      if (value?.isTexture) textures.add(value);
    }
    material.dispose();
  }
  for (const texture of textures) texture.dispose();
  for (const geometry of geometries) geometry.dispose();
  for (const skeleton of skeletons) skeleton.dispose();
}

export function findPrimaryRootBone(model, profile) {
  if (!model) return null;
  const skinnedBones = new Set();
  model.traverse(node => {
    if (node.isSkinnedMesh && node.skeleton?.bones?.length) {
      for (const b of node.skeleton.bones) {
        if (b) skinnedBones.add(b);
      }
    }
  });
  for (const preferred of profile.roots) {
    const found = model.getObjectByName(preferred);
    if (found) return found;
  }
  if (!skinnedBones.size) return null;
  let best = null;
  let bestScore = -1;
  for (const bone of skinnedBones) {
    if (bone.parent && skinnedBones.has(bone.parent)) continue;
    let descendants = 0;
    bone.traverse(() => { descendants++; });
    if (descendants > bestScore) {
      bestScore = descendants;
      best = bone;
    }
  }
  return best;
}

function wrapBoneOffsetGroup(model, bipName) {
  if (!model || !bipName) return null;
  const bipRoot = model.getObjectByName(bipName);
  if (!bipRoot || !bipRoot.parent) return null;
  if (bipRoot.parent.userData?.isRigOffsetGroup) return bipRoot.parent;
  const grp = new THREE.Group();
  grp.name = `__rig_offset_${bipName}__`;
  grp.userData.isRigOffsetGroup = true;
  grp.userData.bipName = bipName;
  const origParent = bipRoot.parent;
  origParent.add(grp);
  grp.add(bipRoot);
  return grp;
}

export function buildMeshCollections(meshItems, model, profile, layerNames) {
  for (const item of meshItems) item.ownerRig = item.bipPrefix = profile.native ? '' : meshRig(item.node, profile.rig);
  const groups = profile.collections?.(meshItems, layerNames) || [];
  const distinctBips = new Set(meshItems.map(m => m.bipPrefix).filter(Boolean));

  if (groups.length > 1 || groups[0]?.kind === 'form') {
    return groups.map(group => {
      const rigGroup = group.bipName ? wrapBoneOffsetGroup(model, group.bipName) : null;
      for (const index of group.indices) {
        meshItems[index].collectionId = group.id;
        meshItems[index].collectionLabel = group.label;
        meshItems[index].ownerRig = group.ownerRig || group.bipName || meshItems[index].bipPrefix;
      }
      return { ...group, rigGroup, moveMode: rigGroup ? 'rig' : 'meshes', userOffset: new THREE.Vector3() };
    });
  }

  // 常规单角色模型
  const mainBip = distinctBips.size === 1 ? [...distinctBips][0] : '';
  const mainRig = mainBip ? wrapBoneOffsetGroup(model, mainBip) : null;
  const mainCol = {
    id: 'col:main',
    label: '主体模型',
    actorCode: '',
    bipName: mainBip,
    rigGroup: mainRig,
    moveMode: mainRig ? 'rig' : 'meshes',
    userOffset: new THREE.Vector3(),
    indices: [],
  };
  for (const item of meshItems) {
    item.collectionId = mainCol.id;
    item.collectionLabel = mainCol.label;
    mainCol.indices.push(item.index);
  }
  return [mainCol];
}

/**
 * 归一化模型根节点的烘焙场景位移与朝向偏转（例如 RemiellePasSeul 自带 T=[-13.74,1.76,14.22] R=[0,-59.17°,0]）：
 * 必须在 bindPreviewMeshes(model) 之后执行！仅平移/旋转外层 alignGroup 容器，绝不修改任何 boneInverses；
 * Three.js AttachedBindMode 在渲染时自动同步 bindMatrixInverse。
 */
export function alignModelInStage(model, alignGroup) {
  if (!model || !alignGroup) return;
  alignGroup.position.set(0, 0, 0);
  alignGroup.quaternion.identity();
  alignGroup.scale.set(1, 1, 1);
  alignGroup.updateMatrixWorld(true);

  // FBXLoader 会展开只有一个顶层组的文件；此时 model 已是根，首个子节点可能只是音效挂点。
  const fbxRoot = model.ID != null ? model : model.children.find(c => c.children?.length || c.isMesh);
  if (!fbxRoot) return;

  const rootPos = new THREE.Vector3();
  const rootQuat = new THREE.Quaternion();
  const rootScale = new THREE.Vector3();
  fbxRoot.matrixWorld.decompose(rootPos, rootQuat, rootScale);
  const euler = new THREE.Euler().setFromQuaternion(rootQuat, 'YXZ');
  const yaw = Number.isFinite(euler.y) ? euler.y : 0;

  if (rootPos.lengthSq() < 1e-4 && Math.abs(yaw) < 0.01) return;

  alignGroup.quaternion.setFromEuler(new THREE.Euler(0, -yaw, 0, 'YXZ'));
  alignGroup.position.set(0, 0, 0);
  alignGroup.updateMatrixWorld(true);

  const afterPos = new THREE.Vector3();
  fbxRoot.getWorldPosition(afterPos);
  alignGroup.position.set(-afterPos.x, -afterPos.y, -afterPos.z);
  alignGroup.updateMatrixWorld(true);
}

function createMToonOutlineMaterial(surfaceMat, outlineWidth, isFace) {
  const mat = new MToonMaterial({
    name: `${surfaceMat.name} (Outline)`,
    map: surfaceMat.map,
    alphaTest: surfaceMat.alphaTest,
  });
  mat.visible = surfaceMat.visible && !surfaceMat.transparent && !/eye|lash|brow/i.test(surfaceMat.name);
  mat.isOutline = true;
  mat.side = THREE.BackSide;
  mat.outlineWidthMode = MToonMaterialOutlineWidthMode.WorldCoordinates;
  mat.outlineWidthFactor = outlineWidth;
  mat.outlineColorFactor = new THREE.Color(isFace ? '#553c40' : '#231e28');
  mat.outlineLightingMixFactor = 0.45;
  mat.transparent = false;
  mat.depthWrite = true;
  mat.update(0);
  return mat;
}

export function encodeCanvasImage(canvas) {
  try {
    const webp = canvas.toDataURL('image/webp', 0.88);
    if (webp && webp.startsWith('data:image/webp;base64,')) return webp;
  } catch { /* fallback to png */ }
  return canvas.toDataURL('image/png');
}

export function createSafeLoadingManager(main, textures = []) {
  const manager = new THREE.LoadingManager();
  const base = main.slice(0, main.lastIndexOf('/') + 1);
  const members = new Map();
  checkTextures(textures);
  for (const { name, url } of textures) {
    if (!url.startsWith(base)) continue;
    members.set(base + name, url);
    members.set(url, url);
  }
  manager.setURLModifier(url => {
    if (url === main || url.startsWith('blob:' + window.location.origin + '/')
        || /^data:image\/(?:png|jpe?g|gif|bmp|webp);base64,/i.test(url)) return url;
    return members.get(url) || EMPTY_IMAGE;
  });
  return manager;
}

/**
 * 等待模型全部贴图异步下载并解码完成，避免渲染或截图时出现纯黑/缺失贴图。
 */
// 解码不阻塞绘制；同一轮补图共享上传预算，避免一帧内把所有图集交给驱动。
export function textureUploader(renderer, current, background = false) {
  let tail = Promise.resolve();
  let deadline = 0;
  let pixels = 0;
  return async texture => {
    // WebView2 隐藏窗口不会调度 HTMLImageElement.decode，onload 后可直接上传。
    if (!document.hidden) await texture.image?.decode?.().catch(() => {});
    if (!current()) return;
    const upload = async () => {
      if (!current()) return;
      const { width, height } = texture.image || {};
      const size = (width || 0) * (height || 0);
      // 驱动提交是异步的。除了主线程耗时，补图时也按像素量分帧，单张大图单独提交。
      if (performance.now() >= deadline || (background && pixels + size > 2048 * 2048)) {
        if (background && !document.hidden) await new Promise(requestAnimationFrame);
        else await new Promise(resolve => setTimeout(resolve, 0));
        deadline = performance.now() + 5;
        pixels = 0;
      }
      if (!current()) return;
      renderer.initTexture(texture);
      pixels += size;
    };
    tail = tail.then(upload, upload);
    return tail;
  };
}

export async function waitModelTexturesReady(model, managerDonePromise, timeoutMs = 6000) {
  const pending = [];
  const textures = new Set();

  model.traverse(node => {
    if (!node.isMesh || !node.material) return;
    const mats = Array.isArray(node.material) ? node.material : [node.material];
    for (const mat of mats) {
      if (!mat) continue;
      for (const tex of [mat.map, mat.emissiveMap, mat.alphaMap]) {
        if (tex && tex.isTexture) textures.add(tex);
      }
    }
  });

  if (managerDonePromise) pending.push(managerDonePromise);

  for (const tex of textures) {
    const img = tex.image;
    if (img && typeof HTMLImageElement !== 'undefined' && img instanceof HTMLImageElement) {
      if (!img.complete || img.naturalWidth === 0) {
        pending.push(new Promise(resolve => {
          const finish = () => resolve();
          img.addEventListener('load', finish, { once: true });
          img.addEventListener('error', finish, { once: true });
        }));
      } else if (!document.hidden && typeof img.decode === 'function') {
        pending.push(img.decode().catch(() => {}));
      }
    }
  }

  if (pending.length > 0) {
    let timer;
    try {
      await Promise.race([
        Promise.all(pending),
        new Promise(resolve => { timer = setTimeout(resolve, timeoutMs); }),
      ]);
    } finally {
      clearTimeout(timer);
    }
  }

  for (const tex of textures) {
    const img = tex.image;
    if (img && typeof HTMLImageElement !== 'undefined' && img instanceof HTMLImageElement && img.complete && img.naturalWidth > 0) {
      tex.colorSpace = THREE.SRGBColorSpace;
      tex.needsUpdate = true;
    }
  }
}

export function collectMeshes(model, profile, materials) {
  const collected = [];
  model.traverse(node => {
    if (node.isLight || node.isCamera) {
      node.visible = false;
      return;
    }
    if (!node.isMesh) return;
    collected.push(node);
  });

  const hasHighDetailBody = !profile.native && collected.some(node => {
    if (profile.isHelper(node, materials) || isLodProxyMesh(node)) return false;
    return /(?:body|cloth|dress|hair|skirt|coat|torso)/i.test(node.name || '');
  });
  return { collected, hasHighDetailBody };
}

export function previewMaterial(profile, node, helper, materials, toon, overlay) {
  const create = source => profile.createMaterial(source, node.name, helper, materials, toon, overlay);
  return Array.isArray(node.material) ? node.material.map(create) : create(node.material);
}

export function bindRig(model, items, profile, materialsOf) {
  const heads = prepareRig(model, items, profile.rig);
  if (profile.bindHead) {
    for (const item of items) profile.bindHead(materialsOf(item.node), heads.get(item.ownerRig));
  }
  return heads;
}

export function checkStage(profile, driven, heads) {
  return profile.checkStage && (driven.size > 0 || (profile.rig?.checkRest && heads.size > 0));
}

export function loadSurfaceMaps(profile, items, materialsOf, textures, cache, current, upload) {
  checkTextures(textures);
  const visible = items.filter(item => item.node.visible).map(item => materialsOf(item.node));
  return profile.loadMaps?.(visible, textures, cache, current, upload);
}

export function attachCloneOverlay(src, mat, suffix, renderOrder = 0) {
  let overlay;
  if (src.isSkinnedMesh && src.skeleton) {
    overlay = new THREE.SkinnedMesh(src.geometry, mat);
    overlay.bind(src.skeleton, src.bindMatrix);
    overlay.bindMode = src.bindMode;
    if (src.bindMatrixInverse && overlay.bindMatrixInverse) {
      overlay.bindMatrixInverse.copy(src.bindMatrixInverse);
    }
    if (src.morphTargetInfluences) overlay.morphTargetInfluences = src.morphTargetInfluences;
  } else {
    overlay = new THREE.Mesh(src.geometry, mat);
  }
  overlay.userData.isOutline = true;
  overlay.name = `${src.name || 'mesh'}${suffix}`;
  overlay.position.copy(src.position);
  overlay.quaternion.copy(src.quaternion);
  overlay.scale.copy(src.scale);
  overlay.frustumCulled = false;
  if (renderOrder) overlay.renderOrder = renderOrder;
  src.parent.add(overlay);
  return overlay;
}

export function attachOutline(item, surface, profile, height) {
  if (!surface || item.isHelper || item.isLodProxy || /eye|lash|brow|sticker/i.test(item.name)) return null;
  const face = /face(?:$|_|[0-9])/i.test(item.name);
  const width = height * (face ? 0.00065 : 0.0014);
  const create = m => (profile.outlineMaterial || createMToonOutlineMaterial)(m, width, face);
  const mat = Array.isArray(surface) ? surface.map(create) : create(surface);
  return attachCloneOverlay(item.node, mat, '__outline');
}
