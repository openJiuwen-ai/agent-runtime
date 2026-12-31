import { ApiError } from '../services/api';
import { localizeContractDetail } from './contractErrorI18n';

type Translate = (key: string, options?: Record<string, unknown>) => string;

/** 运行时/容器模板校验错误的本地化提示；无法识别时返回 undefined。 */
export function templateValidationMessage(
  error: unknown,
  t: Translate,
): string | undefined {
  if (!(error instanceof ApiError)) {
    if (typeof error === 'string') return localizeContractDetail(error, t);
    return undefined;
  }
  const raw = error.raw as { detail?: unknown } | undefined;
  return localizeContractDetail(raw?.detail, t) ?? localizeContractDetail(error.detail, t);
}

/** 导入预检表等纯文案：能识别则按界面语言改写。 */
export function localizeContractText(text: string, t: Translate): string {
  return localizeContractDetail(text, t) ?? text;
}
