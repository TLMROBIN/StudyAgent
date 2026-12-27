<script setup lang="ts">
import { onMounted, ref } from 'vue'
import CampusTrialNotice from './CampusTrialNotice.vue'
import { link, openResource } from '../utils/integration'

const props = defineProps<{ conversation: number; message: number; scroll: () => number }>()
const questions = ref<any[]>([])
const animations = ref<any[]>([])
const expanded = ref(false)
const auto = ref(false)
const failed = ref(false)
onMounted(async () => {
  try {
    const { data: config } = await link('config')
    if (!config.recommendations) return
    const { data } = await link('recommendations', {
      source: { kind: 'chat', conversation_id: props.conversation, message_id: props.message },
    })
    questions.value = data.questions
    animations.value = data.animations
    auto.value = expanded.value = config.auto_expand
  } catch {
    /* No placeholder when the source is offline. */
  }
})
async function choose(item: any) {
  failed.value = false
  const target = item.question_id
    ? { app: 'hsp', question_id: item.question_id, version: item.version }
    : { app: 'edusimu', animation_id: item.animation_id, version: item.version }
  try {
    await openResource(props.conversation, props.message, target, props.scroll())
  } catch {
    failed.value = true
  }
}
async function preference() {
  try {
    auto.value = (await link('preference', { auto_expand: !auto.value }, 'PUT')).data.auto_expand
  } catch {
    failed.value = true
  }
}
</script>
<template>
  <div v-if="questions.length || animations.length" class="physics-links">
    <button :aria-expanded="expanded" @click="expanded = !expanded">
      <span v-if="questions.length">相关练习 {{ questions.length }}</span>
      <span v-if="animations.length">相关动画 {{ animations.length }}</span>
      {{ expanded ? '收起' : '展开' }}
    </button>
    <template v-if="expanded">
      <CampusTrialNotice compact />
      <button v-for="q in questions" :key="q.question_id" @click="choose(q)">
        {{ q.child_label }} {{ q.preview }}
      </button>
      <button v-for="a in animations" :key="a.animation_id" @click="choose(a)">
        {{ a.title }}　{{ a.summary }}
      </button>
      <button :aria-pressed="auto" @click="preference">{{ auto ? '取消自动展开' : '以后自动展开' }}</button>
    </template>
    <p v-if="failed" role="alert">暂时无法打开，请重试或刷新学习记录。</p>
  </div>
</template>
<style scoped>
.physics-links button {
  min-width: 44px;
  min-height: 44px;
  margin: 6px 6px 0 0;
  padding: 8px 14px;
  border: 1px solid #9db9be;
  background: #f2fbfa;
  color: #11565a;
  border-radius: 12px;
  line-height: 1.55;
  text-align: left;
  overflow-wrap: anywhere;
}
.physics-links span {
  margin-right: 12px;
}
</style>
