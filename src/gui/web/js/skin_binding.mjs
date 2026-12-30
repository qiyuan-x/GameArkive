import * as THREE from 'three';
import { defaultRig } from './rig_binding.mjs';

const _pos = new THREE.Vector3();
const _quat = new THREE.Quaternion();
const _boneScale = new THREE.Vector3();
const _invScale = new THREE.Vector3();
const _bindPos = new THREE.Vector3();
const _bindQuat = new THREE.Quaternion();
const _bindScale = new THREE.Vector3();
const _bindMat = new THREE.Matrix4();

function repairPermutedBones(bones, boneInverses, strategy) {
  const n = bones.length;
  if (n < 2) return;

  const bonePos = new Array(n);
  const boneQuat = new Array(n);
  const bindPos = new Array(n);
  const bindQuat = new Array(n);
  const mismatched = [];

  for (let i = 0; i < n; i++) {
    const bone = bones[i];
    const inv = boneInverses[i];
    if (!bone || !inv) continue;

    const bp = new THREE.Vector3();
    const bq = new THREE.Quaternion();
    bone.matrixWorld.decompose(bp, bq, _boneScale);
    bonePos[i] = bp;
    boneQuat[i] = bq;

    if (Math.abs(inv.determinant()) < 1e-12) continue;
    _bindMat.copy(inv).invert();
    const tp = new THREE.Vector3();
    const tq = new THREE.Quaternion();
    _bindMat.decompose(tp, tq, _bindScale);
    bindPos[i] = tp;
    bindQuat[i] = tq;

    if (bp.distanceTo(tp) > 0.015) {
      mismatched.push(i);
    }
  }

  if (mismatched.length < 2) return;

  // 仅当同一网格内存在多个骨骼的绑定矩阵彼此精准一一对应（如索引整体错位）时，才还原其真实骨骼映射
  const rigs = bones.map(strategy.rigOf);
  const candidates = [];
  for (const i of mismatched) {
    if (!bindPos[i] || !bindQuat[i]) continue;
    for (const j of mismatched) {
      if (i === j || rigs[i] !== rigs[j] || !bonePos[j] || !boneQuat[j]) continue;
      const dist = bindPos[i].distanceTo(bonePos[j]);
      if (dist > 0.008) continue;
      const qDot = Math.abs(bindQuat[i].dot(boneQuat[j]));
      if (qDot < 0.985) continue;
      candidates.push({ i, j, score: dist + (1 - qDot) * 0.1 });
    }
  }
  if (candidates.length < 2) return;

  candidates.sort((a, b) => a.score - b.score);
  const assignedI = new Set();
  const usedJ = new Set();
  const remap = new Map();
  for (const c of candidates) {
    if (assignedI.has(c.i) || usedJ.has(c.j)) continue;
    assignedI.add(c.i);
    usedJ.add(c.j);
    remap.set(c.i, c.j);
  }

  if (remap.size < 2) return;
  const origBones = bones.slice();
  // 只允许闭合置换。部分匹配会使同一骨骼被重复绑定，丢掉未匹配的关节。
  for (const start of remap.keys()) {
    const chain = [];
    let i = start;
    while (remap.has(i)) {
      chain.push(i);
      const next = remap.get(i);
      remap.delete(i);
      i = next;
    }
    if (i !== start) continue;
    chain.forEach((index, k) => { bones[index] = origBones[chain[(k + 1) % chain.length]]; });
  }
}

// AnimeStudio FBX exports contain mesh-local vertices and usable joint inverses.
// FBXLoader can use a differently oriented Pose matrix for the mesh. Use the
// resolved mesh transform instead without recalculating the joint inverses,
// while repairing permuted bone arrays (e.g. shifted m_Bones vs m_BindPose)
// and degenerate hidden bones whose bind-pose scale (e.g. 0.005) mismatches
// the node's rest scale (1.0).
export function bindPreviewMeshes(model, strategy = defaultRig) {
  // 切换模型后，舞台可能仍缓存上一角色的世界矩阵。绑定前先刷新父级。
  model.parent?.updateWorldMatrix(true, false);
  model.updateMatrixWorld(true);
  model.traverse(mesh => {
    if (mesh.isSkinnedMesh && mesh.skeleton) {
      const { bones, boneInverses } = mesh.skeleton;
      if (bones && boneInverses && bones.length === boneInverses.length) {
        repairPermutedBones(bones, boneInverses, strategy);
        for (let i = 0; i < bones.length; i++) {
          const bone = bones[i];
          const inv = boneInverses[i];
          if (!bone || !inv) continue;
          bone.matrixWorld.decompose(_pos, _quat, _boneScale);
          inv.decompose(_pos, _quat, _invScale);
          const maxInv = Math.max(Math.abs(_invScale.x), Math.abs(_invScale.y), Math.abs(_invScale.z));
          const maxNet = Math.max(
            Math.abs(_boneScale.x * _invScale.x),
            Math.abs(_boneScale.y * _invScale.y),
            Math.abs(_boneScale.z * _invScale.z),
          );
          if (!Number.isFinite(maxNet) || (maxInv > 20 && maxNet > 10)) {
            inv.copy(bone.matrixWorld).invert();
          }
        }
      }
      mesh.bind(mesh.skeleton, mesh.matrixWorld);
      mesh.boundingBox = null;
      mesh.boundingSphere = null;
      // The camera follows the character, while animated vertices can move
      // outside the mesh's cached rest-pose sphere.
      mesh.frustumCulled = false;
    }
  });
}
