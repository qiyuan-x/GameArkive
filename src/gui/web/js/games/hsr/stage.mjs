import * as THREE from 'three';

export function drawStage(ctx, w, h) {
  const grad = ctx.createRadialGradient(w * 0.5, h * 0.48, 30, w * 0.5, h * 0.5, w * 0.72);
  grad.addColorStop(0, '#2b3662');
  grad.addColorStop(0.45, '#19213e');
  grad.addColorStop(1, '#0b0e1c');
  ctx.fillStyle = grad;
  ctx.fillRect(0, 0, w, h);

  // 淡紫蓝星云
  const neb = ctx.createRadialGradient(w * 0.25, h * 0.42, 10, w * 0.28, h * 0.44, w * 0.38);
  neb.addColorStop(0, 'rgba(130, 112, 200, 0.20)');
  neb.addColorStop(1, 'rgba(20, 26, 52, 0)');
  ctx.fillStyle = neb;
  ctx.fillRect(0, 0, w, h);

  // 确定性伪随机多层星点
  let seed = 20261213;
  const nextRand = () => {
    seed = (seed * 1664525 + 1013904223) >>> 0;
    return seed / 4294967296;
  };
  for (let i = 0; i < 280; i++) {
    const sx = nextRand() * w;
    const sy = nextRand() * h * 0.86;
    const sr = 0.35 + nextRand() * 0.82;
    const sa = 0.18 + nextRand() * 0.55;
    ctx.fillStyle = `rgba(225, 236, 255, ${sa.toFixed(2)})`;
    ctx.beginPath();
    ctx.arc(sx, sy, sr, 0, Math.PI * 2);
    ctx.fill();
  }
  const bottomGlow = ctx.createLinearGradient(0, h * 0.72, 0, h);
  bottomGlow.addColorStop(0, 'rgba(130, 160, 225, 0)');
  bottomGlow.addColorStop(0.55, 'rgba(155, 185, 240, 0.28)');
  bottomGlow.addColorStop(1, 'rgba(90, 110, 165, 0.55)');
  ctx.fillStyle = bottomGlow;
  ctx.fillRect(0, h * 0.72, w, h * 0.28);
}

export function createFloor() {
  const canvas = document.createElement?.('canvas');
  const ctx = canvas?.getContext?.('2d');
  if (!canvas || !ctx) return null;
  const size = 1024;
  canvas.width = size;
  canvas.height = size;
  const cx = size / 2;
  const cy = size / 2;

  const radial = ctx.createRadialGradient(cx, cy, 12, cx, cy, size * 0.48);
  radial.addColorStop(0, 'rgba(240, 246, 255, 0.72)');
  radial.addColorStop(0.28, 'rgba(182, 206, 255, 0.42)');
  radial.addColorStop(0.68, 'rgba(128, 152, 224, 0.16)');
  radial.addColorStop(1, 'rgba(90, 110, 180, 0)');
  ctx.fillStyle = radial;
  ctx.fillRect(0, 0, size, size);

  ctx.strokeStyle = 'rgba(225, 240, 255, 0.65)';
  ctx.lineWidth = 2.5;
  ctx.beginPath();
  ctx.arc(cx, cy, size * 0.34, 0, Math.PI * 2);
  ctx.stroke();

  ctx.strokeStyle = 'rgba(245, 250, 255, 0.85)';
  ctx.lineWidth = 3.2;
  ctx.setLineDash([42, 26]);
  ctx.beginPath();
  ctx.arc(cx, cy, size * 0.41, 0, Math.PI * 2);
  ctx.stroke();

  const stage = ctx.getImageData(0, 0, size, size);
  const tex = new THREE.CanvasTexture(canvas);
  tex.colorSpace = THREE.SRGBColorSpace;
  const geom = new THREE.CircleGeometry(1, 96);
  geom.rotateX(-Math.PI / 2);
  const mat = new THREE.MeshBasicMaterial({
    map: tex,
    transparent: true,
    depthWrite: false,
    side: THREE.DoubleSide,
  });
  const disc = new THREE.Mesh(geom, mat);
  disc.name = '__hsr_stage_floor__';
  disc.userData.contact = points => {
    ctx.putImageData(stage, 0, 0);
    for (const p of points) {
      const x = cx * (1 + p.x), y = cy * (1 + p.z);
      const gradient = ctx.createRadialGradient(x, y, 0, x, y, size * 0.095);
      gradient.addColorStop(0, 'rgba(5, 8, 28, 0.90)');
      gradient.addColorStop(0.35, 'rgba(10, 14, 40, 0.62)');
      gradient.addColorStop(1, 'rgba(16, 22, 48, 0)');
      ctx.fillStyle = gradient;
      ctx.fillRect(0, 0, size, size);
    }
    tex.needsUpdate = true;
  };
  disc.renderOrder = -1;
  return disc;
}

export function placeFloor(floor, box, model) {
  const height = Math.max(0.1, box.max.y - box.min.y);
  floor.scale.setScalar(height * 1.08);
  floor.position.y = box.min.y - height * 0.001;
  floor.position.z = THREE.MathUtils.clamp(0, box.min.z, box.max.z);
  const feet = ['Ankle_L', 'Ankle_R'].map(name => model.getObjectByName(name)).filter(Boolean);
  const points = feet.map(b => b.getWorldPosition(new THREE.Vector3()).sub(floor.position).divideScalar(floor.scale.x));
  for (const p of points) p.z += 0.035;
  floor.userData.contact(points.length ? points : [new THREE.Vector3()]);
}

export function fitStage(texture, aspect) {
  const ratio = aspect / (texture.image.width / texture.image.height);
  texture.repeat.set(Math.min(1, ratio), Math.min(1, 1 / ratio));
  texture.offset.set((1 - texture.repeat.x) * 0.5, (1 - texture.repeat.y) * 0.5);
}
