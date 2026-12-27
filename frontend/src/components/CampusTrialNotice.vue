<script setup lang="ts">
import { CAMPUS_TRIAL_BADGE_LABEL, CAMPUS_TRIAL_NOTICE_TEXT } from '../utils/campusTrialNotice'

withDefaults(defineProps<{
  tone?: 'light' | 'dark'
  compact?: boolean
}>(), {
  tone: 'light',
  compact: false,
})
</script>

<template>
  <div
    :class="[
      'campus-trial-notice',
      `campus-trial-notice--${tone}`,
      { 'campus-trial-notice--compact': compact },
    ]"
    role="note"
    aria-label="三系统互通试行版说明"
  >
    <span class="campus-trial-notice__badge">{{ CAMPUS_TRIAL_BADGE_LABEL }}</span>
    <span class="campus-trial-notice__text">{{ CAMPUS_TRIAL_NOTICE_TEXT }}</span>
  </div>
</template>
