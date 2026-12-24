import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const testDir = dirname(fileURLToPath(import.meta.url))
const component = readFileSync(resolve(testDir, '../src/components/GitHubRepoText.vue'), 'utf8')
const loginSource = readFileSync(resolve(testDir, '../src/views/Login.vue'), 'utf8')
const studentChatSource = readFileSync(resolve(testDir, '../src/views/StudentChat.vue'), 'utf8')
const styles = readFileSync(resolve(testDir, '../src/styles.css'), 'utf8')

assert.match(component, /<span class="github-repo-text__address">GitHub: github\.com\/TLMROBIN\/StudyAgent · 欢迎提交 PR 共创<\/span>/)
assert.doesNotMatch(component, /<a\b|\b(?:href|target|rel|onclick)\s*=|@click\b|window\.open\b/i)
for (const source of [loginSource, studentChatSource]) {
  assert.doesNotMatch(source, /<a\b[^>]*\bhref\s*=\s*[^>]*github\.com/i)
}
assert.match(component, /<svg[\s\S]*aria-hidden="true"/, 'decorative GitHub SVG icon must be hidden from assistive tech')

assert.match(loginSource, /import GitHubRepoText from '\.\.\/components\/GitHubRepoText\.vue'/)
assert.match(loginSource, /<div class="login-hero-meta">[\s\S]*login-note--hero[\s\S]*<GitHubRepoText\b/)

assert.match(studentChatSource, /import GitHubRepoText from '\.\.\/components\/GitHubRepoText\.vue'/)
assert.match(studentChatSource, /<footer class="study-bottom-meta"[\s\S]*study-bottom-meta__info[\s\S]*<GitHubRepoText\b/)

const textRule = styles.match(/\.github-repo-text\s*\{([^}]*)\}/)
assert.ok(textRule, 'missing .github-repo-text rule')
assert.doesNotMatch(textRule[1], /cursor:\s*pointer\b/)
const fontSizeMatch = textRule[1].match(/font-size:\s*([\d.]+)px/)
assert.ok(fontSizeMatch, 'github-repo-text should declare explicit px font-size')
const fontSize = Number(fontSizeMatch[1])
assert.ok(fontSize >= 11 && fontSize <= 12, `font-size must be 11px-12px, got ${fontSize}px`)

for (const selector of [
  'html[data-short-viewport="true"] .study-bottom-meta',
  'html[data-tight-viewport="true"] .study-bottom-meta',
  'html[data-short-viewport="true"] .github-repo-text',
  'html[data-tight-viewport="true"] .github-repo-text',
]) {
  assert.ok(styles.includes(selector), `missing short/tight viewport hide selector: ${selector}`)
}
