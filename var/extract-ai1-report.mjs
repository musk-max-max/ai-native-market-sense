// 从 evidence-ai1.ts 的 stdout（pino 日志与报告 JSON 混流）中提取报告 JSON 并落盘。
// 用法: node var/extract-ai1-report.mjs <stdout.txt> <out.json>
import { readFileSync, writeFileSync } from 'node:fs';

const [, , inPath, outPath] = process.argv;
if (!inPath || !outPath) {
  console.error('usage: node extract-ai1-report.mjs <stdout.txt> <out.json>');
  process.exit(2);
}
const raw = readFileSync(inPath, 'utf8');
const marker = '{\n  "run_at"';
const start = raw.indexOf(marker);
if (start < 0) {
  console.error('report marker not found');
  process.exit(2);
}
const s = raw.slice(start);
let depth = 0;
let inStr = false;
let esc = false;
let end = -1;
for (let i = 0; i < s.length; i++) {
  const c = s[i];
  if (inStr) {
    if (esc) esc = false;
    else if (c === '\\') esc = true;
    else if (c === '"') inStr = false;
    continue;
  }
  if (c === '"') inStr = true;
  else if (c === '{' || c === '[') depth++;
  else if (c === '}' || c === ']') {
    depth--;
    if (depth === 0) {
      end = i + 1;
      break;
    }
  }
}
if (end < 0) {
  console.error('unterminated JSON');
  process.exit(2);
}
const report = JSON.parse(s.slice(0, end));
if (!report.all_passed) {
  console.error('report all_passed=false, not writing artifact');
  process.exit(3);
}
writeFileSync(outPath, JSON.stringify(report, null, 2) + '\n');
console.log('wrote', outPath, 'checks=', report.checks.length, 'all_passed=', report.all_passed);
