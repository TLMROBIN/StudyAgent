<script setup lang="ts">
import { nextTick, ref, watch } from 'vue'
import type { ChatMessageAttachment, TeachBackMode, TeachBackTarget } from '../utils/api'
import { teachBackTargetLabel, type TeachBackTargetOption } from '../utils/teachBack'

export interface TeachBackCarryOverPreview {
  target: TeachBackTarget | null
  lastUtterance: string
}

const props = defineProps<{
  pickerOpen: boolean
  active: boolean
  available: boolean
  mode: TeachBackMode
  target: TeachBackTarget | null
  targetOptions: ReadonlyArray<TeachBackTargetOption>
  starting: boolean
  sending: boolean
  turnCount: number
  questionExcerpt: string
  anchorExcerpt: string
  imageAttachment: ChatMessageAttachment | null
  imageSrc: string
  hasUnsentImage: boolean
  stoppingExitState: 'idle' | 'stopping' | 'checking' | 'unconfirmed'
  exitStorageRestricted: boolean
  exitSettling: boolean
  exitCanSend: boolean
  exitDisabled: boolean
  canRetryExit: boolean
  carryOver: TeachBackCarryOverPreview | null
  canUndoCarryOver: boolean
}>()

const emit = defineEmits<{
  (e: 'select-target', target: TeachBackTarget): void
  (e: 'cancel-picker'): void
  (e: 'change-target'): void
  (e: 'exit', reason: 'manual' | 'stuck'): void
  (e: 'open-image', attachment: ChatMessageAttachment): void
  (e: 'refresh-status'): void
  (e: 'retry-exit'): void
  (e: 'apply-carry-over'): void
  (e: 'dismiss-carry-over'): void
  (e: 'undo-carry-over'): void
}>()

const firstTargetBtnRef = ref<HTMLButtonElement | null>(null)

watch(() => props.pickerOpen, async (open) => {
  if (!open) return
  await nextTick()
  firstTargetBtnRef.value?.focus()
})

function setFirstTargetRef(el: unknown, index: number) {
  if (index === 0) {
    firstTargetBtnRef.value = el instanceof HTMLButtonElement ? el : null
  }
}

function handlePickerKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape' && !props.starting) {
    event.preventDefault()
    emit('cancel-picker')
  }
}
</script>

<template>
  <section
    v-if="pickerOpen && !active"
    class="teach-back-panel teach-back-panel--picker"
    aria-labelledby="teach-back-picker-title"
    @keydown="handlePickerKeydown"
  >
    <div class="teach-back-panel__head">
      <div>
        <h2 id="teach-back-picker-title" class="teach-back-panel__title">换我来讲 · 选这一步要讲什么</h2>
        <p class="teach-back-panel__subtitle">我来听。你先讲，讲到这一步就好。不会动你的普通草稿。</p>
      </div>
      <button
        type="button"
        class="ghost-button teach-back-action-btn"
        :disabled="starting"
        @click="emit('cancel-picker')"
      >
        取消
      </button>
    </div>

    <div class="campus-trial-notice campus-trial-notice--compact" role="note" aria-label="反向讲解试行版说明">
      <span class="campus-trial-notice__badge">试行版</span>
      <span class="campus-trial-notice__text">新功能刚上线，可能还不稳定。如遇异常或追问不准，请随时返回普通答疑或反馈。</span>
    </div>

    <div v-if="questionExcerpt || anchorExcerpt || imageAttachment" class="teach-back-focus-card">
      <div class="teach-back-focus-card__copy">
        <p v-if="questionExcerpt" class="teach-back-focus-line">
          <strong>原题</strong><span>{{ questionExcerpt }}</span>
        </p>
        <p v-if="anchorExcerpt" class="teach-back-focus-line">
          <strong>上一问</strong><span>{{ anchorExcerpt }}</span>
        </p>
      </div>
      <button
        v-if="imageAttachment"
        type="button"
        class="ghost-button teach-back-thumb-btn"
        aria-label="放大查看原题图"
        @click="emit('open-image', imageAttachment)"
      >
        <img v-if="imageSrc" :src="imageSrc" :alt="imageAttachment.filename" />
        <span v-else>查看原图</span>
      </button>
    </div>

    <p v-if="hasUnsentImage" class="teach-back-notice" role="status">
      这张图还没发出。要用它，请先在普通答疑里发送。你也可以取消，或只讲已经发出的原题。
    </p>
    <p v-if="!targetOptions.some(option => option.value === 'diagram')" class="teach-back-notice">
      这一步缺少可读的原题图。你可以先讲文字里的理由，或取消后在普通答疑里补图。
    </p>

    <div class="teach-back-target-grid" role="group" aria-label="选择要讲的一步">
      <button
        v-for="(option, index) in targetOptions"
        :key="option.value"
        :ref="(el) => setFirstTargetRef(el, index)"
        type="button"
        class="teach-back-target-btn"
        :disabled="starting"
        @click="emit('select-target', option.value)"
      >
        <strong>{{ option.label }}</strong>
        <span>{{ option.hint }}</span>
      </button>
    </div>
  </section>

  <section
    v-else-if="active"
    class="teach-back-panel teach-back-panel--active"
    aria-label="当前反向讲解状态"
  >
    <div class="teach-back-active-bar">
      <div class="teach-back-active-bar__label">
        <span class="teach-back-mode-pill" :data-mode="mode">
          你在讲 · {{ teachBackTargetLabel(target) }}
        </span>
        <span v-if="sending" class="teach-back-state-note">我在听</span>
        <span v-else-if="!available" class="teach-back-state-note">仅可退出或回看</span>
      </div>
      <div class="teach-back-active-bar__actions">
        <button
          v-if="imageAttachment"
          type="button"
          class="ghost-button teach-back-action-btn teach-back-thumb-inline"
          aria-label="查看原题图"
          @click="emit('open-image', imageAttachment)"
        >
          查看原图
        </button>
        <button
          v-if="mode === 'listening' && turnCount === 0 && !sending && available && targetOptions.length > 1"
          type="button"
          class="ghost-button teach-back-action-btn"
          @click="emit('change-target')"
        >
          换个目标
        </button>
        <button
          type="button"
          class="ghost-button teach-back-action-btn"
          @click="emit('exit', 'manual')"
        >
          返回普通答疑
        </button>
      </div>
    </div>

    <div class="campus-trial-notice campus-trial-notice--compact" role="note" aria-label="反向讲解试行版说明">
      <span class="campus-trial-notice__badge">试行版</span>
      <span class="campus-trial-notice__text">新功能刚上线，可能还不稳定。如遇异常或追问不准，请随时返回普通答疑或反馈。</span>
    </div>

    <div v-if="anchorExcerpt || questionExcerpt" class="teach-back-active-focus">
      <span v-if="anchorExcerpt"><strong>定焦上一问：</strong>{{ anchorExcerpt }}</span>
      <span v-else-if="questionExcerpt"><strong>原题：</strong>{{ questionExcerpt }}</span>
    </div>

    <p v-if="!available" class="teach-back-notice" role="status">
      反向讲解已关闭，已有记录保留只读，可随时返回普通答疑。
    </p>
    <p v-else-if="hasUnsentImage" class="teach-back-notice">
      普通答疑中还有未发图片，返回后继续保留，不会在讲解里上传。
    </p>
  </section>

  <div
    v-else-if="stoppingExitState !== 'idle'"
    class="teach-back-banner teach-back-banner--stopping"
  >
    <div id="teach-back-exit-status" role="status">
      <span v-if="exitCanSend">刚才的讲解已停止，计量待核。可以发送普通问题。</span>
      <span v-else-if="stoppingExitState === 'stopping'">已回到普通答疑。正在确认退出讲解，确认后可发送。</span>
      <span v-else-if="stoppingExitState === 'checking'">正在查看退出状态，确认后可发送。</span>
      <span v-else-if="exitSettling">刚才的讲解已停止，计量待核。草稿可编辑，确认后可发送。</span>
      <span v-else-if="exitDisabled">讲解已关闭。草稿可编辑，确认退出后可发送。</span>
      <span v-else>退出讲解尚未确认，草稿可编辑，确认后可发送。</span>
      <span v-if="exitStorageRestricted"> 退出状态仅保留在当前页面，刷新前请先确认。</span>
    </div>
    <div v-if="stoppingExitState === 'unconfirmed'" class="teach-back-banner__actions">
      <button type="button" class="ghost-button teach-back-action-btn" @click="emit('refresh-status')">
        查看最新状态
      </button>
      <button v-if="canRetryExit" type="button" class="ghost-button teach-back-action-btn" @click="emit('retry-exit')">
        重试退出
      </button>
    </div>
  </div>

  <div
    v-else-if="carryOver"
    class="teach-back-banner teach-back-banner--carry"
    role="status"
  >
    <div class="teach-back-banner__copy">
      <strong>上一问还在。可以接着问，也可以把刚才没讲明白的地方带过去。</strong>
      <span>
        {{ teachBackTargetLabel(carryOver.target) }}
        <template v-if="carryOver.lastUtterance"> · “{{ carryOver.lastUtterance }}”</template>
      </span>
    </div>
    <div class="teach-back-banner__actions">
      <button
        type="button"
        class="primary-button teach-back-action-btn"
        @click="emit('apply-carry-over')"
      >
        带上刚才的卡点
      </button>
      <button
        type="button"
        class="ghost-button teach-back-action-btn"
        @click="emit('dismiss-carry-over')"
      >
        不用带
      </button>
    </div>
  </div>

  <div
    v-else-if="canUndoCarryOver"
    class="teach-back-banner teach-back-banner--undo"
    role="status"
  >
    <span>已把刚才的卡点追加到草稿，确认或编辑后再由你发送。</span>
    <button
      type="button"
      class="ghost-button teach-back-action-btn"
      @click="emit('undo-carry-over')"
    >
      撤回带入
    </button>
  </div>
</template>
