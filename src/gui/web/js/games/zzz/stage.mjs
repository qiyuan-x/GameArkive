export function drawStage(ctx, w, h) {
  const grad = ctx.createLinearGradient(0, 0, w, h);
  grad.addColorStop(0, '#171920');
  grad.addColorStop(0.55, '#101218');
  grad.addColorStop(1, '#090a0e');
  ctx.fillStyle = grad;
  ctx.fillRect(0, 0, w, h);

  // 绝区零斜向工业网格与低调大片字样暗纹
  ctx.save();
  ctx.translate(w * 0.5, h * 0.5);
  ctx.rotate(-0.18);
  ctx.strokeStyle = 'rgba(255, 255, 255, 0.03)';
  ctx.lineWidth = 1;
  for (let x = -w; x < w; x += 22) {
    ctx.beginPath();
    ctx.moveTo(x, -h);
    ctx.lineTo(x, h);
    ctx.stroke();
  }
  ctx.fillStyle = 'rgba(255, 255, 255, 0.035)';
  ctx.font = '900 138px sans-serif';
  ctx.textAlign = 'center';
  ctx.fillText('ZENLESS ZONE ZERO', -40, -100);
  ctx.fillText('NEW ERIDU // AGENT', 60, 120);
  ctx.restore();
}
