import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import test from 'node:test'

import {
  CAMPUS_TRIAL_BADGE_LABEL,
  CAMPUS_TRIAL_NOTICE_TEXT,
  shouldShowCampusInteropNotice,
} from '../src/utils/campusTrialNotice.ts'

const testDir = dirname(fileURLToPath(import.meta.url))
const componentSource = readFileSync(resolve(testDir, '../src/components/CampusTrialNotice.vue'), 'utf8')
const studentChatSource = readFileSync(resolve(testDir, '../src/views/StudentChat.vue'), 'utf8')
const physicsLinksSource = readFileSync(resolve(testDir, '../src/components/PhysicsLinks.vue'), 'utf8')
const styles = readFileSync(resolve(testDir, '../src/styles.css'), 'utf8')

function rgb(hex: string): number[] {
  return [1, 3, 5].map((offset) => parseInt(hex.slice(offset, offset + 2), 16) / 255)
}

function luminance(channels: number[]): number {
  const linear = channels.map((value) => (value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4))
  return linear[0] * 0.2126 + linear[1] * 0.7152 + linear[2] * 0.0722
}

function contrastRatio(fgHex: string, bgHex: string): number {
  const fg = luminance(rgb(fgHex))
  const bg = luminance(rgb(bgHex))
  return (Math.max(fg, bg) + 0.05) / (Math.min(fg, bg) + 0.05)
}

function rootTokenHex(tokenName: string): string {
  const match = styles.match(new RegExp(`${tokenName}:\\s*(#[0-9a-f]{6})\\s*;`, 'i'))
  assert.ok(match, `missing ${tokenName} hex token in styles.css`)
  return match[1]
}

function resolveColorHex(value: string): string {
  const varMatch = value.match(/var\((--[a-z0-9-]+)(?:,\s*(#[0-9a-f]{6}))?\)/i)
  if (varMatch) return rootTokenHex(varMatch[1])
  const hexMatch = value.match(/#[0-9a-f]{6}/i)
  assert.ok(hexMatch, `expected hex color or root token, got: ${value}`)
  return hexMatch[0]
}

test('trial notice copy matches the concise Ponytail lite specification', () => {
  assert.equal(CAMPUS_TRIAL_BADGE_LABEL, '试行版')
  assert.equal(
    CAMPUS_TRIAL_NOTICE_TEXT,
    '新功能刚上线，可能还不稳定，如遇异常可返回原入口或反馈。',
  )
})

test('shouldShowCampusInteropNotice stays hidden in regular chat and activates on any interop state', () => {
  assert.equal(shouldShowCampusInteropNotice({}), false)
  assert.equal(
    shouldShowCampusInteropNotice({ returnLink: '', hasMaterial: false, contextUnavailable: false }),
    false,
  )
  assert.equal(
    shouldShowCampusInteropNotice({ returnLink: '   ', hasMaterial: false, contextUnavailable: false }),
    false,
  )
  assert.equal(
    shouldShowCampusInteropNotice({
      returnLink: '/physics/app?module=bank&back_id=00000000-0000-4000-8000-000000000002',
      hasMaterial: false,
      contextUnavailable: false,
    }),
    true,
  )
  assert.equal(
    shouldShowCampusInteropNotice({ returnLink: '', hasMaterial: true, contextUnavailable: false }),
    true,
  )
  assert.equal(
    shouldShowCampusInteropNotice({ returnLink: '', hasMaterial: false, contextUnavailable: true }),
    true,
  )
  assert.equal(
    shouldShowCampusInteropNotice({
      returnLink: '/edusimu/animations/9?back_id=00000000-0000-4000-8000-000000000002',
      hasMaterial: true,
      contextUnavailable: false,
    }),
    true,
  )
})

test('CampusTrialNotice uses non-intrusive note semantics and avoids fake interactive links', () => {
  assert.match(componentSource, /role="note"/)
  assert.match(componentSource, /aria-label="三系统互通试行版说明"/)
  assert.match(componentSource, /CAMPUS_TRIAL_BADGE_LABEL/)
  assert.match(componentSource, /CAMPUS_TRIAL_NOTICE_TEXT/)
  assert.doesNotMatch(componentSource, /aria-live|role="alert"|role="status"|<a\b|@click/i)
})

test('StudentChat mounts trial notice strictly in the scrollable interop stream area', () => {
  assert.match(studentChatSource, /import CampusTrialNotice from '\.\.\/components\/CampusTrialNotice\.vue'/)
  assert.match(studentChatSource, /const showCampusTrialNotice = computed\(\(\) =>\s*shouldShowCampusInteropNotice\(/)

  const streamStart = studentChatSource.indexOf('class="chat-stream"')
  const materialStart = studentChatSource.indexOf('<section v-if="contextUnavailable" class="campus-material">')
  const controlsStart = studentChatSource.indexOf('class="chat-controls"')
  const noticeIndex = studentChatSource.indexOf('<CampusTrialNotice v-if="showCampusTrialNotice" />')
  assert.ok(streamStart > -1 && materialStart > streamStart && controlsStart > materialStart)
  assert.ok(
    noticeIndex > streamStart && noticeIndex < materialStart,
    'trial notice should live inside chat-stream right above campus-material so it never crowds header or composer',
  )

  const headerSlice = studentChatSource.slice(
    studentChatSource.indexOf('<header class="study-session-header">'),
    studentChatSource.indexOf('</header>'),
  )
  assert.doesNotMatch(headerSlice, /CampusTrialNotice/, 'trial notice must not crowd the compact session header')
})

test('PhysicsLinks mounts compact trial notice only when cross-system recommendations are expanded', () => {
  assert.match(physicsLinksSource, /import CampusTrialNotice from '\.\/CampusTrialNotice\.vue'/)
  assert.match(
    physicsLinksSource,
    /<div v-if="questions\.length \|\| animations\.length" class="physics-links">[\s\S]*?<template v-if="expanded">[\s\S]*?<CampusTrialNotice compact \/>/,
  )
})

test('CampusTrialNotice styles remain Chrome 80 safe, layout-stable, and WCAG AA readable on light and dark surfaces', () => {
  const trialBlockStart = styles.indexOf('.campus-trial-notice {')
  assert.ok(trialBlockStart > -1, 'missing .campus-trial-notice rules in styles.css')
  const trialCss = styles.slice(trialBlockStart)

  assert.doesNotMatch(trialCss, /\bgap\s*:/, 'avoid flexbox gap for Chrome 80 compatibility')
  assert.doesNotMatch(trialCss, /light-dark\(|color-mix\(|oklch\(|oklab\(/, 'avoid post-Chrome-80 CSS color functions')
  assert.doesNotMatch(trialCss, /position:\s*(?:fixed|absolute|sticky)/, 'trial notice must stay in normal flow without covering controls')

  const baseRule = trialCss.match(/\.campus-trial-notice\s*\{([^}]*)\}/)?.[1] || ''
  assert.match(baseRule, /flex:\s*0 0 auto/, 'notice must not collapse inside flex chat-stream')
  assert.match(baseRule, /box-sizing:\s*border-box/)

  const badgeRule = trialCss.match(/\.campus-trial-notice__badge\s*\{([^}]*)\}/)?.[1] || ''
  assert.match(badgeRule, /white-space:\s*nowrap/)

  const textRule = trialCss.match(/\.campus-trial-notice__text\s*\{([^}]*)\}/)?.[1] || ''
  assert.match(textRule, /min-width:\s*0/)
  assert.match(textRule, /overflow-wrap:\s*anywhere/)

  // Light surface contrast check (>= 4.5:1 for both body text and badge).
  const lightBg = resolveColorHex(baseRule.match(/background:\s*([^;]+);/)?.[1] || '')
  const lightFg = resolveColorHex(baseRule.match(/(?:^|[\s;])color:\s*([^;]+);/)?.[1] || '')
  assert.ok(
    contrastRatio(lightFg, lightBg) >= 4.5,
    `light notice body contrast too low: ${contrastRatio(lightFg, lightBg).toFixed(2)}:1`,
  )

  const lightBadgeBg = resolveColorHex(badgeRule.match(/background:\s*([^;]+);/)?.[1] || '')
  const lightBadgeFg = resolveColorHex(badgeRule.match(/(?:^|[\s;])color:\s*([^;]+);/)?.[1] || '')
  assert.ok(
    contrastRatio(lightBadgeFg, lightBadgeBg) >= 4.5,
    `light badge contrast too low: ${contrastRatio(lightBadgeFg, lightBadgeBg).toFixed(2)}:1`,
  )

  // Dark surface contrast check (>= 4.5:1 for both body text and badge).
  const darkRule = trialCss.match(/\.campus-trial-notice--dark[\s\S]*?\{([^}]*)\}/)?.[1] || ''
  const darkBg = resolveColorHex(darkRule.match(/background:\s*([^;]+);/)?.[1] || '')
  const darkFg = resolveColorHex(darkRule.match(/(?:^|[\s;])color:\s*([^;]+);/)?.[1] || '')
  assert.ok(
    contrastRatio(darkFg, darkBg) >= 4.5,
    `dark notice body contrast too low: ${contrastRatio(darkFg, darkBg).toFixed(2)}:1`,
  )

  const darkBadgeRule = trialCss.match(/\.campus-trial-notice--dark\s+\.campus-trial-notice__badge[\s\S]*?\{([^}]*)\}/)?.[1] || ''
  const darkBadgeBg = resolveColorHex(darkBadgeRule.match(/background:\s*([^;]+);/)?.[1] || '')
  const darkBadgeFg = resolveColorHex(darkBadgeRule.match(/(?:^|[\s;])color:\s*([^;]+);/)?.[1] || '')
  assert.ok(
    contrastRatio(darkBadgeFg, darkBadgeBg) >= 4.5,
    `dark badge contrast too low: ${contrastRatio(darkBadgeFg, darkBadgeBg).toFixed(2)}:1`,
  )

  // Responsive narrow phone, short/tight keyboard viewport, and forced-colors rules exist.
  assert.match(trialCss, /@media \(max-width:\s*640px\)[\s\S]*?\.campus-trial-notice/)
  assert.match(trialCss, /html\[data-short-viewport="true"\] \.campus-trial-notice/)
  assert.match(trialCss, /html\[data-tight-viewport="true"\] \.campus-trial-notice/)
  assert.match(trialCss, /@media \(forced-colors:\s*active\)/)
})
