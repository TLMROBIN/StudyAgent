import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

import {
  QUICK_GUIDE_SECTIONS,
  filterQuickGuideSections,
  type QuickGuideSectionId,
} from '../src/utils/quickGuide.ts'

const testDir = dirname(fileURLToPath(import.meta.url))
const appSource = readFileSync(resolve(testDir, '../src/App.vue'), 'utf8')
const studentChatSource = readFileSync(resolve(testDir, '../src/views/StudentChat.vue'), 'utf8')
const quickGuideModalSource = readFileSync(resolve(testDir, '../src/components/QuickGuideModal.vue'), 'utf8')
const styles = readFileSync(resolve(testDir, '../src/styles.css'), 'utf8')

const expectedIds: QuickGuideSectionId[] = ['photo', 'formula', 'history', 'workflow']
assert.deepEqual(
  QUICK_GUIDE_SECTIONS.map((section) => section.id),
  expectedIds,
  'quick guide should cover photo, formula, history, and workflow sections in order',
)

for (const section of QUICK_GUIDE_SECTIONS) {
  assert.ok(section.title.trim().length > 0, `${section.id} should have a title`)
  assert.ok(section.shortLabel.trim().length > 0, `${section.id} should have a shortLabel`)
  assert.ok(section.summary.trim().length > 0, `${section.id} should have a summary`)
  assert.ok(section.steps.length >= 3, `${section.id} should include at least 3 concrete steps`)
}

assert.equal(filterQuickGuideSections('all').length, 4, 'all tab should return every guide section')
for (const id of expectedIds) {
  const filtered = filterQuickGuideSections(id)
  assert.equal(filtered.length, 1, `${id} tab should return 1 matching section`)
  assert.equal(filtered[0].id, id)
}

const fullText = QUICK_GUIDE_SECTIONS.map((section) => [
  section.title,
  section.summary,
  ...section.steps,
  section.tip || '',
].join('\n')).join('\n')

for (const keyword of ['添加题图', '裁剪', 'HEIC']) {
  assert.ok(fullText.includes(keyword), `photo guide should mention ${keyword}`)
}
for (const keyword of ['公式编辑', '填写', '整理所选公式', '语法说明']) {
  assert.ok(fullText.includes(keyword), `formula guide should mention ${keyword}`)
}
for (const keyword of ['历史对话', '已归档', '10 个', '草稿']) {
  assert.ok(fullText.includes(keyword), `history guide should mention ${keyword}`)
}
for (const keyword of ['完成本次思考', '深度推理', '成长', '反馈']) {
  assert.ok(fullText.includes(keyword), `workflow guide should mention ${keyword}`)
}

assert.match(appSource, /QuickGuideModal/, 'App.vue should mount QuickGuideModal')
assert.match(appSource, /provide\(OPEN_QUICK_GUIDE_KEY,\s*openQuickGuide\)/, 'App.vue should provide OPEN_QUICK_GUIDE_KEY')
assert.match(
  appSource,
  /quickGuideVisible\s*=\s*computed\(\(\)\s*=>\s*shellActive\.value\s*&&\s*quickGuideOpen\.value\s*&&\s*!userNoticeVisible\.value\)/,
  'quick guide should yield to mandatory first-use notice and require active shell',
)
assert.match(
  appSource,
  /watch\(shellActive,[\s\S]*?quickGuideOpen\.value\s*=\s*false/,
  'quick guide should reset when leaving authenticated shell',
)
assert.match(
  appSource,
  /<button[\s\S]*?aria-label="使用指南"[\s\S]*?aria-haspopup="dialog"[\s\S]*?sidebarIsCollapsed\s*\?\s*'指南'\s*:\s*'使用指南'/,
  'App.vue sidebar should expose an always-available guide trigger for expanded and collapsed states',
)

assert.match(studentChatSource, /inject\(OPEN_QUICK_GUIDE_KEY,\s*null\)/, 'StudentChat.vue should inject OPEN_QUICK_GUIDE_KEY')
assert.match(
  studentChatSource,
  /command === 'guide'[\s\S]*?openQuickGuide\?\.\(\)/,
  'StudentChat.vue should open quick guide from the More menu command',
)
assert.match(
  studentChatSource,
  /<el-dropdown-item command="guide">\s*使用指南\s*<\/el-dropdown-item>/,
  'StudentChat.vue More menu should include 使用指南',
)

assert.match(quickGuideModalSource, /<el-dialog[\s\S]*?append-to-body/, 'QuickGuideModal should use el-dialog with append-to-body')
assert.match(quickGuideModalSource, /role="tablist"/, 'QuickGuideModal should expose accessible tablist')
assert.match(quickGuideModalSource, /role="tab"/, 'QuickGuideModal should expose accessible tabs')
assert.match(quickGuideModalSource, /role="tabpanel"/, 'QuickGuideModal should expose accessible tabpanel')
assert.doesNotMatch(
  quickGuideModalSource,
  /:close-on-click-modal="false"|:close-on-press-escape="false"/,
  'QuickGuideModal should allow light-dismiss via backdrop click and Escape',
)

assert.match(
  styles,
  /\.quick-guide-dialog\.el-dialog[\s\S]*?--app-viewport-height/,
  'quick guide dialog should respect --app-viewport-height on tablets and mobile WebViews',
)
assert.match(
  styles,
  /\.quick-guide-body[\s\S]*?-webkit-overflow-scrolling:\s*touch[\s\S]*?overscroll-behavior:\s*contain/,
  'quick guide body should support smooth touch scrolling without leaking scroll gestures',
)
assert.match(
  styles,
  /\.quick-guide-tab\s*\{[\s\S]*?min-height:\s*44px/,
  'quick guide tabs should meet the 44px touch target baseline',
)
assert.match(
  styles,
  /\.quick-guide-dialog__footer \.primary-button\s*\{[\s\S]*?min-height:\s*44px/,
  'quick guide confirm button should meet the 44px touch target baseline',
)
