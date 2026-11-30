import { readFileSync, writeFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

// Run inside the pinned Open WebUI source tree, before Vite hashes its language chunks.
const locales = 'src/lib/i18n/locales';
const target = resolve(locales, 'zh-CN/translation.json');
const read = (path) => JSON.parse(readFileSync(path, 'utf8'));
const english = read(resolve(locales, 'en-US/translation.json'));
const chinese = read(target);
const additions = read(new URL('./zh-CN.json', import.meta.url));
const { validateTranslation } = await import(pathToFileURL(resolve('scripts/i18n/check.mjs')));

for (const key of Object.keys(additions)) {
  if (!Object.hasOwn(english, key) && !Object.hasOwn(chinese, key)) {
    throw new Error(`Unknown translation key: ${key}`);
  }
}
Object.assign(chinese, additions);
for (const key of new Set([...Object.keys(english), ...Object.keys(chinese)])) {
  const base = key.replace(/_(zero|one|two|few|many|other)$/, '');
  const source = english[key] || english[base] || english[`${base}_other`] || key;
  if (!chinese[key]?.trim()) throw new Error(`Missing Simplified Chinese translation: ${key}`);
  const issues = validateTranslation(key, chinese[key], source);
  if (issues.length) throw new Error(`${key}: ${issues.join(', ')}`);
}
writeFileSync(target, JSON.stringify(chinese, null, '\t') + '\n');
console.log(`Validated ${Object.keys(chinese).length} Simplified Chinese translations.`);
