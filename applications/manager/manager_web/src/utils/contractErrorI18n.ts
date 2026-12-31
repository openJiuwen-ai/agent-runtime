/** 管理面契约校验错误：按稳定 code / 后端英文句映射到当前界面语言。 */

type Translate = (key: string, options?: Record<string, unknown>) => string;

export type ContractErrorHit = {
  code: string;
  params: Record<string, unknown>;
};

const GUARD_FIELD_KEYS: Record<string, string> = {
  max_retries: 'executionGuardrails.fields.maxRetries',
  transient_max_retries: 'executionGuardrails.fields.transientMaxRetries',
  repeat_min_pattern_chars: 'executionGuardrails.fields.repeatMinPatternChars',
  repeat_max_pattern_chars: 'executionGuardrails.fields.repeatMaxPatternChars',
  repeat_min_count: 'executionGuardrails.fields.repeatMinCount',
  repeat_min_total_chars: 'executionGuardrails.fields.repeatMinTotalChars',
  repeat_window_chars: 'executionGuardrails.fields.repeatWindowChars',
  single_char_repeat_count: 'executionGuardrails.fields.singleCharRepeatCount',
  consecutive_threshold: 'executionGuardrails.fields.consecutiveThreshold',
  bailout_threshold: 'executionGuardrails.fields.bailoutThreshold',
  warning_threshold: 'executionGuardrails.fields.warningThreshold',
  critical_threshold: 'executionGuardrails.fields.criticalThreshold',
  global_breaker_threshold: 'executionGuardrails.fields.globalBreakerThreshold',
  unknown_tool_threshold: 'executionGuardrails.fields.unknownToolThreshold',
  'model_anomaly_detection_rail.enabled': 'executionGuardrails.fields.anomalyEnabled',
  'tool_loop_compact.enabled': 'executionGuardrails.fields.compactEnabled',
  'circuit_breaker.enabled': 'executionGuardrails.fields.breakerEnabled',
  model_anomaly_detection_rail: 'executionGuardrails.sections.anomaly',
  tool_loop_compact: 'executionGuardrails.sections.compact',
  circuit_breaker: 'executionGuardrails.sections.breaker',
  body: 'executionGuardrails.title',
  periodic_refresh_timezone: 'serviceConfigTemplate.periodicRefreshTimezone',
  periodic_refresh_times: 'serviceConfigTemplate.periodicRefreshTimes',
};

// 通用句式只认执行护栏字段，避免把其它模板校验误标成 execution_guard_*。
const GUARD_CLASSIFY_FIELDS = new Set([
  'body',
  'model_anomaly_detection_rail',
  'tool_loop_compact',
  'circuit_breaker',
  'model_anomaly_detection_rail.enabled',
  'tool_loop_compact.enabled',
  'circuit_breaker.enabled',
  'max_retries',
  'transient_max_retries',
  'repeat_min_pattern_chars',
  'repeat_max_pattern_chars',
  'repeat_min_count',
  'repeat_min_total_chars',
  'repeat_window_chars',
  'single_char_repeat_count',
  'consecutive_threshold',
  'bailout_threshold',
  'warning_threshold',
  'critical_threshold',
  'global_breaker_threshold',
  'unknown_tool_threshold',
]);

const CODE_TO_KEY: Record<string, string> = {
  duplicate_env_name: 'templateValidation.duplicateEnvName',
  volumes_not_mounted: 'templateValidation.volumesNotMounted',
  volume_mount_undefined: 'templateValidation.volumeMountUndefined',
  periodic_refresh_timezone_local: 'templateValidation.periodicRefreshTimezoneLocal',
  periodic_refresh_timezone_unresolved: 'templateValidation.periodicRefreshTimezoneUnresolved',
  periodic_refresh_timezone_type: 'templateValidation.periodicRefreshTimezoneType',
  periodic_refresh_time_invalid: 'serviceConfigTemplate.periodicRefreshTimeInvalid',
  periodic_refresh_times_required: 'serviceConfigTemplate.periodicRefreshTimesRequired',
  execution_guard_not_integer: 'executionGuardrails.notInteger',
  execution_guard_below_minimum: 'executionGuardrails.belowMinimum',
  execution_guard_above_maximum: 'executionGuardrails.aboveMaximum',
  execution_guard_not_boolean: 'executionGuardrails.notBoolean',
  execution_guard_not_object: 'executionGuardrails.notObject',
  execution_guard_missing_fields: 'executionGuardrails.missingFields',
  execution_guard_unknown_fields: 'executionGuardrails.unknownFields',
  execution_guard_repeat_max: 'executionGuardrails.repeatMaxMin',
  execution_guard_window: 'executionGuardrails.windowMin',
  execution_guard_critical: 'executionGuardrails.criticalMin',
};

const VALUE_ERROR_PREFIX = /^Value error,\s*/i;
const TZ_LOCAL =
  /periodic_refresh_timezone must be an IANA name or UTC \(got (.+?)\); 'local' is not allowed/;
const TZ_UNRESOLVED =
  /periodic_refresh_timezone ('[^']*'|"[^"]*") cannot be resolved/;
const TZ_NOT_STR = /periodic_refresh_timezone must be a string/;
const PR_TIME_INVALID = /invalid periodic_refresh time (.+?): expect HH:MM/;
const PR_TIMES_REQUIRED = /periodic_refresh_enabled requires at least one HH:MM/;
const EG_WINDOW = /^repeat_window_chars must be >= (\d+)$/;
const EG_REPEAT_MAX = /^repeat_max_pattern_chars must be >= repeat_min_pattern_chars$/;
const EG_CRITICAL = /^critical_threshold must be >= warning_threshold$/;
const EG_MISSING = /^([\w.]+) is missing fields: (.+)$/;
const EG_UNKNOWN = /^([\w.]+) contains unknown fields: (.+)$/;
const EG_NOT_OBJECT = /^([\w.]+) must be an object$/;
const EG_BOOL = /^([\w.]+) must be a boolean$/;
const EG_INT = /^([\w.]+) must be an integer$/;
const EG_MAX = /^([\w.]+) must be <= (-?\d+)$/;
const EG_MIN = /^([\w.]+) must be >= (-?\d+)$/;

function stripQuotes(raw: string): string {
  const text = raw.trim();
  if (text.length >= 2 && text[0] === text[text.length - 1] && (text[0] === "'" || text[0] === '"')) {
    return text.slice(1, -1);
  }
  return text;
}

function asNames(value: unknown): string {
  if (Array.isArray(value)) {
    return value.map(String).filter(Boolean).join(', ');
  }
  if (typeof value === 'string' && value.trim()) {
    return value.trim();
  }
  return '';
}

export function guardFieldLabel(field: unknown, t: Translate): string {
  const name = typeof field === 'string' ? field : '';
  const key = GUARD_FIELD_KEYS[name];
  return key ? t(key) : name;
}

function messageCandidates(message: string): string[] {
  const raw = (message || '').trim();
  if (!raw) return [];
  const chunks = [raw, ...raw.split(/\r?\n/)];
  const seen = new Set<string>();
  const out: string[] = [];
  for (const chunk of chunks) {
    let text = chunk.trim().replace(VALUE_ERROR_PREFIX, '');
    if (text.toLowerCase().startsWith('invalid configuration:')) {
      text = text.slice(text.indexOf(':') + 1).trim().replace(VALUE_ERROR_PREFIX, '');
    }
    if (text && !seen.has(text)) {
      seen.add(text);
      out.push(text);
    }
  }
  return out;
}

export function classifyContractMessage(message: string): ContractErrorHit | undefined {
  for (const text of messageCandidates(message)) {
    const hit = classifyOneContractMessage(text, message);
    if (hit) return hit;
  }
  return undefined;
}

function classifyOneContractMessage(text: string, original: string): ContractErrorHit | undefined {
  if (!text) return undefined;

  let match = TZ_LOCAL.exec(text) ?? TZ_LOCAL.exec(original);
  if (match) {
    return {
      code: 'periodic_refresh_timezone_local',
      params: { value: stripQuotes(match[1]), field: 'periodic_refresh_timezone' },
    };
  }
  match = TZ_UNRESOLVED.exec(text) ?? TZ_UNRESOLVED.exec(original);
  if (match) {
    return {
      code: 'periodic_refresh_timezone_unresolved',
      params: { value: stripQuotes(match[1]), field: 'periodic_refresh_timezone' },
    };
  }
  if (TZ_NOT_STR.test(text) || TZ_NOT_STR.test(original)) {
    return {
      code: 'periodic_refresh_timezone_type',
      params: { field: 'periodic_refresh_timezone' },
    };
  }
  match = PR_TIME_INVALID.exec(text) ?? PR_TIME_INVALID.exec(original);
  if (match) {
    return {
      code: 'periodic_refresh_time_invalid',
      params: { value: stripQuotes(match[1]), field: 'periodic_refresh_times' },
    };
  }
  if (PR_TIMES_REQUIRED.test(text) || PR_TIMES_REQUIRED.test(original)) {
    return { code: 'periodic_refresh_times_required', params: { field: 'periodic_refresh_times' } };
  }
  match = EG_WINDOW.exec(text);
  if (match) {
    return {
      code: 'execution_guard_window',
      params: { field: 'repeat_window_chars', minimum: Number(match[1]) },
    };
  }
  if (EG_REPEAT_MAX.test(text)) {
    return { code: 'execution_guard_repeat_max', params: { field: 'repeat_max_pattern_chars' } };
  }
  if (EG_CRITICAL.test(text)) {
    return { code: 'execution_guard_critical', params: { field: 'critical_threshold' } };
  }
  match = EG_MISSING.exec(text);
  if (match && GUARD_CLASSIFY_FIELDS.has(match[1])) {
    return {
      code: 'execution_guard_missing_fields',
      params: { field: match[1], fields: match[2] },
    };
  }
  match = EG_UNKNOWN.exec(text);
  if (match && GUARD_CLASSIFY_FIELDS.has(match[1])) {
    return {
      code: 'execution_guard_unknown_fields',
      params: { field: match[1], fields: match[2] },
    };
  }
  match = EG_NOT_OBJECT.exec(text);
  if (match && GUARD_CLASSIFY_FIELDS.has(match[1])) {
    return { code: 'execution_guard_not_object', params: { field: match[1] } };
  }
  match = EG_BOOL.exec(text);
  if (match && GUARD_CLASSIFY_FIELDS.has(match[1])) {
    return { code: 'execution_guard_not_boolean', params: { field: match[1] } };
  }
  match = EG_INT.exec(text);
  if (match && GUARD_CLASSIFY_FIELDS.has(match[1])) {
    return { code: 'execution_guard_not_integer', params: { field: match[1] } };
  }
  match = EG_MAX.exec(text);
  if (match && GUARD_CLASSIFY_FIELDS.has(match[1])) {
    return {
      code: 'execution_guard_above_maximum',
      params: { field: match[1], maximum: Number(match[2]) },
    };
  }
  match = EG_MIN.exec(text);
  if (match && GUARD_CLASSIFY_FIELDS.has(match[1])) {
    return {
      code: 'execution_guard_below_minimum',
      params: { field: match[1], minimum: Number(match[2]) },
    };
  }
  return undefined;
}

export function localizeContractHit(hit: ContractErrorHit, t: Translate): string | undefined {
  const key = CODE_TO_KEY[hit.code];
  if (!key) return undefined;
  const params: Record<string, unknown> = { ...hit.params };
  if (typeof params.field === 'string') {
    params.field = guardFieldLabel(params.field, t);
  }
  const name = typeof params.name === 'string' ? params.name : '';
  const names = asNames(params.names) || name;
  params.name = name || names;
  params.names = names || name;
  return t(key, params);
}

export function localizeContractDetail(detail: unknown, t: Translate): string | undefined {
  if (detail == null) return undefined;
  if (typeof detail === 'string') {
    const hit = classifyContractMessage(detail);
    return hit ? localizeContractHit(hit, t) : undefined;
  }
  if (Array.isArray(detail)) {
    // 只有全部命中契约规则时才提前返回；混合数组交给 formatApiErrorDetail 逐项保留。
    if (!detail.length) return undefined;
    const parts: string[] = [];
    for (const item of detail) {
      let localized: string | undefined;
      if (typeof item === 'string') {
        localized = localizeContractDetail(item, t);
      } else if (item && typeof item === 'object' && 'msg' in item) {
        localized = localizeContractDetail(String((item as { msg?: unknown }).msg || ''), t);
      }
      if (!localized) return undefined;
      parts.push(localized);
    }
    return parts.join(', ');
  }
  if (typeof detail === 'object') {
    const obj = detail as Record<string, unknown>;
    if (typeof obj.code === 'string' && CODE_TO_KEY[obj.code]) {
      return localizeContractHit({ code: obj.code, params: obj }, t);
    }
    if (typeof obj.message === 'string') {
      return localizeContractDetail(obj.message, t);
    }
  }
  return undefined;
}
