<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'

import {
  QUICK_GUIDE_SECTIONS,
  filterQuickGuideSections,
  type QuickGuideTab,
} from '../utils/quickGuide'

const props = withDefaults(defineProps<{
  visible: boolean
  initialTab?: QuickGuideTab
}>(), {
  initialTab: 'all',
})

const emit = defineEmits<{
  'update:visible': [value: boolean]
}>()

const activeTab = ref<QuickGuideTab>('all')
const bodyRef = ref<HTMLElement | null>(null)

const tabs: { id: QuickGuideTab; label: string }[] = [
  { id: 'all', label: '全部' },
  ...QUICK_GUIDE_SECTIONS.map((section) => ({ id: section.id, label: section.shortLabel })),
]

const visibleSections = computed(() => filterQuickGuideSections(activeTab.value))

watch(
  () => props.visible,
  (visible) => {
    if (!visible) {
      return
    }
    activeTab.value = props.initialTab || 'all'
    void nextTick(() => {
      if (bodyRef.value) {
        bodyRef.value.scrollTop = 0
      }
    })
  },
)

function selectTab(tab: QuickGuideTab) {
  activeTab.value = tab
  if (bodyRef.value) {
    bodyRef.value.scrollTop = 0
  }
}

function close() {
  emit('update:visible', false)
}
</script>

<template>
  <van-dialog
    :show="visible"
    title="简明使用指南"
    class="quick-guide-dialog"
    :show-confirm-button="false"
    :show-cancel-button="false"
    :close-on-click-overlay="true"
    teleport="body"
    @update:show="emit('update:visible', $event)"
  >
    <p class="quick-guide-dialog__subtitle">
      集中说明拍照传题、公式编辑、学习记录等常用操作，随时可从左侧“指南”打开。
    </p>
    <div class="quick-guide-tabs" role="tablist" aria-label="指南分类">
      <button
        v-for="tab in tabs"
        :key="tab.id"
        type="button"
        role="tab"
        class="quick-guide-tab"
        :aria-selected="activeTab === tab.id"
        aria-controls="quick-guide-panel"
        @click="selectTab(tab.id)"
      >
        {{ tab.label }}
      </button>
    </div>
    <div id="quick-guide-panel" ref="bodyRef" class="quick-guide-body" role="tabpanel">
      <section v-for="section in visibleSections" :key="section.id" class="quick-guide-card">
        <h3>{{ section.title }}</h3>
        <p class="quick-guide-card__summary">{{ section.summary }}</p>
        <ol class="quick-guide-list">
          <li v-for="(step, idx) in section.steps" :key="idx">{{ step }}</li>
        </ol>
        <p v-if="section.tip" class="quick-guide-tip">{{ section.tip }}</p>
      </section>
    </div>
    <div class="quick-guide-dialog__footer">
      <span class="quick-guide-dialog__note">查看指南不会影响当前对话和草稿。</span>
      <button type="button" class="primary-button" @click="close">知道了</button>
    </div>
  </van-dialog>
</template>

<style scoped>
.quick-guide-dialog {
  width: min(720px, 94vw);
}

.quick-guide-dialog :deep(.van-dialog__content) {
  max-height: 72vh;
}

.quick-guide-dialog :deep(.quick-guide-body) {
  overflow-y: auto;
}
</style>
