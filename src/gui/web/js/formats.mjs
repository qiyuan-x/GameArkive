// 预览轨道不是导出格式。分开核对宿主操作和内核声明。
export function supports(formats, operation, format) {
  const entries = formats?.[operation];
  return Array.isArray(entries) && entries.includes(format);
}

export function canExport(formats, format) {
  const operation = { fbx: 'model', glb: 'model', 'fbx-animation': 'motion', png: 'textures' }[format];
  return Boolean(operation && supports(formats, operation, format) && supports(formats, 'export', format));
}

// 只接受宿主发出的根相对令牌 URL。不要先用 URL 构造器折叠 .. 或反斜线。
export function assetName(url) {
  const match = typeof url === 'string' && /^\/asset\/[\w-]+\/([^/?#\\\s]+)$/.exec(url);
  const name = match && decodeURIComponent(match[1]);
  if (!name || /[/\\:\x00-\x1f]/.test(name) || name === '.' || name === '..') {
    throw new Error('无效的预览资源地址。');
  }
  return name;
}

export function checkTextures(textures) {
  for (const { url, name } of textures) {
    if (assetName(url) !== name || !/\.(png|jpe?g|webp|bmp|tga)$/i.test(name)) {
      throw new Error('无效的贴图成员。');
    }
  }
}
