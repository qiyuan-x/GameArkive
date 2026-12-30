import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { FBXLoader } from 'three/addons/loaders/FBXLoader.js';
import { MToonMaterial, MToonMaterialOutlineWidthMode } from '@pixiv/three-vrm-materials-mtoon';
import { frameScale, shotNumber } from './camera_math.mjs';
import {
  meshRig, defaultRig, prepareRig, applyRigVisibility, setRigVisibility, syncStowedMeshes, indexRigBindings, overlayTracks,
} from './rig_binding.mjs';
import { decodeMotion } from './preview_motion.mjs';
import { bindPreviewMeshes } from './skin_binding.mjs';
import { rendererFor } from './games/renderers.mjs';

const EMPTY_IMAGE = 'data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7';
const GIZMO_SCALE_FACTOR = 0.07;
const LOD_PROXY_RE = /(?:_lod[1-9](?:$|_)|characterproxyshadow|proxyshadow)/i;
const BACKDROPS = {
  light: { bg: '#edf1f7', gridMain: 0xc5cedd, gridSub: 0xdbe2ec },
  neutral: { bg: '#cfd6e2', gridMain: 0xa4b0c4, gridSub: 0xbcc5d4 },
  dark: { bg: '#141822', gridMain: 0x354057, gridSub: 0x222a3a },
  stage: { bg: '#111524', gridMain: 0x354057, gridSub: 0x222a3a },
};

function createStageBgCanvasTexture(drawStage) {
  if (!drawStage) return null;
  const canvas = document.createElement?.('canvas');
  const ctx = canvas?.getContext?.('2d');
  if (!canvas || !ctx) return null;
  const w = 1024;
  const h = 640;
  canvas.width = w;
  canvas.height = h;

  drawStage(ctx, w, h);

  const tex = new THREE.CanvasTexture(canvas);
  tex.colorSpace = THREE.SRGBColorSpace;
  return tex;
}

function classifyMeshLayer(name, isHelper, isLodProxy) {
  if (isLodProxy) return '低模与代理';
  if (isHelper) return '辅助网格';
  const n = (name || '').toLowerCase();
  if (/(?:hair|bangs|braid|ponytail)/.test(n)) return '头发';
  if (/(?:face|head|eye|brow|mouth|tooth|teeth|mask|ear)/.test(n)) return '头部与面部';
  if (/(?:weapon|gun|sword|blade|cannon|floater|wing|shield|hammer|drone|prop|bag|tail|accessory|acc_|maozi|hat)/.test(n)) return '武器与挂件';
  if (/(?:body|cloth|dress|skirt|coat|jacket|shirt|pants|leg|arm|hand|shoe|boot|sock|glove|torso)/.test(n)) return '身体与服饰';
  return '其他部件';
}

function isLodProxyMesh(node) {
  const meshName = node.name || '';
  if (LOD_PROXY_RE.test(meshName)) return true;
  const mats = Array.isArray(node.material) ? node.material : (node.material ? [node.material] : []);
  return mats.length > 0 && mats.every(m => LOD_PROXY_RE.test(m?.name || ''));
}

function countTriangles(geometry) {
  if (!geometry) return 0;
  if (geometry.index) return Math.floor(geometry.index.count / 3);
  const pos = geometry.attributes?.position;
  return pos ? Math.floor(pos.count / 3) : 0;
}

function releaseObject(object) {
  const geometries = new Set();
  const skeletons = new Set();
  const materials = new Set();
  const textures = new Set();
  object?.traverse(node => {
    if (node.geometry) geometries.add(node.geometry);
    if (node.skeleton) skeletons.add(node.skeleton);
    if (node.material) {
      for (const mat of Array.isArray(node.material) ? node.material : [node.material]) {
        materials.add(mat);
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

/**
 * Unity 的 SkinnedMeshRenderer 会将负值 BlendShape 权重钳位为 0（用于成对反向通道，如 Mth_L_In=+63 / Mth_L_Out=-63）；
 * Three.js FBXLoader 默认不钳位负值，会导致反向通道叠加变形、五官挤成一团。此处还原 Unity 语义将权重限制在 [0, 1]。
 */
function sanitizeMorphTracks(clip) {
  if (!clip?.tracks?.length) return clip;
  for (const track of clip.tracks) {
    if (!track?.name?.includes('.morphTargetInfluences[') || !track.values) continue;
    const vals = track.values;
    for (let i = 0; i < vals.length; i++) {
      if (vals[i] < 0) vals[i] = 0;
      else if (vals[i] > 1) vals[i] = 1;
    }
  }
  return clip;
}

function isAncestorNode(candidate, descendant) {
  let cur = descendant;
  while (cur) {
    if (cur === candidate) return true;
    cur = cur.parent;
  }
  return false;
}

function findPrimaryRootBone(model, profile) {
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

function buildMeshCollections(meshItems, model, profile, layerNames) {
  for (const item of meshItems) item.ownerRig = item.bipPrefix = meshRig(item.node, profile.rig);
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

const MAX_UNDO_STEPS = 50;
// 没有单独配置的新角色，按可见头部的中心和朝向取景。长度单位为模型高度，角度为度。
// 只插值相机，不重新采样运动中的头和眼睛。按动作时间计算，暂停和拖动时结果相同。
function orbitShot(start, end, t) {
  const a = new THREE.Spherical().setFromVector3(start.position.clone().sub(start.target));
  const b = new THREE.Spherical().setFromVector3(end.position.clone().sub(end.target));
  const turn = Math.atan2(Math.sin(b.theta - a.theta), Math.cos(b.theta - a.theta));
  const target = start.target.clone().lerp(end.target, t);
  const position = new THREE.Vector3().setFromSphericalCoords(
    THREE.MathUtils.lerp(a.radius, b.radius, t), THREE.MathUtils.lerp(a.phi, b.phi, t), a.theta + turn * t,
  ).add(target);
  return {
    target, position, fov: THREE.MathUtils.lerp(start.fov, end.fov, t),
    roll: THREE.MathUtils.lerp(start.roll || 0, end.roll || 0, t),
  };
}

/**
 * 归一化模型根节点的烘焙场景位移与朝向偏转（例如 RemiellePasSeul 自带 T=[-13.74,1.76,14.22] R=[0,-59.17°,0]）：
 * 必须在 bindPreviewMeshes(model) 之后执行！仅平移/旋转外层 alignGroup 容器，绝不修改任何 boneInverses；
 * Three.js AttachedBindMode 在渲染时自动同步 bindMatrixInverse。
 */
function alignModelInStage(model, alignGroup) {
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

class SimpleSkeletonHelper extends THREE.Group {
  constructor(model) {
    super();
    this.name = '__simple_skeleton__';
    this.skinned = [];
    this.pairs = [];
    this.bones = [];
    this._p0 = new THREE.Vector3();
    this._p1 = new THREE.Vector3();

    const boneSet = new Set();
    model.traverse(node => {
      if (node.isSkinnedMesh && !node.userData.isOutline) this.skinned.push(node);
      if (node.isSkinnedMesh && node.skeleton?.bones?.length) {
        for (const b of node.skeleton.bones) {
          if (b) boneSet.add(b);
        }
      } else if (node.isBone) {
        boneSet.add(node);
      }
    });

    this.bones = [...boneSet];
    for (const b of this.bones) {
      if (b.parent && boneSet.has(b.parent)) {
        this.pairs.push([b.parent, b]);
      }
    }

    this.lineGeo = new THREE.BufferGeometry();
    this.linePos = new Float32Array(Math.max(1, this.pairs.length) * 6);
    this.lineGeo.setAttribute('position', new THREE.BufferAttribute(this.linePos, 3));
    this.lineMat = new THREE.LineBasicMaterial({
      color: '#5ad2ff',
      transparent: true,
      opacity: 0.85,
      depthTest: false,
      depthWrite: false,
    });
    this.lines = new THREE.LineSegments(this.lineGeo, this.lineMat);
    this.lines.renderOrder = 500;
    this.lines.frustumCulled = false;

    this.jointGeo = new THREE.BufferGeometry();
    this.jointPos = new Float32Array(Math.max(1, this.bones.length) * 3);
    this.jointGeo.setAttribute('position', new THREE.BufferAttribute(this.jointPos, 3));
    this.jointMat = new THREE.PointsMaterial({
      color: '#ffd166',
      size: 4,
      sizeAttenuation: false,
      transparent: true,
      opacity: 0.95,
      depthTest: false,
      depthWrite: false,
    });
    this.joints = new THREE.Points(this.jointGeo, this.jointMat);
    this.joints.renderOrder = 501;
    this.joints.frustumCulled = false;

    this.add(this.lines, this.joints);
    this.update();
  }

  update() {
    const active = new Set();
    for (const mesh of this.skinned) {
      if (!mesh.visible) continue;
      for (const bone of mesh.skeleton?.bones || []) {
        for (let b = bone; b && !active.has(b); b = b.parent) active.add(b);
      }
    }
    let li = 0;
    for (const [parent, child] of this.pairs) {
      if (this.skinned.length && !active.has(child)) continue;
      parent.getWorldPosition(this._p0);
      child.getWorldPosition(this._p1);
      this.linePos[li++] = this._p0.x;
      this.linePos[li++] = this._p0.y;
      this.linePos[li++] = this._p0.z;
      this.linePos[li++] = this._p1.x;
      this.linePos[li++] = this._p1.y;
      this.linePos[li++] = this._p1.z;
    }
    this.lineGeo.setDrawRange(0, li / 3);
    this.lineGeo.attributes.position.needsUpdate = true;

    let ji = 0;
    for (const b of this.bones) {
      if (this.skinned.length && !active.has(b)) continue;
      b.getWorldPosition(this._p0);
      this.jointPos[ji++] = this._p0.x;
      this.jointPos[ji++] = this._p0.y;
      this.jointPos[ji++] = this._p0.z;
    }
    this.jointGeo.setDrawRange(0, ji / 3);
    this.jointGeo.attributes.position.needsUpdate = true;
  }

  dispose() {
    this.lineGeo.dispose();
    this.lineMat.dispose();
    this.jointGeo.dispose();
    this.jointMat.dispose();
  }
}

function createTransformGizmo() {
  const root = new THREE.Group();
  root.name = '__transform_gizmo__';
  root.visible = false;
  root.renderOrder = 999;

  // Blender Z-up 轴向色彩与方向：X=红(右 +X), Y=绿(后 -Z_three / 前为 -Y), Z=蓝(上 +Y_three)
  const axes = [
    { axis: 'x', dir: new THREE.Vector3(1, 0, 0), color: 0xff5a5f, rot: [0, 0, -Math.PI / 2], ringRot: [0, Math.PI / 2, 0] },
    { axis: 'y', dir: new THREE.Vector3(0, 0, -1), color: 0x2ecc71, rot: [-Math.PI / 2, 0, 0], ringRot: [0, 0, 0] },
    { axis: 'z', dir: new THREE.Vector3(0, 1, 0), color: 0x4d8dff, rot: [0, 0, 0], ringRot: [Math.PI / 2, 0, 0] },
  ];

  // 1) Translate Handles
  const translateGroup = new THREE.Group();
  const translateHits = [];
  for (const cfg of axes) {
    const grp = new THREE.Group();
    grp.rotation.set(...cfg.rot);
    const visMat = new THREE.MeshBasicMaterial({ color: cfg.color, depthTest: false, depthWrite: false, transparent: true, opacity: 0.94 });
    const shaft = new THREE.Mesh(new THREE.CylinderGeometry(0.016, 0.016, 0.78, 12), visMat);
    shaft.position.y = 0.39;
    shaft.renderOrder = 999;
    const tip = new THREE.Mesh(new THREE.ConeGeometry(0.058, 0.22, 16), visMat);
    tip.position.y = 0.88;
    tip.renderOrder = 999;
    const hit = new THREE.Mesh(new THREE.CylinderGeometry(0.085, 0.085, 1.05, 8), new THREE.MeshBasicMaterial({ visible: false }));
    hit.position.y = 0.52;
    hit.userData = { gizmoAxis: cfg.axis, gizmoDir: cfg.dir.clone(), gizmoMode: 'translate' };
    translateHits.push(hit);
    grp.add(shaft, tip, hit);
    translateGroup.add(grp);
  }
  const planes = [
    { axis: 'xy', normal: new THREE.Vector3(0, 1, 0), pos: [0.26, 0, -0.26], rot: [-Math.PI / 2, 0, 0], color: 0x4d8dff },
    { axis: 'xz', normal: new THREE.Vector3(0, 0, -1), pos: [0.26, 0.26, 0], rot: [0, 0, 0], color: 0x2ecc71 },
    { axis: 'yz', normal: new THREE.Vector3(1, 0, 0), pos: [0, 0.26, -0.26], rot: [0, Math.PI / 2, 0], color: 0xff5a5f },
  ];
  for (const p of planes) {
    const sq = new THREE.Mesh(
      new THREE.PlaneGeometry(0.22, 0.22),
      new THREE.MeshBasicMaterial({ color: p.color, depthTest: false, depthWrite: false, transparent: true, opacity: 0.30, side: THREE.DoubleSide }),
    );
    sq.position.set(...p.pos);
    sq.rotation.set(...p.rot);
    sq.renderOrder = 998;
    sq.userData = { gizmoAxis: p.axis, gizmoNormal: p.normal.clone(), gizmoMode: 'translate' };
    translateHits.push(sq);
    translateGroup.add(sq);
  }
  const tCenter = new THREE.Mesh(
    new THREE.SphereGeometry(0.072, 16, 16),
    new THREE.MeshBasicMaterial({ color: 0xffffff, depthTest: false, depthWrite: false, transparent: true, opacity: 0.95 }),
  );
  tCenter.renderOrder = 1000;
  tCenter.userData = { gizmoAxis: 'free', gizmoMode: 'translate' };
  translateHits.push(tCenter);
  translateGroup.add(tCenter);

  // 2) Rotate Handles
  const rotateGroup = new THREE.Group();
  rotateGroup.visible = false;
  const rotateHits = [];
  for (const cfg of axes) {
    const visRing = new THREE.Mesh(
      new THREE.TorusGeometry(0.84, 0.02, 10, 48),
      new THREE.MeshBasicMaterial({ color: cfg.color, depthTest: false, depthWrite: false, transparent: true, opacity: 0.92 }),
    );
    visRing.rotation.set(...cfg.ringRot);
    visRing.renderOrder = 999;
    const hitRing = new THREE.Mesh(
      new THREE.TorusGeometry(0.84, 0.085, 8, 32),
      new THREE.MeshBasicMaterial({ visible: false }),
    );
    hitRing.rotation.set(...cfg.ringRot);
    hitRing.userData = { gizmoAxis: cfg.axis, gizmoDir: cfg.dir.clone(), gizmoMode: 'rotate' };
    rotateHits.push(hitRing);
    rotateGroup.add(visRing, hitRing);
  }
  const rCenter = new THREE.Mesh(
    new THREE.SphereGeometry(0.08, 16, 16),
    new THREE.MeshBasicMaterial({ color: 0xffffff, depthTest: false, depthWrite: false, transparent: true, opacity: 0.88 }),
  );
  rCenter.renderOrder = 1000;
  rCenter.userData = { gizmoAxis: 'free', gizmoMode: 'rotate' };
  rotateHits.push(rCenter);
  rotateGroup.add(rCenter);

  // 3) Scale Handles
  const scaleGroup = new THREE.Group();
  scaleGroup.visible = false;
  const scaleHits = [];
  for (const cfg of axes) {
    const grp = new THREE.Group();
    grp.rotation.set(...cfg.rot);
    const visMat = new THREE.MeshBasicMaterial({ color: cfg.color, depthTest: false, depthWrite: false, transparent: true, opacity: 0.94 });
    const shaft = new THREE.Mesh(new THREE.CylinderGeometry(0.016, 0.016, 0.78, 12), visMat);
    shaft.position.y = 0.39;
    shaft.renderOrder = 999;
    const cube = new THREE.Mesh(new THREE.BoxGeometry(0.11, 0.11, 0.11), visMat);
    cube.position.y = 0.83;
    cube.renderOrder = 999;
    const hit = new THREE.Mesh(new THREE.CylinderGeometry(0.085, 0.085, 1.0, 8), new THREE.MeshBasicMaterial({ visible: false }));
    hit.position.y = 0.5;
    hit.userData = { gizmoAxis: cfg.axis, gizmoDir: cfg.dir.clone(), gizmoMode: 'scale' };
    scaleHits.push(hit);
    grp.add(shaft, cube, hit);
    scaleGroup.add(grp);
  }
  const sCenter = new THREE.Mesh(
    new THREE.BoxGeometry(0.13, 0.13, 0.13),
    new THREE.MeshBasicMaterial({ color: 0xffffff, depthTest: false, depthWrite: false, transparent: true, opacity: 0.95 }),
  );
  sCenter.renderOrder = 1000;
  sCenter.userData = { gizmoAxis: 'free', gizmoMode: 'scale' };
  scaleHits.push(sCenter);
  scaleGroup.add(sCenter);

  root.add(translateGroup, rotateGroup, scaleGroup);
  root.userData = {
    groups: { translate: translateGroup, rotate: rotateGroup, scale: scaleGroup },
    hits: { translate: translateHits, rotate: rotateHits, scale: scaleHits },
  };
  return root;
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

function createSelectionOutlineMaterial(outlineWidth) {
  const mat = new MToonMaterial({
    name: '__selection_outline__',
    color: new THREE.Color('#ff9d2e'),
    shadeColorFactor: new THREE.Color('#ff9d2e'),
    side: THREE.BackSide,
    transparent: false,
    depthWrite: true,
  });
  mat.isOutline = true;
  mat.outlineWidthMode = MToonMaterialOutlineWidthMode.WorldCoordinates;
  mat.outlineWidthFactor = outlineWidth;
  mat.outlineColorFactor = new THREE.Color('#ff9d2e');
  mat.outlineLightingMixFactor = 0.0;
  mat.ignoreVertexColor = true;
  mat.update(0);
  return mat;
}

function computeBodyBounds(model) {
  model.updateMatrixWorld(true);
  const visibleMeshes = [];
  model.traverse(node => {
    if (node.isMesh && !node.userData?.isOutline && node.geometry && node.visible) {
      visibleMeshes.push(node);
    }
  });
  const preferred = visibleMeshes.filter(node => /(?:^|[ _])(?:body|face|hair|head)(?:[ _0-9]|$)|^body/i.test(node.name));
  const bodyOnly = visibleMeshes.filter(node => !/(?:weapon|floater|cannon|sticker|^fx|^eff_|wing)/i.test(node.name));
  const targetList = preferred.length ? preferred : (bodyOnly.length ? bodyOnly : visibleMeshes);

  const box = new THREE.Box3();
  for (const item of targetList) box.expandByObject(item, Boolean(item.isSkinnedMesh));
  if (box.isEmpty() || !Number.isFinite(box.min.x + box.max.x)) {
    box.setFromCenterAndSize(new THREE.Vector3(0, 1, 0), new THREE.Vector3(1, 2, 1));
  }
  return { box, count: visibleMeshes.length };
}

function computeFaceTarget(model, bodyBox, heads, strategy = defaultRig) {
  model.updateMatrixWorld(true);
  const faceMeshes = [];
  model.traverse(node => {
    if (!node.isMesh || node.userData?.isOutline || !node.visible || !node.geometry) return;
    const n = (node.name || '').toLowerCase();
    if (/(?:face)(?:$|_|[0-9])/.test(n) && !/(?:shadow|lod|weapon|proxy)/.test(n)) {
      faceMeshes.push(node);
    }
  });

  if (faceMeshes.length) {
    const fbox = new THREE.Box3();
    for (const m of faceMeshes) fbox.expandByObject(m, Boolean(m.isSkinnedMesh));
    if (!fbox.isEmpty() && Number.isFinite(fbox.min.y + fbox.max.y)) {
      const center = fbox.getCenter(new THREE.Vector3());
      const size = fbox.getSize(new THREE.Vector3());
      const span = Math.max(size.y, size.x, 0.16);
      return { center, dist: Math.max(span * 2.55, 0.36) };
    }
  }

  const headBone = strategy.findAnyHead?.(model) || heads.values().next().value;
  if (headBone) {
    const pos = new THREE.Vector3();
    headBone.getWorldPosition(pos);
    const bodyHeight = bodyBox.getSize(new THREE.Vector3()).y || 1.6;
    pos.y += bodyHeight * 0.035;
    return { center: pos, dist: Math.max(bodyHeight * 0.32, 0.38) };
  }

  const bCenter = bodyBox.getCenter(new THREE.Vector3());
  const bSize = bodyBox.getSize(new THREE.Vector3());
  return {
    center: new THREE.Vector3(bCenter.x, bodyBox.min.y + bSize.y * 0.84, bCenter.z),
    dist: Math.max(bSize.y * 0.36, 0.38),
  };
}

/**
 * 计算完整全身构图：默认采用 3/4 微侧面视角（约 28° 偏角），展示更自然的站姿轮廓。
 */
function computePortraitShot(model, aspect, angleMode = 'side34') {
  const { box } = computeBodyBounds(model);
  const center = box.getCenter(new THREE.Vector3());
  const size = box.getSize(new THREE.Vector3());
  const fovRad = THREE.MathUtils.degToRad(28);

  const target = center.clone();
  const frameHeight = Math.max(size.y, 0.25) * 1.15;
  const frameWidth = Math.max(size.x, size.z, 0.25) * 1.24;

  const distByH = (frameHeight * 0.5) / Math.tan(fovRad * 0.5);
  const distByW = (frameWidth * 0.5) / (Math.tan(fovRad * 0.5) * Math.max(aspect, 0.5));
  const dist = Math.max(distByH, distByW, size.z * 1.25, 0.4);

  // 封面摄像机位于角色左侧 3/4 视角
  const yaw = angleMode === 'front' ? 0 : THREE.MathUtils.degToRad(-28);
  return {
    target,
    position: new THREE.Vector3(
      target.x + Math.sin(yaw) * dist,
      target.y + size.y * 0.02,
      target.z + Math.cos(yaw) * dist,
    ),
    near: Math.max(0.005, dist * 0.01),
    far: Math.max(500, dist * 30),
  };
}

function encodeCanvasImage(canvas) {
  try {
    const webp = canvas.toDataURL('image/webp', 0.88);
    if (webp && webp.startsWith('data:image/webp;base64,')) return webp;
  } catch { /* fallback to png */ }
  return canvas.toDataURL('image/png');
}

function createSafeLoadingManager() {
  const manager = new THREE.LoadingManager();
  manager.setURLModifier(url => {
    if (/^(blob:|data:)/.test(url)) return url;
    const resolved = new URL(url, window.location.href);
    return resolved.origin === window.location.origin ? resolved.href : EMPTY_IMAGE;
  });
  return manager;
}

/**
 * 等待模型全部贴图异步下载并解码完成，避免渲染或截图时出现纯黑/缺失贴图。
 */
// 解码不阻塞绘制；同一轮补图共享上传预算，避免一帧内把所有图集交给驱动。
function textureUploader(renderer, current, background = false) {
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

async function waitModelTexturesReady(model, managerDonePromise, timeoutMs = 6000) {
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
    await Promise.race([
      Promise.all(pending),
      new Promise(resolve => setTimeout(resolve, timeoutMs)),
    ]);
  }

  for (const tex of textures) {
    const img = tex.image;
    if (img && typeof HTMLImageElement !== 'undefined' && img instanceof HTMLImageElement && img.complete && img.naturalWidth > 0) {
      tex.colorSpace = THREE.SRGBColorSpace;
      tex.needsUpdate = true;
    }
  }
}

function collectMeshes(model, profile, materials) {
  const collected = [];
  model.traverse(node => {
    if (node.isLight || node.isCamera) {
      node.visible = false;
      return;
    }
    if (!node.isMesh) return;
    collected.push(node);
  });

  const hasHighDetailBody = collected.some(node => {
    if (profile.isHelper(node, materials) || isLodProxyMesh(node)) return false;
    return /(?:body|cloth|dress|hair|skirt|coat|torso)/i.test(node.name || '');
  });
  return { collected, hasHighDetailBody };
}

function previewMaterial(profile, node, helper, materials, toon, overlay) {
  const create = source => profile.createMaterial(source, node.name, helper, materials, toon, overlay);
  return Array.isArray(node.material) ? node.material.map(create) : create(node.material);
}

function bindRig(model, items, profile, materialsOf) {
  const heads = prepareRig(model, items, profile.rig);
  if (profile.bindHead) {
    for (const item of items) profile.bindHead(materialsOf(item.node), heads.get(item.ownerRig));
  }
  return heads;
}

function checkStage(profile, driven, heads) {
  return profile.checkStage && (driven.size > 0 || (profile.rig?.checkRest && heads.size > 0));
}

function loadSurfaceMaps(profile, items, materialsOf, textures, cache, current, upload) {
  const visible = items.filter(item => item.node.visible).map(item => materialsOf(item.node));
  return profile.loadMaps?.(visible, textures, cache, current, upload);
}

function attachCloneOverlay(src, mat, suffix, renderOrder = 0) {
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

function attachOutline(item, surface, profile, height) {
  if (!surface || item.isHelper || item.isLodProxy || /eye|lash|brow|sticker/i.test(item.name)) return null;
  const face = /face(?:$|_|[0-9])/i.test(item.name);
  const width = height * (face ? 0.00065 : 0.0014);
  const create = m => (profile.outlineMaterial || createMToonOutlineMaterial)(m, width, face);
  const mat = Array.isArray(surface) ? surface.map(create) : create(surface);
  return attachCloneOverlay(item.node, mat, '__outline');
}

/**
 * 轻量级单实例离屏 3D 封面渲染器（用于卡片手动刷新）：
 * 支持播放 Idle 动作帧，按 3/4 侧面全身构图拍照，拍完即释放显存。
 */
export class ThumbRenderer {
  constructor(width = 320, height = 440) {
    this.serial = 0;
    this.width = width;
    this.height = height;
    this.scene = new THREE.Scene();
    this.scene.background = new THREE.Color('#16181e');
    this.camera = new THREE.PerspectiveCamera(28, width / height, 0.01, 2000);

    this.renderer = new THREE.WebGLRenderer({
      antialias: true,
      alpha: false,
      powerPreference: 'low-power',
      preserveDrawingBuffer: true,
    });
    this.renderer.setPixelRatio(1);
    this.renderer.setSize(width, height, false);
    this.renderer.outputColorSpace = THREE.SRGBColorSpace;
    this.renderer.toneMapping = THREE.NoToneMapping;

    const hemi = new THREE.HemisphereLight('#ffffff', '#e6ebf5', 1.55);
    const key = new THREE.DirectionalLight('#fffdf8', 0.85);
    key.position.set(2.2, 4.5, 4.8);
    const fill = new THREE.DirectionalLight('#eef3ff', 0.45);
    fill.position.set(-3.2, 2.5, -2.5);
    this.scene.add(hemi, key, fill);
  }

  async renderSidePortrait(fbxUrl, shaderMode = 'textured', { adapterId = '', materials = {}, textures = [], outline = false } = {}) {
    const version = ++this.serial;
    const current = () => version === this.serial;
    const manager = createSafeLoadingManager();
    let resolveManager;
    let managerPending = false;
    const managerDone = new Promise(resolve => { resolveManager = resolve; });
    manager.onStart = () => { managerPending = true; };
    manager.onLoad = () => { resolveManager(); };
    manager.onError = () => {};

    const profile = rendererFor(adapterId);
    const loader = new FBXLoader(manager);
    const model = await loader.loadAsync(fbxUrl);
    if (!managerPending) resolveManager();
    await waitModelTexturesReady(model, managerDone);

    let hasMappedTexture = false;
    let mixer = null;
    let surfacePass;

    try {
      if (!current()) return null;
      const { collected, hasHighDetailBody } = collectMeshes(model, profile, materials);
      const meshItems = [];
      const overlaySources = [];
      const useOverlay = shaderMode === 'textured' || shaderMode === 'toon';
      for (const node of collected) {
        const helper = profile.isHelper(node, materials);
        const lodProxy = isLodProxyMesh(node);
        node.visible = helper ? false : (lodProxy ? !hasHighDetailBody : true);
        meshItems.push({
          index: meshItems.length,
          visible: node.visible,
          defaultVisible: node.visible,
          name: node.name || '',
          node,
          isHelper: helper,
          isLodProxy: lodProxy,
        });
        if (!node.visible) continue;
        const overlay = useOverlay && profile.overlayMaterials?.(node.material, node.name, materials);
        if (overlay) overlaySources.push({ src: node, mat: overlay });
        node.material = previewMaterial(profile, node, helper, materials, shaderMode === 'toon', overlay);
        const list = Array.isArray(node.material) ? node.material : [node.material];
        if (list.some(m => m.map?.image?.width)) hasMappedTexture = true;
      }

      const alignGroup = new THREE.Group();
      alignGroup.add(model);

      bindPreviewMeshes(model, profile.rig);
      alignModelInStage(model, alignGroup);
      const collections = buildMeshCollections(meshItems, model, profile);
      const clip = sanitizeMorphTracks(model.animations?.find(x => x.duration > 0 && x.tracks?.length));
      const driven = (profile.rig || defaultRig).drivenRigs(clip);
      applyRigVisibility(meshItems, collections, driven);
      const heads = bindRig(model, meshItems, profile, node => node.material);
      const height = Math.max(computeBodyBounds(model).box.getSize(new THREE.Vector3()).y, 0.5);
      if (clip) {
        mixer = new THREE.AnimationMixer(model);
        mixer.clipAction(clip).play();
        mixer.setTime(Math.min(0.25, clip.duration * 0.15));
        alignGroup.updateMatrixWorld(true);
      }
      const pos = new THREE.Vector3();
      const headHeight = heads.get(profile.roots[0])?.getWorldPosition(pos).y;
      syncStowedMeshes(model, meshItems, heads, headHeight > 0.3 ? Math.min(height, headHeight * 1.23) : height,
        checkStage(profile, driven, heads), pos, profile.rig);
      for (const { src, mat } of overlaySources) {
        attachCloneOverlay(src, mat, '__eye_shadow', 2).visible = src.visible;
      }
      if (shaderMode === 'toon') {
        await loadSurfaceMaps(profile, meshItems, node => node.material, textures, new Map(), current,
          textureUploader(this.renderer, current));
        if (!current()) return null;
        if (outline) {
          for (const item of meshItems) if (item.visible) attachOutline(item, item.node.material, profile, height);
        }
      }
      this.scene.add(alignGroup);
      const shot = computePortraitShot(alignGroup, this.width / this.height, 'side34');
      this.camera.aspect = this.width / this.height;
      this.camera.near = shot.near;
      this.camera.far = shot.far;
      this.camera.position.copy(shot.position);
      this.camera.lookAt(shot.target);
      this.camera.updateProjectionMatrix();

      if (shaderMode === 'toon') {
        surfacePass = profile.createSurfacePass?.(meshItems, heads, node => node.material);
        surfacePass?.render(this.renderer, this.scene, this.camera);
      }
      this.renderer.render(this.scene, this.camera);
      const dataUrl = encodeCanvasImage(this.renderer.domElement);
      return { dataUrl, hasMappedTexture };
    } finally {
      surfacePass?.dispose();
      mixer?.stopAllAction();
      if (model.parent) this.scene.remove(model.parent);
      releaseObject(model);
    }
  }

  dispose() {
    this.serial++;
    this.renderer.dispose();
  }
}

export class ModelViewer {
  constructor(frame, notify, backdrop = 'dark', defaultShader = 'toon') {
    this.frame = frame;
    this.notify = notify;
    this.serial = 0;
    this.speed = 1;
    this.previous = null;
    this.playing = false;
    this.time = 0;
    this.duration = 0;
    this.mode = 'empty';
    this.renderMode = ['textured', 'toon', 'clay', 'wireframe', 'clay_wireframe'].includes(defaultShader) ? defaultShader : 'textured';
    this.showOutline = false;
    this.lockInPlace = true;
    this.showSkeleton = false;
    this.showGrid = true;
    this.adapterId = '';
    this.backdropKey = BACKDROPS[backdrop] ? backdrop : 'dark';
    this.lodOnlyWarning = false;

    this.meshItems = [];
    this.collections = [];
    this.toonMaterials = new Map();
    this.materialTextures = new Map();
    this.previewTextures = [];
    this.rawMaterials = new Map();
    this.outlineMeshes = new Map();
    this.wireframeOverlays = new Map();
    this.materialOverlays = new Map();
    this.selectionOutlines = new Map();
    this.selectionOutlineMaterial = null;
    this.modelHeight = 1.6;
    this.companionActions = new Map();
    this.activeClipTrackRoots = new Set();
    this.rigBindings = new Map();
    this.rigHeads = new Map();
    this.eyePairs = new Map();
    this.motionCache = new Map();
    this._singleShotNext = null;
    this.selectedMove = null;
    this.transformMode = 'translate'; // 'translate' | 'rotate' | 'scale'
    this.undoStack = [];
    this.suspended = false;
    this.onMoveChanged = null;
    this._raycaster = new THREE.Raycaster();
    this._dragState = null;
    this._pickDown = null;
    this._lastPointerNdc = new THREE.Vector2(0, 0);
    this._lastClient = { x: 0, y: 0 };
    this._axisCanvas = frame.querySelector('#axis-gizmo');
    this._axisTargets = [];

    this.clayMaterial = new THREE.MeshStandardMaterial({
      color: '#f5f6f8',
      roughness: 0.90,
      metalness: 0.0,
      side: THREE.DoubleSide,
      polygonOffset: true,
      polygonOffsetFactor: 1,
      polygonOffsetUnits: 1,
    });
    this.clayWireMaterial = new THREE.MeshBasicMaterial({
      color: '#2b3548',
      wireframe: true,
      transparent: true,
      opacity: 0.48,
      depthWrite: false,
    });
    this.wireMaterial = new THREE.MeshBasicMaterial({
      color: '#4361ee',
      wireframe: true,
    });

    this.rootBone = null;
    this.inPlaceRootNode = null;
    this.inPlaceActive = false;
    this.rootOffsetGroup = null;
    this.rootRestXZ = new THREE.Vector2();
    this.restPoseNodes = [];
    this.restPoseMorphs = [];
    this.tmpRootPos = new THREE.Vector3();
    this._uiCam = {
      active: false,
      inUpgradeView: false,
      userOverride: false,
      mode: 'reset', // 'preset' | 'reset'
      startPose: null,
      to: null,
      baseFov: 30,
      defaultDist: 2.8,
      defaultCenter: new THREE.Vector3(0, 0.85, 0),
    };

    this.scene = new THREE.Scene();
    this.inPlaceGroup = new THREE.Group();
    this.inPlaceGroup.name = '__inplace_root__';
    this.stageAlignGroup = new THREE.Group();
    this.stageAlignGroup.name = '__stage_align__';
    this.inPlaceGroup.add(this.stageAlignGroup);
    this.scene.add(this.inPlaceGroup);
    this.camera = new THREE.PerspectiveCamera(30, 1, 0.01, 5000);

    this.renderer = new THREE.WebGLRenderer({ antialias: true, alpha: false, preserveDrawingBuffer: true });
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    this.renderer.outputColorSpace = THREE.SRGBColorSpace;
    this.renderer.toneMapping = THREE.NoToneMapping;
    this.renderer.toneMappingExposure = 1.0;
    this.renderer.domElement.setAttribute('aria-label', '可旋转缩放的三维模型视口');
    frame.prepend(this.renderer.domElement);

    this.controls = new OrbitControls(this.camera, this.renderer.domElement);
    this.controls.enableDamping = true;
    this.controls.enablePan = true;
    this.controls.dampingFactor = 0.09;
    this.controls.addEventListener('start', () => {
      if (this._uiCam) {
        this._uiCam.active = false;
        this._uiCam.userOverride = true;
        this._uiCam.roll = 0;
      }
    });

    // 白模及描边用灯光；直接贴图不参与光照。
    this.hemiLight = new THREE.HemisphereLight('#ffffff', '#e6ebf5', 1.55);
    this.keyLight = new THREE.DirectionalLight('#fffdf8', 0.85);
    this.keyLight.position.set(2.2, 4.5, 4.8);
    this.fillLight = new THREE.DirectionalLight('#eef3ff', 0.45);
    this.fillLight.position.set(-3.2, 2.5, -2.5);
    this.scene.add(this.hemiLight, this.keyLight, this.fillLight);

    this.moveGizmo = createTransformGizmo();
    this.scene.add(this.moveGizmo);

    this._onPointerDown = ev => this._handleGizmoPointerDown(ev);
    this._onPointerMove = ev => this._handleGizmoPointerMove(ev);
    this._onPointerUp = ev => this._handleGizmoPointerUp(ev);
    this._onKeyDown = ev => this._handleBlenderKeyDown(ev);
    this._onAxisClick = ev => this._handleAxisGizmoClick(ev);
    const dom = this.renderer.domElement;
    dom.addEventListener('pointerdown', this._onPointerDown, true);
    if (this._axisCanvas) this._axisCanvas.addEventListener('click', this._onAxisClick);
    window.addEventListener('pointermove', this._onPointerMove);
    window.addEventListener('pointerup', this._onPointerUp);
    window.addEventListener('pointercancel', this._onPointerUp);
    window.addEventListener('keydown', this._onKeyDown);

    this.floor = null;
    this.stageFloor = null;
    this._stageBgTex = null;
    this.skeletonHelper = null;
    this.setBackdrop(this.backdropKey);

    this.sizeWatch = new ResizeObserver(() => this.resize());
    this.sizeWatch.observe(frame);
    this.renderer.setAnimationLoop(now => this.tick(now));
    this.resize();
  }

  _disposeStageBackdrop() {
    if (this._stageBgTex) {
      this._stageBgTex.dispose?.();
      this._stageBgTex = null;
    }
    if (this.stageFloor) {
      this.scene.remove(this.stageFloor);
      this.stageFloor.geometry?.dispose?.();
      this.stageFloor.material?.map?.dispose?.();
      this.stageFloor.material?.dispose?.();
      this.stageFloor = null;
    }
  }

  setBackdrop(key, adapterId = this.adapterId) {
    this.adapterId = adapterId;
    const preset = BACKDROPS[key] || BACKDROPS.dark;
    this.backdropKey = BACKDROPS[key] ? key : 'dark';
    this._disposeStageBackdrop();
    const oldPos = this.floor ? this.floor.position.clone() : new THREE.Vector3(0, -0.01, 0);
    if (this.floor) {
      this.scene.remove(this.floor);
      this.floor.geometry?.dispose();
      this.floor.material?.dispose();
    }
    this.floor = new THREE.GridHelper(12, 48, preset.gridMain, preset.gridSub);
    this.floor.position.copy(oldPos);
    this.scene.add(this.floor);

    if (this.backdropKey === 'stage') {
      const profile = rendererFor(this.adapterId);
      this._stageBgTex = createStageBgCanvasTexture(profile.drawStage);
      if (this._stageBgTex) profile.fitStage?.(this._stageBgTex, this.camera.aspect);
      this.scene.background = this._stageBgTex || new THREE.Color(profile.stageColor || preset.bg);
      this.floor.visible = false;
      this.stageFloor = profile.createFloor?.() || null;
      if (this.stageFloor) {
        this.stageFloor.position.copy(oldPos);
        if (this.model) profile.placeFloor?.(this.stageFloor, computeBodyBounds(this.model).box, this.model);
        this.scene.add(this.stageFloor);
      }
    } else {
      this.scene.background = new THREE.Color(preset.bg);
      this.floor.visible = this.showGrid;
    }
    this.draw();
  }

  setSkeletonVisible(visible) {
    this.showSkeleton = Boolean(visible);
    if (this.skeletonHelper) this.skeletonHelper.visible = this.showSkeleton;
    this.draw();
  }

  setOutlineVisible(visible) {
    this.showOutline = Boolean(visible);
    this._syncOutlineVisibility();
    this.draw();
  }

  setLockInPlace(locked) {
    this.lockInPlace = Boolean(locked);
    if (!this.lockInPlace) {
      this.inPlaceGroup.position.set(0, 0, 0);
      this.inPlaceGroup.updateMatrixWorld(true);
    } else if (this.mode === 'motion') {
      this._applyInPlaceLock();
    }
    this.draw();
  }

  _syncOutlineVisibility() {
    const enable = this.renderMode === 'toon' && this.showOutline;
    const clayWire = this.renderMode === 'clay_wireframe';
    const showOverlay = this.renderMode === 'textured' || this.renderMode === 'toon';
    const selectedSet = new Set(this.selectedMove?.indices || []);
    for (const item of this.meshItems) {
      const isSelected = selectedSet.has(item.index);
      const outline = this.outlineMeshes.get(item.node);
      if (outline) outline.visible = enable && item.node.visible && !isSelected;
      const wireOverlay = this.wireframeOverlays.get(item.node);
      if (wireOverlay) wireOverlay.visible = clayWire && item.node.visible;
      const eyeShadow = this.materialOverlays.get(item.node);
      if (eyeShadow) eyeShadow.visible = showOverlay && item.node.visible;
      const selOut = this.selectionOutlines.get(item.node);
      if (selOut) selOut.visible = isSelected && item.node.visible;
    }
    this.loadVisibleMaps();
  }

  _clearSelectionOutlines() {
    for (const out of this.selectionOutlines.values()) {
      out.parent?.remove(out);
    }
    this.selectionOutlines.clear();
    if (this.selectionOutlineMaterial) {
      this.selectionOutlineMaterial.dispose();
      this.selectionOutlineMaterial = null;
    }
  }

  _rebuildSelectionOutlines() {
    this._clearSelectionOutlines();
    if (!this.selectedMove || !this.model || !this.selectedMove.indices?.length) {
      this._syncOutlineVisibility();
      return;
    }
    const width = Math.max(0.0022, (this.modelHeight || 1.6) * 0.0026);
    this.selectionOutlineMaterial = createSelectionOutlineMaterial(width);

    for (const idx of this.selectedMove.indices) {
      const item = this.meshItems[idx];
      if (!item?.node?.geometry) continue;
      const src = item.node;
      let selNode;
      if (src.isSkinnedMesh && src.skeleton) {
        selNode = new THREE.SkinnedMesh(src.geometry, this.selectionOutlineMaterial);
        selNode.bind(src.skeleton, src.bindMatrix);
        selNode.bindMode = src.bindMode;
        if (src.bindMatrixInverse && selNode.bindMatrixInverse) {
          selNode.bindMatrixInverse.copy(src.bindMatrixInverse);
        }
        if (src.morphTargetInfluences) selNode.morphTargetInfluences = src.morphTargetInfluences;
      } else {
        selNode = new THREE.Mesh(src.geometry, this.selectionOutlineMaterial);
      }
      selNode.userData.isOutline = true;
      selNode.userData.isSelectionOutline = true;
      selNode.name = `${item.name}__sel_outline`;
      selNode.position.copy(src.position);
      selNode.quaternion.copy(src.quaternion);
      selNode.scale.copy(src.scale);
      selNode.frustumCulled = false;
      selNode.visible = src.visible;
      (src.parent || this.model).add(selNode);
      this.selectionOutlines.set(src, selNode);
    }
    this._syncOutlineVisibility();
  }

  _syncAuxOutlinesForNode(srcNode) {
    const auxList = [
      this.outlineMeshes.get(srcNode),
      this.wireframeOverlays.get(srcNode),
      this.materialOverlays.get(srcNode),
      this.selectionOutlines.get(srcNode),
    ];
    for (const aux of auxList) {
      if (!aux) continue;
      aux.position.copy(srcNode.position);
      aux.quaternion.copy(srcNode.quaternion);
      aux.scale.copy(srcNode.scale);
      if (aux.isSkinnedMesh && srcNode.isSkinnedMesh) {
        aux.bindMode = srcNode.bindMode;
        if (srcNode.bindMatrixInverse && aux.bindMatrixInverse) {
          aux.bindMatrixInverse.copy(srcNode.bindMatrixInverse);
        }
      }
    }
  }

  setRenderMode(mode) {
    this._applyRenderMode(mode);
    this.draw();
  }

  _applyRenderMode(mode) {
    this.renderMode = mode;
    const isClayLike = mode === 'clay' || mode === 'clay_wireframe';
    this.renderer.toneMapping = isClayLike ? THREE.ACESFilmicToneMapping : THREE.NoToneMapping;
    this.renderer.toneMappingExposure = isClayLike ? 1.06 : 1.0;

    for (const item of this.meshItems) {
      if (isClayLike) item.node.material = this.clayMaterial;
      else if (mode === 'wireframe') item.node.material = this.wireMaterial;
      else if (mode === 'textured') item.node.material = this.rawMaterials.get(item.node);
      else item.node.material = this.toonMaterials.get(item.node);
    }
    this._syncOutlineVisibility();
  }

  setMeshVisible(index, visible) {
    const item = this.meshItems[index];
    if (!item) return;
    setRigVisibility(item, Boolean(visible));
    this._syncOutlineVisibility();
    this.draw();
  }

  setLayerVisible(layerName, visible, collectionId = null) {
    for (const item of this.meshItems) {
      if (item.layer === layerName && (!collectionId || item.collectionId === collectionId)) {
        setRigVisibility(item, Boolean(visible));
      }
    }
    this._syncOutlineVisibility();
    this.draw();
  }

  setCollectionVisible(collectionId, visible, exclusive = false) {
    for (const item of this.meshItems) {
      const shared = collectionId === 'col:alt' && item.sharedWithAlt;
      const belongs = item.collectionId === collectionId || shared;
      if (!exclusive && !belongs) continue;
      if (exclusive) {
        item.formVisible = belongs && visible;
        item.manualVisibility = undefined;
      } else {
        setRigVisibility(item, visible && item.defaultVisible);
      }
    }
    if (exclusive) applyRigVisibility(this.meshItems, this.collections, this.activeClipTrackRoots);
    this._syncOutlineVisibility();
    this.draw();
  }

  selectMoveCollection(collectionId) {
    if (this.selectedMove?.type === 'collection' && this.selectedMove.id === collectionId) {
      this.clearMoveSelection();
      return this.getMoveState();
    }
    const col = this.collections.find(c => c.id === collectionId);
    if (!col || !col.indices.length) {
      this.clearMoveSelection();
      return this.getMoveState();
    }
    this.selectedMove = {
      type: 'collection',
      id: col.id,
      label: col.label,
      moveMode: col.moveMode,
      rigGroup: col.rigGroup || null,
      col,
      indices: col.indices.slice(),
    };
    this._rebuildSelectionOutlines();
    this._updateGizmoTransform();
    this.draw();
    return this.getMoveState();
  }

  selectMoveMesh(index, keepIfSame = false) {
    if (!keepIfSame && this.selectedMove?.type === 'mesh' && this.selectedMove.id === index) {
      this.clearMoveSelection();
      return this.getMoveState();
    }
    const item = this.meshItems[index];
    if (!item) {
      this.clearMoveSelection();
      return this.getMoveState();
    }
    this.selectedMove = {
      type: 'mesh',
      id: index,
      label: item.name,
      moveMode: 'meshes',
      rigGroup: null,
      col: null,
      indices: [index],
    };
    this._rebuildSelectionOutlines();
    this._updateGizmoTransform();
    this.draw();
    return this.getMoveState();
  }

  clearMoveSelection() {
    this.selectedMove = null;
    this._dragState = null;
    this.controls.enabled = true;
    if (this.moveGizmo) this.moveGizmo.visible = false;
    this._clearSelectionOutlines();
    this._syncOutlineVisibility();
    this.draw();
  }

  setSuspended(flag) {
    const next = Boolean(flag);
    if (this.suspended === next) return;
    this.suspended = next;
    this.previous = null;
    if (this.suspended) {
      this.renderer.setAnimationLoop(null);
    } else {
      this.renderer.setAnimationLoop(now => this.tick(now));
      this.resize();
      this.draw();
    }
  }

  setTransformMode(mode) {
    if (!['translate', 'rotate', 'scale'].includes(mode)) return;
    this.transformMode = mode;
    const groups = this.moveGizmo?.userData?.groups;
    if (groups) {
      groups.translate.visible = mode === 'translate';
      groups.rotate.visible = mode === 'rotate';
      groups.scale.visible = mode === 'scale';
    }
    this.draw();
    this.onMoveChanged?.(this.getMoveState());
  }

  hasMovedMeshes() {
    if (this.collections.some(c => {
      if (c.userOffset && c.userOffset.lengthSq() > 1e-8) return true;
      if (c.rigGroup && (c.rigGroup.position.lengthSq() > 1e-8 || Math.abs(c.rigGroup.quaternion.w - 1) > 1e-5 || Math.abs(c.rigGroup.scale.x - 1) > 1e-4 || Math.abs(c.rigGroup.scale.y - 1) > 1e-4 || Math.abs(c.rigGroup.scale.z - 1) > 1e-4)) return true;
      return false;
    })) return true;
    return this.meshItems.some(m => m.transformed || (m.userOffset && m.userOffset.lengthSq() > 1e-8));
  }

  getMoveState() {
    return {
      mode: this.transformMode,
      selected: this.selectedMove
        ? {
            type: this.selectedMove.type,
            id: this.selectedMove.id,
            label: this.selectedMove.label,
          }
        : null,
      hasMoved: this.hasMovedMeshes(),
      canUndo: this.undoStack.length > 0,
      undoCount: this.undoStack.length,
    };
  }

  _captureAllTransformsSnapshot() {
    return {
      cols: this.collections.map(c => ({
        id: c.id,
        userOffset: c.userOffset ? c.userOffset.clone() : new THREE.Vector3(),
        rigPos: c.rigGroup ? c.rigGroup.position.clone() : null,
        rigQuat: c.rigGroup ? c.rigGroup.quaternion.clone() : null,
        rigScale: c.rigGroup ? c.rigGroup.scale.clone() : null,
      })),
      meshes: this.meshItems.map(item => ({
        index: item.index,
        pos: item.node.position.clone(),
        quat: item.node.quaternion.clone(),
        scale: item.node.scale.clone(),
        userOffset: item.userOffset.clone(),
        transformed: Boolean(item.transformed),
        bindMode: item.node.isSkinnedMesh ? item.node.bindMode : null,
        bindMatrixInverse: item.node.isSkinnedMesh && item.node.bindMatrixInverse ? item.node.bindMatrixInverse.clone() : null,
      })),
    };
  }

  _restoreAllTransformsSnapshot(snap) {
    if (!snap) return;
    for (const cs of snap.cols || []) {
      const col = this.collections.find(c => c.id === cs.id);
      if (!col) continue;
      if (col.userOffset) col.userOffset.copy(cs.userOffset);
      if (col.rigGroup && cs.rigPos) {
        col.rigGroup.position.copy(cs.rigPos);
        col.rigGroup.quaternion.copy(cs.rigQuat);
        col.rigGroup.scale.copy(cs.rigScale);
      }
    }
    for (const ms of snap.meshes || []) {
      const item = this.meshItems[ms.index];
      if (!item) continue;
      item.node.position.copy(ms.pos);
      item.node.quaternion.copy(ms.quat);
      item.node.scale.copy(ms.scale);
      item.userOffset.copy(ms.userOffset);
      item.transformed = ms.transformed;
      if (item.node.isSkinnedMesh && ms.bindMode) {
        item.node.bindMode = ms.bindMode;
        if (ms.bindMatrixInverse && item.node.bindMatrixInverse) {
          item.node.bindMatrixInverse.copy(ms.bindMatrixInverse);
        }
      }
      this._syncAuxOutlinesForNode(item.node);
    }
    this._updateGizmoTransform();
    this.draw();
  }

  _pushUndoSnapshot(snap) {
    if (!snap) return;
    this.undoStack.push(snap);
    if (this.undoStack.length > MAX_UNDO_STEPS) {
      this.undoStack.shift();
    }
  }

  undo() {
    if (!this.undoStack.length) return false;
    const prev = this.undoStack.pop();
    this._restoreAllTransformsSnapshot(prev);
    this.onMoveChanged?.(this.getMoveState());
    return true;
  }

  resetMeshOffsets(collectionId = null) {
    if (this.hasMovedMeshes()) {
      this._pushUndoSnapshot(this._captureAllTransformsSnapshot());
    }
    for (const col of this.collections) {
      if (collectionId && col.id !== collectionId) continue;
      if (col.userOffset) col.userOffset.set(0, 0, 0);
      if (col.rigGroup) {
        col.rigGroup.position.set(0, 0, 0);
        col.rigGroup.quaternion.identity();
        col.rigGroup.scale.set(1, 1, 1);
      }
    }
    for (const item of this.meshItems) {
      if (collectionId && item.collectionId !== collectionId) continue;
      if (!item.userOffset || !item.basePosition) continue;
      item.userOffset.set(0, 0, 0);
      item.transformed = false;
      item.node.position.copy(item.basePosition);
      if (item.baseQuaternion) item.node.quaternion.copy(item.baseQuaternion);
      if (item.baseScale) item.node.scale.copy(item.baseScale);
      if (item.node.isSkinnedMesh) item.node.bindMode = THREE.AttachedBindMode;
      this._syncAuxOutlinesForNode(item.node);
    }
    this._updateGizmoTransform();
    this.draw();
    this.onMoveChanged?.(this.getMoveState());
    return this.getMoveState();
  }

  _captureSelectionSnapshot() {
    if (!this.selectedMove) return null;
    if (this.selectedMove.moveMode === 'rig' && this.selectedMove.rigGroup) {
      const grp = this.selectedMove.rigGroup;
      return {
        mode: 'rig',
        pos: grp.position.clone(),
        quat: grp.quaternion.clone(),
        scale: grp.scale.clone(),
        userOffset: this.selectedMove.col.userOffset.clone(),
      };
    }
    return {
      mode: 'meshes',
      entries: this.selectedMove.indices.map(idx => {
        const item = this.meshItems[idx];
        return {
          idx,
          pos: item.node.position.clone(),
          quat: item.node.quaternion.clone(),
          scale: item.node.scale.clone(),
          userOffset: item.userOffset.clone(),
          transformed: Boolean(item.transformed),
          bindMode: item.node.isSkinnedMesh ? item.node.bindMode : null,
        };
      }),
    };
  }

  _restoreSelectionSnapshot(snap) {
    if (!snap || !this.selectedMove) return;
    if (snap.mode === 'rig' && this.selectedMove.rigGroup) {
      const grp = this.selectedMove.rigGroup;
      grp.position.copy(snap.pos);
      grp.quaternion.copy(snap.quat);
      grp.scale.copy(snap.scale);
      this.selectedMove.col.userOffset.copy(snap.userOffset);
    } else if (snap.mode === 'meshes') {
      for (const e of snap.entries) {
        const item = this.meshItems[e.idx];
        if (!item) continue;
        item.node.position.copy(e.pos);
        item.node.quaternion.copy(e.quat);
        item.node.scale.copy(e.scale);
        item.userOffset.copy(e.userOffset);
        item.transformed = e.transformed;
        if (item.node.isSkinnedMesh && e.bindMode) item.node.bindMode = e.bindMode;
        this._syncAuxOutlinesForNode(item.node);
      }
    }
    this._updateGizmoTransform();
    this.draw();
  }

  _ensureDetachedSkin(node) {
    if (!node?.isSkinnedMesh) return;
    if (node.bindMode !== THREE.DetachedBindMode) {
      node.updateMatrixWorld(true);
      if (node.bindMatrixInverse) {
        node.bindMatrixInverse.copy(node.matrixWorld).invert();
      }
      node.bindMode = THREE.DetachedBindMode;
    }
  }

  _applyWorldMatrixDeltaToNode(node, worldDeltaMat) {
    const parent = node.parent || this.model;
    parent.updateMatrixWorld(true);
    const invParent = parent.matrixWorld.clone().invert();
    const curWorld = node.matrixWorld.clone();
    const newWorld = worldDeltaMat.clone().multiply(curWorld);
    const newLocal = invParent.multiply(newWorld);
    newLocal.decompose(node.position, node.quaternion, node.scale);
    node.updateMatrixWorld(true);
  }

  _translateSelectionWorld(worldDelta) {
    if (!this.selectedMove || !this.model) return;
    const invParent = new THREE.Matrix4();
    const zero = new THREE.Vector3();
    const localDelta = new THREE.Vector3();

    if (this.selectedMove.moveMode === 'rig' && this.selectedMove.rigGroup) {
      const grp = this.selectedMove.rigGroup;
      const parent = grp.parent || this.model;
      parent.updateMatrixWorld(true);
      invParent.copy(parent.matrixWorld).invert();
      const p0 = zero.clone().applyMatrix4(invParent);
      const p1 = worldDelta.clone().applyMatrix4(invParent);
      localDelta.copy(p1).sub(p0);
      grp.position.add(localDelta);
      this.selectedMove.col.userOffset.add(worldDelta);
      this._updateGizmoTransform();
      this.draw();
      return;
    }

    for (const idx of this.selectedMove.indices) {
      const item = this.meshItems[idx];
      if (!item) continue;
      this._ensureDetachedSkin(item.node);
      const parent = item.node.parent || this.model;
      parent.updateMatrixWorld(true);
      invParent.copy(parent.matrixWorld).invert();
      const p0 = zero.clone().applyMatrix4(invParent);
      const p1 = worldDelta.clone().applyMatrix4(invParent);
      localDelta.copy(p1).sub(p0);
      item.userOffset.add(localDelta);
      item.transformed = true;
      item.node.position.add(localDelta);
      this._syncAuxOutlinesForNode(item.node);
    }
    this._updateGizmoTransform();
    this.draw();
  }

  _rotateSelectionWorld(axisWorld, angleRad, pivotWorld) {
    if (!this.selectedMove || !this.model || Math.abs(angleRad) < 1e-6) return;
    const q = new THREE.Quaternion().setFromAxisAngle(axisWorld.clone().normalize(), angleRad);
    const tTo = new THREE.Matrix4().makeTranslation(pivotWorld.x, pivotWorld.y, pivotWorld.z);
    const tFrom = new THREE.Matrix4().makeTranslation(-pivotWorld.x, -pivotWorld.y, -pivotWorld.z);
    const rMat = new THREE.Matrix4().makeRotationFromQuaternion(q);
    const worldDelta = tTo.multiply(rMat).multiply(tFrom);

    if (this.selectedMove.moveMode === 'rig' && this.selectedMove.rigGroup) {
      this._applyWorldMatrixDeltaToNode(this.selectedMove.rigGroup, worldDelta);
      this._updateGizmoTransform();
      this.draw();
      return;
    }

    for (const idx of this.selectedMove.indices) {
      const item = this.meshItems[idx];
      if (!item) continue;
      this._ensureDetachedSkin(item.node);
      item.transformed = true;
      this._applyWorldMatrixDeltaToNode(item.node, worldDelta);
      this._syncAuxOutlinesForNode(item.node);
    }
    this._updateGizmoTransform();
    this.draw();
  }

  _scaleSelectionWorld(scaleVec, pivotWorld) {
    if (!this.selectedMove || !this.model) return;
    const tTo = new THREE.Matrix4().makeTranslation(pivotWorld.x, pivotWorld.y, pivotWorld.z);
    const tFrom = new THREE.Matrix4().makeTranslation(-pivotWorld.x, -pivotWorld.y, -pivotWorld.z);
    const sMat = new THREE.Matrix4().makeScale(scaleVec.x, scaleVec.y, scaleVec.z);
    const worldDelta = tTo.multiply(sMat).multiply(tFrom);

    if (this.selectedMove.moveMode === 'rig' && this.selectedMove.rigGroup) {
      this._applyWorldMatrixDeltaToNode(this.selectedMove.rigGroup, worldDelta);
      this._updateGizmoTransform();
      this.draw();
      return;
    }

    for (const idx of this.selectedMove.indices) {
      const item = this.meshItems[idx];
      if (!item) continue;
      this._ensureDetachedSkin(item.node);
      item.transformed = true;
      this._applyWorldMatrixDeltaToNode(item.node, worldDelta);
      this._syncAuxOutlinesForNode(item.node);
    }
    this._updateGizmoTransform();
    this.draw();
  }

  _updateGizmoTransform() {
    if (!this.moveGizmo || !this.selectedMove || !this.model) {
      if (this.moveGizmo) this.moveGizmo.visible = false;
      return;
    }
    this.model.updateMatrixWorld(true);

    // 若移动的是独立骨架集合，直接用根骨包围盒中心定位，保证拖动时坐标轴紧跟角色移动
    if (this.selectedMove.moveMode === 'rig' && this.selectedMove.rigGroup) {
      const bipRoot = this.selectedMove.rigGroup.children[0] || this.selectedMove.rigGroup;
      const box = new THREE.Box3();
      const pos = new THREE.Vector3();
      let count = 0;
      bipRoot.traverse(n => {
        if (count > 80) return;
        n.getWorldPosition(pos);
        if (Number.isFinite(pos.x) && Number.isFinite(pos.y) && Number.isFinite(pos.z)) {
          box.expandByPoint(pos);
          count++;
        }
      });
      if (!box.isEmpty()) {
        const center = box.getCenter(new THREE.Vector3());
        this.moveGizmo.position.copy(center);
        this.moveGizmo.visible = true;
        const dist = Math.max(0.3, this.camera.position.distanceTo(center));
        this.moveGizmo.scale.setScalar(dist * GIZMO_SCALE_FACTOR);
        return;
      }
    }

    const box = new THREE.Box3();
    const tmpBox = new THREE.Box3();
    let any = false;
    for (const idx of this.selectedMove.indices) {
      const item = this.meshItems[idx];
      if (!item || !item.node.geometry) continue;
      if (!item.node.geometry.boundingBox) item.node.geometry.computeBoundingBox();
      if (!item.node.geometry.boundingBox) continue;
      tmpBox.copy(item.node.geometry.boundingBox).applyMatrix4(item.node.matrixWorld);
      if (!tmpBox.isEmpty()) {
        box.union(tmpBox);
        any = true;
      }
    }
    if (!any) {
      this.moveGizmo.visible = false;
      return;
    }
    const center = box.getCenter(new THREE.Vector3());
    this.moveGizmo.position.copy(center);
    this.moveGizmo.visible = true;
    const dist = Math.max(0.3, this.camera.position.distanceTo(center));
    this.moveGizmo.scale.setScalar(dist * GIZMO_SCALE_FACTOR);
  }

  _pointerToNdc(ev) {
    const rect = this.renderer.domElement.getBoundingClientRect();
    return new THREE.Vector2(
      ((ev.clientX - rect.left) / rect.width) * 2 - 1,
      -((ev.clientY - rect.top) / rect.height) * 2 + 1,
    );
  }

  _buildDragPlane(axis, origin, hitObj = null) {
    const camDir = new THREE.Vector3();
    this.camera.getWorldDirection(camDir);
    let planeNormal;
    let axisDir = null;
    if (axis === 'free') {
      planeNormal = camDir.clone().negate();
    } else if (axis === 'xy' || axis === 'xz' || axis === 'yz') {
      planeNormal = hitObj?.userData?.gizmoNormal
        ? hitObj.userData.gizmoNormal.clone()
        : (axis === 'xy' ? new THREE.Vector3(0, 0, 1) : (axis === 'xz' ? new THREE.Vector3(0, 1, 0) : new THREE.Vector3(1, 0, 0)));
      if (Math.abs(planeNormal.dot(camDir)) < 0.08) planeNormal = camDir.clone().negate();
    } else {
      axisDir = hitObj?.userData?.gizmoDir
        ? hitObj.userData.gizmoDir.clone()
        : (axis === 'x' ? new THREE.Vector3(1, 0, 0) : (axis === 'y' ? new THREE.Vector3(0, 1, 0) : new THREE.Vector3(0, 0, 1)));
      const perp = new THREE.Vector3().crossVectors(axisDir, camDir);
      planeNormal = new THREE.Vector3().crossVectors(axisDir, perp).normalize();
      if (planeNormal.lengthSq() < 1e-4) planeNormal = camDir.clone().negate();
    }
    return { axisDir, dragPlane: new THREE.Plane().setFromNormalAndCoplanarPoint(planeNormal, origin) };
  }

  _handleBlenderKeyDown(ev) {
    if (this.suspended) return;
    const tag = (ev.target?.tagName || '').toLowerCase();
    if (tag === 'input' || tag === 'textarea' || tag === 'select') return;
    const k = ev.key.toLowerCase();

    // Ctrl+Z 撤回（默认最多保留 50 步）
    if (k === 'z' && (ev.ctrlKey || ev.metaKey) && !ev.shiftKey && !ev.altKey) {
      if (this.undoStack.length > 0) {
        ev.preventDefault();
        this.undo();
      }
      return;
    }

    // F 键或小键盘 . 键聚焦当前选中物体/集合（未选中则聚焦整个模型），等效于 Blender 的 . 键
    if ((k === 'f' || ev.code === 'NumpadDecimal') && !ev.ctrlKey && !ev.metaKey && !ev.altKey) {
      ev.preventDefault();
      this.focusSelection();
      return;
    }

    if (!this.selectedMove || !this.moveGizmo?.visible) return;
    if ((k === 'g' || k === 'r' || k === 's') && !ev.ctrlKey && !ev.metaKey && !ev.altKey) {
      ev.preventDefault();
      const targetMode = k === 'g' ? 'translate' : (k === 'r' ? 'rotate' : 'scale');
      this.setTransformMode(targetMode);
    }
  }

  focusSelection() {
    if (!this.model) return;
    this.model.updateMatrixWorld(true);
    let box = new THREE.Box3();
    const tmpBox = new THREE.Box3();

    if (this.selectedMove) {
      if (this.selectedMove.moveMode === 'rig' && this.selectedMove.rigGroup) {
        const bipRoot = this.selectedMove.rigGroup.children[0] || this.selectedMove.rigGroup;
        const pos = new THREE.Vector3();
        bipRoot.traverse(n => {
          n.getWorldPosition(pos);
          if (Number.isFinite(pos.x) && Number.isFinite(pos.y) && Number.isFinite(pos.z)) {
            box.expandByPoint(pos);
          }
        });
      }
      if (box.isEmpty()) {
        for (const idx of this.selectedMove.indices || []) {
          const item = this.meshItems[idx];
          if (!item?.node?.geometry) continue;
          if (!item.node.geometry.boundingBox) item.node.geometry.computeBoundingBox();
          if (!item.node.geometry.boundingBox) continue;
          tmpBox.copy(item.node.geometry.boundingBox).applyMatrix4(item.node.matrixWorld);
          if (!tmpBox.isEmpty()) box.union(tmpBox);
        }
      }
    }

    if (box.isEmpty()) {
      box = computeBodyBounds(this.model).box;
    }
    if (box.isEmpty()) return;

    const center = box.getCenter(new THREE.Vector3());
    const size = box.getSize(new THREE.Vector3());
    const radius = Math.max(0.18, size.length() * 0.5);
    const fovRad = THREE.MathUtils.degToRad(this.camera.fov);
    const dist = Math.max(0.35, (radius / Math.sin(fovRad * 0.5)) * 0.92);

    const viewDir = new THREE.Vector3().subVectors(this.camera.position, this.controls.target);
    if (viewDir.lengthSq() < 1e-6) viewDir.set(0, 0.04, 1);
    viewDir.normalize();

    this.controls.target.copy(center);
    this.camera.position.copy(center).addScaledVector(viewDir, dist);
    this.controls.update();
    this.draw();
  }

  _pickMeshAtPointer(ndc) {
    if (!this.model || !this.meshItems.length) return;
    this._raycaster.setFromCamera(ndc, this.camera);
    const visibleNodes = [];
    const nodeToIndex = new Map();
    for (const item of this.meshItems) {
      if (!item.visible || !item.node.visible) continue;
      visibleNodes.push(item.node);
      nodeToIndex.set(item.node, item.index);
    }
    if (!visibleNodes.length) return;

    const hits = this._raycaster.intersectObjects(visibleNodes, false);
    if (!hits.length) {
      if (this.selectedMove) {
        this.clearMoveSelection();
        this.onMoveChanged?.(this.getMoveState());
      }
      return;
    }
    const chosen = hits.find(h => !this.meshItems[nodeToIndex.get(h.object)]?.isHelper) || hits[0];
    const hitIdx = nodeToIndex.get(chosen.object);
    if (typeof hitIdx === 'number') {
      this.selectMoveMesh(hitIdx, true);
      this.onMoveChanged?.(this.getMoveState());
    }
  }

  _handleGizmoPointerDown(ev) {
    if (this.suspended) return;
    if (ev.button !== 0) return;
    const ndc = this._pointerToNdc(ev);
    this._lastPointerNdc.copy(ndc);
    this._lastClient = { x: ev.clientX, y: ev.clientY };

    if (this.moveGizmo?.visible) {
      this._raycaster.setFromCamera(ndc, this.camera);
      const activeHits = this.moveGizmo.userData?.hits?.[this.transformMode] || [];
      const hits = this._raycaster.intersectObjects(activeHits, false);
      if (hits.length) {
        const hitObj = hits[0].object;
        const axis = hitObj.userData.gizmoAxis;
        const mode = hitObj.userData.gizmoMode || this.transformMode;
        const origin = this.moveGizmo.position.clone();
        const { axisDir, dragPlane } = this._buildDragPlane(axis, origin, hitObj);
        const hitPoint = new THREE.Vector3();
        if (!this._raycaster.ray.intersectPlane(dragPlane, hitPoint)) hitPoint.copy(origin);

        this._dragState = {
          mode,
          axis,
          axisDir,
          dragPlane,
          origin,
          lastPoint: hitPoint,
          startClient: { x: ev.clientX, y: ev.clientY },
          snapshot: this._captureSelectionSnapshot(),
          fullSnapshot: this._captureAllTransformsSnapshot(),
          changed: false,
        };
        this._pickDown = null;
        this.controls.enabled = false;
        ev.stopPropagation();
        ev.preventDefault();
        return;
      }
    }

    // 记录左键按下位置，若未拖动镜头（位移 < 5px）则在松手时直接选中点击到的 3D 部件
    this._pickDown = { x: ev.clientX, y: ev.clientY };
  }

  _handleGizmoPointerMove(ev) {
    const ndc = this._pointerToNdc(ev);
    this._lastPointerNdc.copy(ndc);
    this._lastClient = { x: ev.clientX, y: ev.clientY };
    if (!this._dragState) return;

    if (this._dragState.mode === 'translate') {
      this._raycaster.setFromCamera(ndc, this.camera);
      const curPoint = new THREE.Vector3();
      if (!this._raycaster.ray.intersectPlane(this._dragState.dragPlane, curPoint)) return;
      const rawDelta = curPoint.clone().sub(this._dragState.lastPoint);
      const appliedDelta = this._dragState.axisDir
        ? this._dragState.axisDir.clone().multiplyScalar(rawDelta.dot(this._dragState.axisDir))
        : rawDelta;
      this._dragState.lastPoint.copy(curPoint);
      if (appliedDelta.lengthSq() > 1e-10) {
        this._dragState.changed = true;
        this._translateSelectionWorld(appliedDelta);
      }
      return;
    }

    if (this._dragState.mode === 'rotate') {
      const totalDx = ev.clientX - this._dragState.startClient.x;
      const totalDy = ev.clientY - this._dragState.startClient.y;
      const angle = (totalDx - totalDy * 0.6) * 0.01;
      if (Math.abs(angle) > 1e-4) this._dragState.changed = true;
      this._restoreSelectionSnapshot(this._dragState.snapshot);
      let rotAxis;
      if (this._dragState.axisDir) {
        rotAxis = this._dragState.axisDir.clone();
      } else {
        rotAxis = new THREE.Vector3();
        this.camera.getWorldDirection(rotAxis).negate();
      }
      this._rotateSelectionWorld(rotAxis, angle, this._dragState.origin);
      return;
    }

    if (this._dragState.mode === 'scale') {
      const totalD = (ev.clientX - this._dragState.startClient.x) - (ev.clientY - this._dragState.startClient.y);
      const factor = Math.max(0.15, Math.min(6.0, Math.exp(totalD * 0.006)));
      if (Math.abs(factor - 1) > 1e-4) this._dragState.changed = true;
      this._restoreSelectionSnapshot(this._dragState.snapshot);
      const sVec = new THREE.Vector3(1, 1, 1);
      // Blender 轴向映射到 Three.js 坐标：Blender X->X, Blender Y->Z, Blender Z->Y
      if (this._dragState.axis === 'x') sVec.x = factor;
      else if (this._dragState.axis === 'y') sVec.z = factor;
      else if (this._dragState.axis === 'z') sVec.y = factor;
      else sVec.set(factor, factor, factor);
      this._scaleSelectionWorld(sVec, this._dragState.origin);
    }
  }

  _handleGizmoPointerUp(ev) {
    if (this._dragState) {
      if (this._dragState.changed && this._dragState.fullSnapshot) {
        this._pushUndoSnapshot(this._dragState.fullSnapshot);
      }
      this._dragState = null;
      this.controls.enabled = true;
      this.onMoveChanged?.(this.getMoveState());
      return;
    }
    if (this._pickDown && ev) {
      const dist = Math.hypot(ev.clientX - this._pickDown.x, ev.clientY - this._pickDown.y);
      this._pickDown = null;
      if (dist < 5 && ev.target === this.renderer.domElement) {
        this._pickMeshAtPointer(this._pointerToNdc(ev));
      }
    } else {
      this._pickDown = null;
    }
  }

  _drawAxisGizmo() {
    const canvas = this._axisCanvas;
    if (!canvas) return;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;
    const w = canvas.width;
    const h = canvas.height;
    const sc = w / 86;
    const cx = w * 0.5;
    const cy = h * 0.5;
    const r = 26 * sc;

    ctx.clearRect(0, 0, w, h);
    ctx.beginPath();
    ctx.arc(cx, cy, 39 * sc, 0, Math.PI * 2);
    ctx.fillStyle = this.backdropKey === 'light' ? 'rgba(255,255,255,0.52)' : 'rgba(18,22,30,0.48)';
    ctx.fill();

    // Blender Z-up 右手系：+X 右(红)、-Y 前(绿空心) / +Y 后(绿实心)、+Z 上(蓝)
    const invQ = this.camera.quaternion.clone().invert();
    const items = [
      { label: 'X', preset: 'right', v: new THREE.Vector3(1, 0, 0), color: '#ff5a5f', pos: true },
      { label: '-X', preset: 'left', v: new THREE.Vector3(-1, 0, 0), color: '#ff5a5f', pos: false },
      { label: 'Y', preset: 'back', v: new THREE.Vector3(0, 0, -1), color: '#2ecc71', pos: true },
      { label: '-Y', preset: 'front', v: new THREE.Vector3(0, 0, 1), color: '#2ecc71', pos: false },
      { label: 'Z', preset: 'top', v: new THREE.Vector3(0, 1, 0), color: '#4d8dff', pos: true },
      { label: '-Z', preset: 'bottom', v: new THREE.Vector3(0, -1, 0), color: '#4d8dff', pos: false },
    ].map(it => {
      const p = it.v.clone().applyQuaternion(invQ);
      return { ...it, sx: cx + p.x * r, sy: cy - p.y * r, depth: p.z };
    });

    items.sort((a, b) => a.depth - b.depth);
    this._axisTargets = items;

    for (const it of items) {
      if (it.pos) {
        ctx.beginPath();
        ctx.moveTo(cx, cy);
        ctx.lineTo(it.sx, it.sy);
        ctx.strokeStyle = it.color;
        ctx.lineWidth = 2.2 * sc;
        ctx.stroke();
      }
      const orbR = (it.pos ? 9.2 : 6.0) * sc;
      ctx.beginPath();
      ctx.arc(it.sx, it.sy, orbR, 0, Math.PI * 2);
      if (it.pos) {
        ctx.fillStyle = it.color;
        ctx.fill();
        ctx.fillStyle = '#0e1117';
        ctx.font = `700 ${Math.round(10 * sc)}px sans-serif`;
        ctx.textAlign = 'center';
        ctx.textBaseline = 'middle';
        ctx.fillText(it.label, it.sx, it.sy + 0.5 * sc);
      } else {
        ctx.fillStyle = this.backdropKey === 'light' ? 'rgba(255,255,255,0.82)' : 'rgba(20,24,34,0.85)';
        ctx.fill();
        ctx.strokeStyle = it.color;
        ctx.lineWidth = 1.6 * sc;
        ctx.stroke();
      }
    }
  }

  _handleAxisGizmoClick(ev) {
    if (!this._axisCanvas || !this._axisTargets.length) return;
    const rect = this._axisCanvas.getBoundingClientRect();
    const x = ((ev.clientX - rect.left) / rect.width) * this._axisCanvas.width;
    const y = ((ev.clientY - rect.top) / rect.height) * this._axisCanvas.height;
    const hitR = 16 * (this._axisCanvas.width / 86);
    let best = null;
    let bestDist = hitR;
    for (let i = this._axisTargets.length - 1; i >= 0; i--) {
      const it = this._axisTargets[i];
      const d = Math.hypot(x - it.sx, y - it.sy);
      if (d < bestDist) {
        bestDist = d;
        best = it;
        break;
      }
    }
    if (best) {
      ev.stopPropagation();
      this.setCameraPreset(best.preset);
    }
  }

  resetMeshesVisibility(showAll = false) {
    for (const item of this.meshItems) {
      item.manualVisibility = showAll ? true : undefined;
      item.formVisible = undefined;
    }
    applyRigVisibility(this.meshItems, this.collections, this.activeClipTrackRoots);
    this._syncOutlineVisibility();
    this.draw();
    return this.getMeshSummary();
  }

  getCollectionsSummary() {
    return this.collections.map(c => ({
      id: c.id,
      label: c.label,
      code: c.code,
      count: c.indices.length,
      kind: c.kind,
      available: c.indices.some(i => this.meshItems[i]?.defaultVisible),
      visible: c.indices.some(i => this.meshItems[i]?.visible && !this.meshItems[i].sharedWithAlt),
      moving: this.selectedMove?.type === 'collection' && this.selectedMove.id === c.id,
    }));
  }

  getMeshSummary() {
    return this.meshItems.map(item => ({
      index: item.index,
      name: item.name,
      layer: item.layer,
      collectionId: item.collectionId,
      collectionLabel: item.collectionLabel,
      visible: item.visible,
      isHelper: item.isHelper || item.isLodProxy,
      isLodProxy: item.isLodProxy,
      moving: this.selectedMove?.type === 'mesh' && this.selectedMove.id === item.index,
      moved: Boolean(item.userOffset && item.userOffset.lengthSq() > 1e-8),
      triangles: item.triangles,
    }));
  }

  hasMappedTextures() {
    for (const raw of this.rawMaterials.values()) {
      const list = Array.isArray(raw) ? raw : [raw];
      if (list.some(m => Boolean(m?.map))) return true;
    }
    return false;
  }

  resize() {
    const w = this.frame.clientWidth;
    const h = this.frame.clientHeight;
    if (!w || !h) return;
    this.renderer.setSize(w, h, false);
    this.camera.aspect = w / h;
    if (this._stageBgTex) rendererFor(this.adapterId).fitStage?.(this._stageBgTex, this.camera.aspect);
    this.camera.updateProjectionMatrix();
  }

  report() {
    this.notify({
      mode: this.mode,
      playing: this.playing,
      duration: this.duration,
      time: this.time,
      meshes: this.meshItems.length,
      triangles: this.renderer.info?.render?.triangles || 0,
      lodOnlyWarning: this.lodOnlyWarning,
    });
  }

  clear() {
    this.serial++;
    this.preparing = false;
    this.surfacePass?.dispose();
    this.surfacePass = null;
    this.playing = false;
    this.time = 0;
    this.duration = 0;
    this.mode = 'empty';
    this.rootBone = null;
    this.inPlaceRootNode = null;
    this.inPlaceActive = false;
    this.rootOffsetGroup = null;
    this.restPoseNodes = [];
    this.restPoseMorphs = [];
    if (this._uiCam) {
      this._uiCam.active = false;
      this._uiCam.inUpgradeView = false;
      this._uiCam.userOverride = false;
    }
    this.lodOnlyWarning = false;
    this.meshItems = [];
    this.collections = [];
    this.companionActions.clear();
    this.activeClipTrackRoots.clear();
    this.rigBindings.clear();
    this.rigHeads.clear();
    this.eyePairs.clear();
    this.motionCache.clear();
    this._singleShotNext = null;
    this.undoStack = [];
    this.selectedMove = null;
    this._dragState = null;
    this._pickDown = null;
    this.controls.enabled = true;
    if (this.moveGizmo) this.moveGizmo.visible = false;
    this._clearSelectionOutlines();
    const extraMats = new Set();
    const extraTex = new Set();
    for (const matMap of [this.toonMaterials, this.rawMaterials, this.materialOverlays]) {
      for (const itemVal of matMap.values()) {
        const mOrList = itemVal?.material ?? itemVal;
        for (const m of Array.isArray(mOrList) ? mOrList : [mOrList]) {
          if (!m?.isMaterial) continue;
          extraMats.add(m);
          for (const val of Object.values(m)) {
            if (val?.isTexture) extraTex.add(val);
          }
        }
      }
    }
    this.toonMaterials.clear();
    this.materialTextures.clear();
    this.previewTextures = [];
    this.rawMaterials.clear();
    this.outlineMeshes.clear();
    this.wireframeOverlays.clear();
    this.materialOverlays.clear();
    if (this.skeletonHelper) {
      this.scene.remove(this.skeletonHelper);
      this.skeletonHelper.dispose?.();
      this.skeletonHelper = null;
    }
    this.mixer?.stopAllAction();
    if (this.model) this.stageAlignGroup.remove(this.model);
    this.inPlaceGroup.position.set(0, 0, 0);
    this.stageAlignGroup.position.set(0, 0, 0);
    this.stageAlignGroup.quaternion.identity();
    this.stageAlignGroup.scale.set(1, 1, 1);
    releaseObject(this.model);
    for (const m of extraMats) m.dispose?.();
    for (const t of extraTex) t.dispose?.();
    this.renderer?.renderLists?.dispose?.();
    this.model = null;
    this.action = null;
    this.mixer = null;
    this.report();
  }

  async load(url, animate, { onProgress = null, layerNames = {}, materials = {}, textures = [], adapterId = '', showcasePose = '', showcaseCamera = null } = {}) {
    this.clear();
    const version = this.serial;

    const manager = createSafeLoadingManager();
    let resolveManager;
    let managerPending = false;
    const managerDone = new Promise(resolve => { resolveManager = resolve; });
    manager.onStart = () => { managerPending = true; };
    manager.onLoad = () => { resolveManager(); };
    manager.onError = () => {};

    onProgress?.('加载模型…', 72);
    const model = await new FBXLoader(manager).loadAsync(url, ev => {
      if (version !== this.serial) return;
      if (ev && ev.lengthComputable && ev.total > 0) {
        const ratio = Math.min(1, ev.loaded / ev.total);
        onProgress?.('加载模型…', Math.round(72 + ratio * 14));
      }
    });
    if (!managerPending) resolveManager();
    onProgress?.('加载贴图…', 90);
    await waitModelTexturesReady(model, managerDone);
    if (version !== this.serial) {
      releaseObject(model);
      return false;
    }

    this.preparing = true;
    try {
      this._setupModel(model, url, animate, { layerNames, materials, adapterId, showcasePose, showcaseCamera });
      this.previewTextures = textures;
      if (this.renderMode === 'toon' && rendererFor(adapterId).loadMaps) {
        onProgress?.('准备材质…', 94);
        const current = () => version === this.serial;
        const upload = textureUploader(this.renderer, current);
        const maps = this.loadVisibleMaps(this.renderMode, upload);
        // 只预编译当前可见网格，着色程序链接与图集解码并行。不要改变骨架父子关系。
        const visible = new THREE.Group();
        const base = new Set();
        model.traverseVisible(node => {
          if (!node.isMesh) return;
          visible.children.push(node);
          for (const mat of Array.isArray(node.material) ? node.material : [node.material]) {
            if (mat?.map?.image) base.add(mat.map);
          }
        });
        this.renderer.compile(visible, this.camera, this.scene);
        await Promise.all([maps, ...Array.from(base, upload)]);
        if (!current()) return false;
        onProgress?.('绘制首帧…', 99);
      }
    } finally {
      if (version === this.serial) this.preparing = false;
    }
    this.draw();
    this.report();
    return true;
  }

  _setupModel(model, url, animate, { layerNames, materials, adapterId, showcasePose, showcaseCamera }) {
    this.model = model;
    const profile = rendererFor(adapterId);
    if (adapterId !== this.adapterId) {
      this.adapterId = adapterId;
      if (this.backdropKey === 'stage') this.setBackdrop('stage', adapterId);
    }

    const { collected, hasHighDetailBody } = collectMeshes(model, profile, materials);
    // 部分 UI 预制体只有话筒等道具，不能代替当前外观的角色模型。
    if (showcasePose && !collected.some(n => n.isSkinnedMesh && !profile.isHelper(n)
        && !isLodProxyMesh(n) && /body|face|hair|head|torso/i.test(n.name))) {
      this.clear();
      throw new Error('展示模型没有可用的人物网格。');
    }
    this.lodOnlyWarning = !hasHighDetailBody && collected.some(node => isLodProxyMesh(node));

    // 默认仅关闭辅助投影/遮罩网格与低模代理，其余本体部件全部原生展示
    let meshIndex = 0;
    const overlays = new Map();
    for (const node of collected) {
      const helper = profile.isHelper(node, materials);
      const lodProxy = isLodProxyMesh(node);
      const defaultVisible = helper ? false : (lodProxy ? !hasHighDetailBody : true);
      node.visible = defaultVisible;
      const overlay = profile.overlayMaterials?.(node.material, node.name, materials);
      if (overlay) overlays.set(node, overlay);
      const rawMat = previewMaterial(profile, node, helper, materials, false, overlay);
      const toonMat = previewMaterial(profile, node, helper, materials, true, overlay);

      this.rawMaterials.set(node, rawMat);
      this.toonMaterials.set(node, toonMat);
      node.material = this.renderMode === 'toon'
        ? toonMat
        : ((this.renderMode === 'clay' || this.renderMode === 'clay_wireframe')
          ? this.clayMaterial
          : (this.renderMode === 'wireframe' ? this.wireMaterial : rawMat));

      const name = node.name || `Mesh_${meshIndex + 1}`;
      this.meshItems.push({
        index: meshIndex++,
        node,
        name,
        layer: classifyMeshLayer(name, helper, lodProxy),
        collectionId: 'col:main',
        collectionLabel: '主体模型',
        basePosition: node.position.clone(),
        baseQuaternion: node.quaternion.clone(),
        baseScale: node.scale.clone(),
        userOffset: new THREE.Vector3(),
        transformed: false,
        visible: node.visible,
        defaultVisible,
        isHelper: helper,
        isLodProxy: lodProxy,
        triangles: countTriangles(node.geometry),
      });
    }

    this.inPlaceGroup.position.set(0, 0, 0);
    this.stageAlignGroup.position.set(0, 0, 0);
    this.stageAlignGroup.quaternion.identity();
    this.stageAlignGroup.scale.set(1, 1, 1);
    this.stageAlignGroup.add(model);
    bindPreviewMeshes(model, profile.rig);
    alignModelInStage(model, this.stageAlignGroup);
    this.collections = buildMeshCollections(this.meshItems, model, profile, layerNames);
    this.rigBindings = indexRigBindings(model, this.meshItems, profile.rig);
    const toon = node => this.toonMaterials.get(node);
    this.rigHeads = bindRig(model, this.meshItems, profile, toon);
    this.surfacePass = profile.createSurfacePass?.(this.meshItems, this.rigHeads, toon);
    for (const [key, head] of this.rigHeads) {
      const eyes = (profile.rig || defaultRig).findEyes(model, key, head);
      if (eyes) this.eyePairs.set(key, eyes);
    }

    const { box } = computeBodyBounds(model);
    const height = Math.max(box.getSize(new THREE.Vector3()).y, 0.5);
    const primaryHead = this.rigHeads.get(profile.roots[0]);
    const headHeight = primaryHead?.getWorldPosition(this.tmpRootPos).y;
    this.modelHeight = headHeight > 0.3 ? Math.min(height, headHeight * 1.23) : height;

    for (const item of this.meshItems) {
      const src = item.node;
      // 可选材质叠层与对应网格共用骨架和可见性。
      const overlayMat = overlays.get(src);
      if (overlayMat) {
        this.materialOverlays.set(src, attachCloneOverlay(src, overlayMat, '__eye_shadow', 2));
      }
      if (item.isHelper || item.isLodProxy) continue;

      // 2) 白模+线框叠加层
      this.wireframeOverlays.set(src, attachCloneOverlay(src, this.clayWireMaterial, '__wire_overlay', 1));

      const outline = attachOutline(item, this.toonMaterials.get(src), profile, height);
      if (outline) this.outlineMeshes.set(src, outline);
    }

    this.setRenderMode(this.renderMode);

    this.skeletonHelper = new SimpleSkeletonHelper(model);
    this.skeletonHelper.visible = this.showSkeleton;
    this.scene.add(this.skeletonHelper);

    const clip = animate ? sanitizeMorphTracks(model.animations?.find(x => x.duration > 0 && x.tracks?.length)) : null;
    if (animate && !clip) {
      this.clear();
      throw new Error('当前 FBX 中没有可播放的动画轨道。');
    }

    this.rootBone = findPrimaryRootBone(model, profile);
    this.rootOffsetGroup = this.rootBone?.parent?.userData?.isRigOffsetGroup ? this.rootBone.parent : null;
    this._captureRestPose();
    if (clip) {
      this._uiCam.inUpgradeView = Boolean(showcasePose);
      this.motionCache.set(url, clip);
      this._activateClipDirect(clip);
    } else {
      this.mode = 'static';
      this._syncClipRigs(null);
      this._syncStowedMeshes();
    }

    if (this.meshItems.length === 0) {
      this.clear();
      throw new Error('当前模型没有可显示的网格。');
    }
    this.setCameraPreset('front');
    this._uiCam.profile = showcaseCamera;
    if (showcasePose) this._startShowcaseCamera(showcasePose);
  }

  updateMaterialMaps(textures) {
    this.previewTextures = textures || [];
    return this.loadVisibleMaps();
  }

  // 遮罩和法线只用于风格化渲染。打开隐藏图层时再补它独有的图集。
  loadVisibleMaps(mode = this.renderMode, upload = null) {
    if (!this.model || mode !== 'toon' || !this.previewTextures.length) return;
    const profile = rendererFor(this.adapterId);
    if (!profile.loadMaps) return;
    const version = this.serial;
    const current = () => version === this.serial;
    return loadSurfaceMaps(profile, this.meshItems, node => this.toonMaterials.get(node),
      this.previewTextures, this.materialTextures, current,
      upload || textureUploader(this.renderer, current, true));
  }

  _syncStowedMeshes() {
    const profile = rendererFor(this.adapterId);
    const check = checkStage(profile, this.activeClipTrackRoots, this.rigHeads);
    if (syncStowedMeshes(this.model, this.meshItems, this.rigHeads, this.modelHeight, check, this.tmpRootPos, profile.rig)) {
      this._syncOutlineVisibility();
      this.onVisibilityChanged?.();
    }
  }

  _captureRestPose() {
    this.restPoseNodes = [];
    this.restPoseMorphs = [];
    if (!this.model) return;
    this.model.traverse(node => {
      this.restPoseNodes.push({
        node,
        position: node.position.clone(),
        quaternion: node.quaternion.clone(),
        scale: node.scale.clone(),
      });
      if (node.isMesh && node.morphTargetInfluences?.length) {
        this.restPoseMorphs.push({
          influences: node.morphTargetInfluences,
          values: node.morphTargetInfluences.slice(),
        });
      }
    });
  }

  _restoreRestPose() {
    for (const rec of this.restPoseNodes) {
      rec.node.position.copy(rec.position);
      rec.node.quaternion.copy(rec.quaternion);
      rec.node.scale.copy(rec.scale);
    }
    for (const m of this.restPoseMorphs) {
      for (let i = 0; i < m.values.length; i++) {
        m.influences[i] = m.values[i];
      }
    }
    if (this.model) this.model.updateMatrixWorld(true);
  }

  _syncClipRigs(clip) {
    this.activeClipTrackRoots = (rendererFor(this.adapterId).rig || defaultRig).drivenRigs(clip);
    if (this.rigHeads.size > 1) {
      const primary = this.collections.find(c => c.bipName && this.activeClipTrackRoots.has(c.bipName));
      this.rootBone = primary?.rigGroup?.children[0] || findPrimaryRootBone(this.model, rendererFor(this.adapterId));
      this.rootOffsetGroup = this.rootBone?.parent?.userData?.isRigOffsetGroup ? this.rootBone.parent : null;
    }
    applyRigVisibility(this.meshItems, this.collections, this.activeClipTrackRoots);
    this._syncOutlineVisibility();
  }

  getCompanionActors(nextClip = false) {
    if (!this.collections || this.collections.length < 2) return [];
    const out = [];
    for (const col of this.collections) {
      if (!col.actorCode || !col.bipName) continue;
      if (!nextClip && this.companionActions.has(col.bipName)) continue;
      const driven = this.activeClipTrackRoots.has(col.bipName);
      const expressions = nextClip || (this._uiCam.inUpgradeView && driven);
      if (!expressions && (driven || !this.meshItems.some(m => m.ownerRig === col.bipName && m.manualVisibility))) continue;
      out.push({ actorCode: col.actorCode, bipName: col.bipName });
    }
    return out;
  }

  async _loadMotion(url, isCurrent) {
    if (!url) return null;
    const cached = this.motionCache.get(url);
    if (cached) {
      this.motionCache.delete(url);
      this.motionCache.set(url, cached);
      return cached;
    }
    const bytes = await new THREE.FileLoader(createSafeLoadingManager()).setResponseType('arraybuffer').loadAsync(url);
    if (!isCurrent()) return null;
    let clip;
    if (url.endsWith('.motion')) {
      clip = decodeMotion(bytes, this.model);
    } else {
      // 本地样例仍然使用 FBX。
      const manager = new THREE.LoadingManager().setURLModifier(() => EMPTY_IMAGE);
      const obj = new FBXLoader(manager).parse(bytes, '');
      clip = sanitizeMorphTracks(obj.animations?.find(x => x.duration > 0 && x.tracks?.length));
      releaseObject(obj);
    }
    if (!clip || clip.duration <= 0) return null;
    // 常规动作、转场和展示循环均按当前模型复用，换模型时 clear() 统一释放。
    if (this.motionCache.size >= 16) this.motionCache.delete(this.motionCache.keys().next().value);
    this.motionCache.set(url, clip);
    return clip;
  }

  // 所有叠加动作共用一套骨架归属和轨道冲突规则。
  _bindOverlay(key, clip) {
    if (!clip || this.companionActions.has(key)) return false;
    const driven = this.activeClipTrackRoots.has(key);
    if (driven && !this._uiCam.inUpgradeView) return false;
    const occupied = new Set(this.action.getClip().tracks.map(t => t.name));
    for (const action of this.companionActions.values()) {
      for (const track of action.getClip().tracks) occupied.add(track.name);
    }
    // 主动作可能只驱动同行者骨骼。此时仅补同一骨架缺失的表情，不重复绑定姿态。
    const tracks = overlayTracks(clip, key, this.rigBindings, occupied, driven, rendererFor(this.adapterId).rig);
    if (!tracks.length) return false;
    const overlay = new THREE.AnimationClip(`overlay_${key}`, clip.duration, tracks);
    this.companionActions.set(key, this.mixer.clipAction(overlay).play());
    return true;
  }

  async applyCompanionAnimation(animFbxUrl, layerKey, isCurrent = () => true) {
    if (!this.model || !this.mixer) return false;
    const main = this.action;
    const current = () => main === this.action && isCurrent();
    const clip = await this._loadMotion(animFbxUrl, current);
    if (!current() || !this._bindOverlay(layerKey, clip)) return false;
    this.mixer.setTime(this.time);
    this._applyInPlaceLock();
    this._syncStowedMeshes();
    this.draw();
    return true;
  }

  _activateClipDirect(clip, companionClips = []) {
    if (!this.model || !clip) return;
    // 同一模型共用混合器。先绑定新动作再释放旧动作，保留两者共用的骨骼和表情绑定。
    const previous = [this.action, ...this.companionActions.values()];
    this.mixer?.stopAllAction();
    this.companionActions.clear();
    // 新模型初次加载已处于静姿；换动作时先还原上一次驱动的局部变换。
    if (this.action) this._restoreRestPose();
    this._syncClipRigs(clip);
    this.inPlaceGroup.position.set(0, 0, 0);
    this.duration = clip.duration;
    this.time = 0;
    this.previous = null;
    this.mode = 'motion';
    this.mixer ??= new THREE.AnimationMixer(this.model);
    this.action = this.mixer.clipAction(clip);
    this.action.play();
    this._configureInPlaceForClip(clip);
    for (const layer of companionClips) this._bindOverlay(layer.key, layer.clip);
    for (const old of previous) {
      if (old && old !== this.action) this.mixer.uncacheAction(old.getClip());
    }
    this.mixer.setTime(0);
    this._applyInPlaceLock();
    this.model.updateMatrixWorld(true);
    this._syncStowedMeshes();
    this.playing = true;
  }

  async applyAnimation(animFbxUrl, isCurrent = () => true) {
    if (!this.model) return false;
    const version = this.serial;
    const current = () => version === this.serial && isCurrent();
    const clip = await this._loadMotion(animFbxUrl, current);
    if (!current()) return false;
    if (!clip) {
      throw new Error('所选动作没有可用骨骼轨道。');
    }

    this._singleShotNext = null;
    if (this._uiCam.inUpgradeView) {
      this.exitShowcaseCamera(false);
    }
    this._activateClipDirect(clip);
    this.draw();
    this.report();
    return true;
  }

  /**
   * 独立养成展示台状态切换：先播放一次过渡动作（若有）并推拉镜头至目标机位，结束时无缝接入目标循环待机。
   */
  async playShowcaseSequence({
    transUrl = '',
    loopUrl = '',
    companionTransUrls = [],
    companionLoopUrls = [],
    fromTab = '',
    toTab = 'detail',
    camera = null,
    immediate = false,
    isCurrent = () => true,
    onLoopStart = null,
  } = {}) {
    if (!this.model || !loopUrl) return false;
    const version = this.serial;
    const current = () => version === this.serial && isCurrent();
    const loadClip = url => this._loadMotion(url, current);
    const loadCompanionList = list => Promise.all(
      (list || []).filter(item => item?.url && item?.key).map(async item => ({
        key: item.key,
        clip: await loadClip(item.url).catch(() => null),
      })),
    );

    const needTrans = Boolean(transUrl && transUrl !== loopUrl);
    const [transClip, loopClip, compTrans, compLoop] = await Promise.all([
      needTrans ? loadClip(transUrl).catch(() => null) : null,
      loadClip(loopUrl),
      needTrans ? loadCompanionList(companionTransUrls) : Promise.resolve([]),
      loadCompanionList(companionLoopUrls),
    ]);
    if (!current()) return false;
    if (!loopClip) throw new Error('所选展示动作没有可用骨骼轨道。');

    const cam = this._uiCam;
    const previous = cam.inUpgradeView && cam.to === fromTab ? this._cameraPose() : null;
    if (!cam.inUpgradeView) this.resetMeshesVisibility();
    cam.inUpgradeView = true;
    cam.profile = camera;
    // 先采样目标循环首帧，避免转场中退场的骨架把机位带到地面以下。
    this._activateClipDirect(loopClip, compLoop);
    const end = this._computeUpgradeCamPose(toTab);
    let start = null;
    if (transClip) {
      this._activateClipDirect(transClip, compTrans);
      if (!immediate && toTab !== 'select') start = previous || this._computeUpgradeCamPose(fromTab);
    }
    this._singleShotNext = transClip ? { clip: loopClip, companionClips: compLoop, toTab, onLoopStart } : null;
    this._startShowcaseCamera(toTab, start, end);

    this.draw();
    this.report();
    return { transitioning: Boolean(transClip) };
  }

  exitShowcaseCamera(immediate = false) {
    this._singleShotNext = null;
    if (!this._uiCam) return;
    const needReset = this._uiCam.inUpgradeView && !this._uiCam.userOverride;
    this._uiCam.inUpgradeView = false;
    this._uiCam.userOverride = false;
    this._uiCam.isTransition = false;
    this._uiCam.startPose = null;
    this._uiCam.endPose = null;
    this._uiCam.profile = null;
    this._uiCam.roll = 0;
    if (needReset) {
      this._uiCam.mode = 'reset';
      this._uiCam.active = !immediate;
      if (immediate) this.setCameraPreset('front');
    } else {
      this._uiCam.active = false;
    }
  }

  /**
   * 精确分析当前动画的真实世界空间水平位移：
   * 1. 先在 Rest Pose 下记录主蒙皮根骨的世界水平中心，避免首帧自带位移的动作跳位；
   * 2. 仅当 Root / Bone_Root 是当前主蒙皮根骨的真实祖先时才检查，避免误锁并列无蒙皮兄弟 Root；
   * 3. 通过 AnimationMixer 在整段动画均匀采样 20 帧直接评估世界 (X, Z) 跨度与首帧偏移。
   */
  _configureInPlaceForClip(clip) {
    this.inPlaceGroup.position.set(0, 0, 0);
    this.inPlaceGroup.updateMatrixWorld(true);
    this.inPlaceRootNode = null;
    this.inPlaceActive = false;
    // 展示动作使用统一的舞台坐标，锁定离场角色的位移会拖走整组。
    if (this._uiCam.inUpgradeView || !this.model || !clip?.tracks?.length || !this.mixer) return;

    const restCoords = new Map();
    const candidates = [];
    for (const rootName of (rendererFor(this.adapterId).rig || defaultRig).motionRoots) {
      const node = this.model.getObjectByName(rootName);
      if (node && (!this.rootBone || isAncestorNode(node, this.rootBone))) {
        candidates.push(node);
      }
    }
    if (this.rootBone) candidates.push(this.rootBone);

    // 启动混合器前已经恢复了静姿，不要在采样后覆盖恒定轨道。
    const pos = new THREE.Vector3();
    for (const node of candidates) {
      node.getWorldPosition(pos);
      const userOff = node === this.rootBone
        ? this.collections.find(c => c.rigGroup === this.rootOffsetGroup)?.userOffset
        : null;
      restCoords.set(node, {
        x: pos.x - (userOff ? userOff.x : 0),
        z: pos.z - (userOff ? userOff.z : 0),
      });
    }

    const duration = Math.max(0.001, Number(clip.duration) || 0.001);
    const sampleCount = 20;
    const stats = new Map(candidates.map(node => [node, {
      minX: Infinity, maxX: -Infinity, minZ: Infinity, maxZ: -Infinity, firstOffset: 0,
    }]));

    for (let i = 0; i <= sampleCount; i++) {
      const t = (duration * i) / sampleCount;
      this.mixer.setTime(t);
      this.model.updateMatrixWorld(true);
      for (const node of candidates) {
        node.getWorldPosition(pos);
        const userOff = node === this.rootBone
          ? this.collections.find(c => c.rigGroup === this.rootOffsetGroup)?.userOffset
          : null;
        const wx = pos.x - (userOff ? userOff.x : 0);
        const wz = pos.z - (userOff ? userOff.z : 0);
        const st = stats.get(node);
        if (wx < st.minX) st.minX = wx;
        if (wx > st.maxX) st.maxX = wx;
        if (wz < st.minZ) st.minZ = wz;
        if (wz > st.maxZ) st.maxZ = wz;
        if (i === 0) {
          const rest = restCoords.get(node);
          st.firstOffset = Math.hypot(wx - rest.x, wz - rest.z);
        }
      }
    }

    // 优先检查作为主骨骼祖先的 Root / Bone_Root（阈值 0.03m），再检查主蒙皮根骨（阈值 0.18m 跨度或 0.20m 首帧偏离）
    for (const node of candidates) {
      const st = stats.get(node);
      const worldSpanXZ = Math.hypot(st.maxX - st.minX, st.maxZ - st.minZ);
      const isAncestorRoot = node !== this.rootBone;
      const threshold = isAncestorRoot ? 0.03 : 0.18;
      if (worldSpanXZ > threshold || st.firstOffset > 0.20) {
        this.inPlaceRootNode = node;
        this.inPlaceActive = true;
        const rest = restCoords.get(node);
        this.rootRestXZ.set(rest.x, rest.z);
        break;
      }
    }

    this.mixer.setTime(0);
  }

  clearAnimation() {
    if (!this.model) return;
    this.mixer?.stopAllAction();
    this.mixer = null;
    this._singleShotNext = null;
    this.companionActions.clear();
    this.activeClipTrackRoots.clear();
    this.inPlaceRootNode = null;
    this.inPlaceActive = false;
    this.action = null;
    this.playing = false;
    this.time = 0;
    this.duration = 0;
    this.previous = null;
    this.mode = 'static';
    this.inPlaceGroup.position.set(0, 0, 0);
    this.inPlaceGroup.updateMatrixWorld(true);
    this._restoreRestPose();
    this.exitShowcaseCamera(false);
    this._syncClipRigs(null);
    this._syncStowedMeshes();
    this.draw();
    this.report();
  }

  _applyInPlaceLock() {
    if (!this.model || this.mode !== 'motion') return;
    if (!this.lockInPlace || !this.inPlaceActive || !this.inPlaceRootNode) {
      if (this.inPlaceGroup.position.lengthSq() > 1e-10) {
        this.inPlaceGroup.position.set(0, 0, 0);
        this.inPlaceGroup.updateMatrixWorld(true);
      }
      return;
    }
    this.inPlaceGroup.position.set(0, 0, 0);
    this.inPlaceGroup.updateMatrixWorld(true);
    this.inPlaceRootNode.getWorldPosition(this.tmpRootPos);
    const userOff = this.inPlaceRootNode === this.rootBone
      ? this.collections.find(c => c.rigGroup === this.rootOffsetGroup)?.userOffset
      : null;
    const animX = this.tmpRootPos.x - (userOff ? userOff.x : 0);
    const animZ = this.tmpRootPos.z - (userOff ? userOff.z : 0);
    this.inPlaceGroup.position.set(
      this.rootRestXZ.x - animX,
      0,
      this.rootRestXZ.y - animZ,
    );
    this.inPlaceGroup.updateMatrixWorld(true);
  }

  setCameraPreset(preset = 'front') {
    if (!this.model) return;
    if (this._uiCam) {
      this._uiCam.active = false;
      this._uiCam.inUpgradeView = false;
      this._uiCam.userOverride = false;
    }
    this.resize();
    const { box } = computeBodyBounds(this.model);
    const center = box.getCenter(new THREE.Vector3());
    const size = box.getSize(new THREE.Vector3());
    const baseDist = Math.max(size.y, size.x / Math.max(0.4, this.camera.aspect), size.z) * 2.42;
    if (this._uiCam) {
      this._uiCam.defaultDist = baseDist;
      this._uiCam.defaultCenter.copy(center);
    }

    let target = center.clone();
    let offset = new THREE.Vector3(0, baseDist * 0.04, baseDist);

    if (preset === 'left') {
      offset = new THREE.Vector3(-baseDist, baseDist * 0.04, 0);
    } else if (preset === 'right' || preset === 'side') {
      offset = new THREE.Vector3(baseDist, baseDist * 0.04, 0);
    } else if (preset === 'back') {
      offset = new THREE.Vector3(0, baseDist * 0.04, -baseDist);
    } else if (preset === 'top') {
      offset = new THREE.Vector3(0, baseDist * 1.05, baseDist * 0.08);
    } else if (preset === 'bottom') {
      offset = new THREE.Vector3(0, -baseDist * 1.05, baseDist * 0.08);
    } else if (preset === 'face') {
      const face = computeFaceTarget(this.model, box, this.rigHeads, rendererFor(this.adapterId).rig);
      target = face.center;
      offset = new THREE.Vector3(0, face.dist * 0.02, face.dist);
    }

    if (Math.abs(this.camera.fov - 30) > 0.05) {
      this.camera.fov = 30;
    }
    this.controls.target.copy(target);
    this.camera.position.copy(target).add(offset);
    this.camera.near = Math.max(0.001, baseDist * 0.002);
    this.camera.far = Math.max(1000, baseDist * 50);
    this.camera.updateProjectionMatrix();
    this.controls.minDistance = Math.max(0.08, baseDist * 0.04);
    this.controls.maxDistance = baseDist * 10;
    if (this.floor) {
      this.floor.position.set(center.x, Math.min(0, box.min.y) - 0.015, center.z);
    }
    if (this.stageFloor) {
      this.stageFloor.position.set(center.x, Math.min(0, box.min.y) - 0.015, center.z);
      rendererFor(this.adapterId).placeFloor?.(this.stageFloor, box, this.model);
    }
    this.controls.update();
    this.draw();
  }

  _cameraPose() {
    return { position: this.camera.position.clone(), target: this.controls.target.clone(), fov: this.camera.fov, roll: this._uiCam.roll || 0 };
  }

  captureView() {
    return {
      ...this._cameraPose(), playing: this.playing, time: this.time,
      transforms: this.hasMovedMeshes() ? this._captureAllTransformsSnapshot() : null,
      layers: this.meshItems.map(({ manualVisibility, formVisible }) => ({ manualVisibility, formVisible })),
    };
  }

  restoreView(view) {
    if (!view || !this.model) return;
    this._uiCam.active = false;
    this._uiCam.inUpgradeView = false;
    for (const item of this.meshItems) Object.assign(item, view.layers[item.index]);
    applyRigVisibility(this.meshItems, this.collections, this.activeClipTrackRoots);
    this._syncOutlineVisibility();
    this._restoreAllTransformsSnapshot(view.transforms);
    this.setPlaying(view.playing);
    this.seek(view.time);
    this.controls.target.copy(view.target);
    this.camera.position.copy(view.position);
    this.camera.fov = view.fov;
    this.camera.updateProjectionMatrix();
    this.draw();
  }

  _startShowcaseCamera(tab, startPose = null, endPose = this._computeUpgradeCamPose(tab)) {
    Object.assign(this._uiCam, {
      mode: 'preset', inUpgradeView: true, active: true, userOverride: false,
      to: tab, isTransition: Boolean(startPose), startPose, endPose,
      scale: frameScale(this.camera.aspect),
      seconds: shotNumber(this._uiCam.profile?.[tab]?.seconds, 0.8, 0.05, 5),
    });
    this._updateUpgradeCamera(Infinity);
  }

  _computeUpgradeCamPose(tab) {
    return rendererFor(this.adapterId).showcasePose?.(this, tab) ?? this._cameraPose();
  }

  _updateUpgradeCamera(delta) {
    const camState = this._uiCam;
    if (!camState?.active || camState.userOverride || !this.model) return;
    let desired;
    if (camState.mode === 'reset') {
      desired = this._computeUpgradeCamPose('default');
    } else {
      const scale = frameScale(this.camera.aspect);
      if (camState.scale !== scale) {
        for (const pose of [camState.startPose, camState.endPose]) {
          if (pose) pose.position.sub(pose.target).multiplyScalar(scale / camState.scale).add(pose.target);
        }
        camState.scale = scale;
      }
      desired = camState.endPose;
      if (camState.isTransition && this.duration > 0) {
        const t = THREE.MathUtils.smoothstep(this.time, 0, Math.min(this.duration, camState.seconds));
        if (t < 1) desired = orbitShot(camState.startPose, desired, t);
      }
    }
    camState.roll = desired.roll || 0;
    const alpha = camState.mode === 'reset' ? 1 - Math.exp(-Math.max(0.001, delta) * 7.5) : 1;
    this.controls.target.lerp(desired.target, alpha);
    this.camera.position.lerp(desired.position, alpha);
    if (Math.abs(this.camera.fov - desired.fov) > 0.02) {
      this.camera.fov = THREE.MathUtils.lerp(this.camera.fov, desired.fov, alpha);
      this.camera.updateProjectionMatrix();
    }
    if (
      camState.mode === 'reset'
      && this.camera.position.distanceTo(desired.position) < 0.004
      && this.controls.target.distanceTo(desired.target) < 0.004
      && Math.abs(this.camera.fov - desired.fov) < 0.05
    ) {
      this.controls.target.copy(desired.target);
      this.camera.position.copy(desired.position);
      this.camera.fov = desired.fov;
      this.camera.updateProjectionMatrix();
      camState.active = false;
    }
  }

  /**
   * 静默按 3/4 侧面全身视图（或当前视角）截取 3D 卡片封面并立即还原视口状态。
   */
  _renderScene() {
    if (this.renderMode === 'toon') this.surfacePass?.render(this.renderer, this.scene, this.camera);
    this.renderer.render(this.scene, this.camera);
  }

  captureThumbnail(width = 320, height = 440, useCurrentCamera = false, shaderMode = this.renderMode) {
    if (!this.model) return null;
    const savedMode = this.renderMode;
    const savedPos = this.camera.position.clone();
    const savedTarget = this.controls.target.clone();
    const savedAspect = this.camera.aspect;
    const savedFov = this.camera.fov;
    const savedGrid = this.floor ? this.floor.visible : false;
    const savedSkel = this.skeletonHelper ? this.skeletonHelper.visible : false;
    const savedGizmo = this.moveGizmo ? this.moveGizmo.visible : false;
    const savedBg = this.scene.background ? this.scene.background.clone() : null;
    const savedW = this.frame.clientWidth;
    const savedH = this.frame.clientHeight;

    try {
      if (shaderMode !== savedMode) this._applyRenderMode(shaderMode);
      if (this.floor) this.floor.visible = false;
      if (this.skeletonHelper) this.skeletonHelper.visible = false;
      if (this.moveGizmo) this.moveGizmo.visible = false;
      for (const s of this.selectionOutlines.values()) s.visible = false;
      this.scene.background = new THREE.Color('#16181e');

      this.renderer.setSize(width, height, false);
      this.camera.aspect = width / height;

      if (!useCurrentCamera) {
        const shot = computePortraitShot(this.model, width / height, 'side34');
        this.camera.fov = 28;
        this.camera.position.copy(shot.position);
        this.camera.lookAt(shot.target);
      }
      this.camera.updateProjectionMatrix();
      this._renderScene();
      return encodeCanvasImage(this.renderer.domElement);
    } finally {
      if (this.floor) this.floor.visible = savedGrid;
      if (this.skeletonHelper) this.skeletonHelper.visible = savedSkel;
      if (this.moveGizmo) this.moveGizmo.visible = savedGizmo;
      if (this.renderMode !== savedMode) this._applyRenderMode(savedMode);
      else this._syncOutlineVisibility();
      if (savedBg) this.scene.background = savedBg;
      if (savedW && savedH) this.renderer.setSize(savedW, savedH, false);
      this.camera.fov = savedFov;
      this.camera.aspect = savedAspect;
      this.camera.position.copy(savedPos);
      this.controls.target.copy(savedTarget);
      this.camera.updateProjectionMatrix();
      this.controls.update();
      this.draw();
    }
  }

  draw() {
    if (this.suspended || this.preparing) return;
    if (this.frame.clientWidth && this.frame.clientHeight) {
      this.controls.update();
      if (this._uiCam.active && this._uiCam.roll) this.camera.rotateZ(this._uiCam.roll);
      if (this.skeletonHelper && this.showSkeleton) {
        this.skeletonHelper.update();
      }
      if (this.moveGizmo?.visible) {
        const dist = Math.max(0.3, this.camera.position.distanceTo(this.moveGizmo.position));
        this.moveGizmo.scale.setScalar(dist * GIZMO_SCALE_FACTOR);
      }
      this._renderScene();
      this._drawAxisGizmo();
    }
  }

  tick(now) {
    if (this.suspended || this.preparing) {
      this.previous = null;
      return;
    }
    const delta = this.previous === null ? 0 : Math.min(0.08, (now - this.previous) / 1000);
    this.previous = now;
    if (!this.frame.clientWidth || !this.frame.clientHeight) return;

    if (this.playing && this.duration > 0) {
      const nextTime = this.time + delta * this.speed;
      if (this._singleShotNext && nextTime >= this.duration) {
        const pending = this._singleShotNext;
        this._singleShotNext = null;
        this._activateClipDirect(pending.clip, pending.companionClips || []);
        if (this._uiCam) {
          this._uiCam.isTransition = false;
          this._uiCam.startPose = null;
          this._uiCam.to = pending.toTab;
        }
        pending.onLoopStart?.(pending.clip);
      } else {
        this.time = nextTime % this.duration;
        this.mixer.setTime(this.time);
        this._applyInPlaceLock();
        this._syncStowedMeshes();
      }
    }
    this._updateUpgradeCamera(delta || 1 / 60);
    this.draw();
    if (this.playing && (!this.lastReport || now - this.lastReport > 45)) {
      this.lastReport = now;
      this.report();
    }
  }

  seek(value) {
    if (!this.mixer) return;
    this.time = Math.max(0, Math.min(Number(value), this.duration));
    this.mixer.setTime(this.time);
    this._applyInPlaceLock();
    this._syncStowedMeshes();
    this._updateUpgradeCamera(1 / 12);
    this.draw();
    this.report();
  }

  stepFrame(dir = 1) {
    if (!this.mixer || !this.duration) return;
    this.playing = false;
    const step = 1 / 60;
    const next = (this.time + dir * step + this.duration) % this.duration;
    this.seek(next);
  }

  setPlaying(flag) {
    if (!this.mixer) return;
    this.playing = Boolean(flag);
    this.previous = null;
    this.report();
  }

  toggle() {
    this.setPlaying(!this.playing);
  }

  setSpeed(value) {
    this.speed = Number(value) || 1;
  }

  resetPose() {
    if (!this.mixer) return;
    this.playing = false;
    this.seek(0);
  }

  dispose() {
    this.suspended = true;
    this.renderer.setAnimationLoop(null);
    this.clear();
    this._disposeStageBackdrop();
    if (this.floor) {
      this.scene.remove(this.floor);
      this.floor.geometry?.dispose?.();
      this.floor.material?.dispose?.();
      this.floor = null;
    }
    if (this.moveGizmo) {
      this.scene.remove(this.moveGizmo);
      releaseObject(this.moveGizmo);
      this.moveGizmo = null;
    }
    const dom = this.renderer.domElement;
    dom.removeEventListener('pointerdown', this._onPointerDown, true);
    if (this._axisCanvas) this._axisCanvas.removeEventListener('click', this._onAxisClick);
    window.removeEventListener('pointermove', this._onPointerMove);
    window.removeEventListener('pointerup', this._onPointerUp);
    window.removeEventListener('pointercancel', this._onPointerUp);
    window.removeEventListener('keydown', this._onKeyDown);
    this.sizeWatch.disconnect();
    this.controls.dispose();
    this.clayMaterial.dispose();
    this.clayWireMaterial.dispose();
    this.wireMaterial.dispose();
    this.renderer.renderLists?.dispose?.();
    this.renderer.forceContextLoss?.();
    this.renderer.dispose();
    dom.remove();
  }
}
