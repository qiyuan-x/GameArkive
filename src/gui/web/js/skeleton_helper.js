import * as THREE from 'three';

export class SimpleSkeletonHelper extends THREE.Group {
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
