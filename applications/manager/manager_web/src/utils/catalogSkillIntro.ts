import { isSafeText } from './safeText';

const MAX_DESCRIPTION = 512;
const USAGE_TAIL_RE = /\s*(?:Use when|Do NOT use(?: for)?)\b[\s\S]*$/i;
const SENTENCE_RE = /^(.+?[。！？]|.*?[.!?](?=\s|$))/;

function cleanParagraph(paragraph: string): string {
  const lines = paragraph
    .split('\n')
    .map((line) => line.trim())
    .filter((line) => line && !/^[-*_]{3,}$/.test(line));
  if (lines.length > 0 && lines.every((line) => /^#{1,6}\s+/.test(line))) return '';
  return lines
    .map((line) => line.replace(/^#{1,6}\s+/, '').trim())
    .filter(Boolean)
    .join(' ')
    .replace(/\s+/g, ' ')
    .trim();
}

/** 从技能广场介绍中取出可写入预置模板的简介。 */
export function catalogSkillIntro(description?: string | null, max = MAX_DESCRIPTION): string {
  const raw = (description || '').replace(/\r/g, '\n').trim();
  if (!raw) return '';

  let paragraph = '';
  for (const block of raw.split(/\n\s*\n/)) {
    paragraph = cleanParagraph(block);
    if (paragraph) break;
  }
  if (!paragraph) return '';

  const withoutUsage = paragraph.replace(USAGE_TAIL_RE, '').trim() || paragraph;
  const sentence = withoutUsage.match(SENTENCE_RE);
  const intro = (sentence ? sentence[1] : withoutUsage).trim().slice(0, max);
  if (!intro || !isSafeText(intro)) return '';
  return intro;
}
