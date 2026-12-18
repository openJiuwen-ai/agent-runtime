const DEFAULT_PRODUCT_NAME = 'JiuwenSwarm';
const DEFAULT_PRODUCT_VERSION = '0.1.0';

/** 产品展示名称；读 `VITE_PRODUCT_NAME`（Vite 构建/开发时注入）。 */
export function getProductName(): string {
  const raw = import.meta.env.VITE_PRODUCT_NAME;
  if (typeof raw === 'string' && raw.trim()) {
    return raw.trim();
  }
  return DEFAULT_PRODUCT_NAME;
}

/** 产品版本号；读 `VITE_PRODUCT_VERSION`（Vite 构建/开发时注入）。 */
export function getProductVersion(): string {
  const raw = import.meta.env.VITE_PRODUCT_VERSION;
  if (typeof raw === 'string' && raw.trim()) {
    return raw.trim();
  }
  return DEFAULT_PRODUCT_VERSION;
}
