import { ignoreShortcut, modalOpen } from './api.js';
import * as THREE from 'three';
import { MToonMaterial, MToonMaterialOutlineWidthMode } from '@pixiv/three-vrm-materials-mtoon';

export const GIZMO_SCALE_FACTOR = 0.07;
const MAX_UNDO_STEPS = 50;

export function createTransformGizmo() {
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

export class TransformGizmo {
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
    if (this.suspended || modalOpen() || ignoreShortcut(ev)) return;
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
        this.requestRender();
        ev.stopPropagation();
        ev.preventDefault();
        return;
      }
    }

    // 记录左键按下位置，若未拖动镜头（位移 < 5px）则在松手时直接选中点击到的 3D 部件
    this._pickDown = { x: ev.clientX, y: ev.clientY };
  }

  _handleGizmoPointerMove(ev) {
    if (!this._dragState || this.suspended) return;
    const ndc = this._pointerToNdc(ev);
    this._lastPointerNdc.copy(ndc);
    this._lastClient = { x: ev.clientX, y: ev.clientY };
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
    const q = this.camera.quaternion;
    const last = this._axisView;
    const width = this.frame.clientWidth, height = this.frame.clientHeight;
    if (last && last.q.equals(q) && last.width === width && last.height === height &&
        last.w === canvas.width && last.h === canvas.height && last.theme === this.backdropKey) return;
    this._axisView = { q: q.clone(), width, height, w: canvas.width, h: canvas.height, theme: this.backdropKey };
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
}
