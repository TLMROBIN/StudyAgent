<script setup lang="ts">
import { prepareChatImageUpload } from '../utils/chatImageUpload'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { toastError, toastSuccess } from '../utils/notify'

import {
  createFeedback,
  fetchFeedbackUnreadSummary,
  fetchMyFeedback,
  fetchReleaseNotes,
  markFeedbackRead,
  markReleaseNoteRead,
  type FeedbackUnreadSummary,
  type ReleaseNoteItem,
  type StudentFeedbackItem,
} from '../utils/api'
import FeedbackImages from '../components/FeedbackImages.vue'
import { useAuthStore } from '../stores/auth'
import { loadFeedbackDraft, saveFeedbackDraft } from '../utils/feedbackDraft'

type FeedbackSection = 'feedback' | 'release-notes'
type PendingFeedbackImage = {
  id: string
  file: File
  url: string
}

const MAX_FEEDBACK_IMAGES = 6
const authStore = useAuthStore()
const draftOwnerId = authStore.user?.id
const draft = draftOwnerId ? loadFeedbackDraft(draftOwnerId) : { text: '', files: [] }
let mounted = true

const loading = ref(false)
const releaseNotesLoading = ref(false)
const saving = ref(false)
const content = ref(draft.text)
const cameraInputRef = ref<HTMLInputElement | null>(null)
const galleryInputRef = ref<HTMLInputElement | null>(null)
const fileInputRef = ref<HTMLInputElement | null>(null)
const preparingImages = ref(false)
const draftImagePreview = ref<PendingFeedbackImage | null>(null)
const selectedImages = ref<PendingFeedbackImage[]>(draft.files.map((file, index) => ({
  id: `restored-${index}`, file, url: URL.createObjectURL(file),
})))

function persistDraft() {
  if (draftOwnerId && authStore.user?.id === draftOwnerId && authStore.accessToken) {
    saveFeedbackDraft(draftOwnerId, content.value, selectedImages.value.map((item) => item.file))
  }
}

watch(content, persistDraft)
const activeSection = ref<FeedbackSection>('feedback')
const items = ref<StudentFeedbackItem[]>([])
const releaseNotes = ref<ReleaseNoteItem[]>([])
const dailyLimit = ref(2)
const dailyRemaining = ref(0)
const feedbackBanned = ref(false)
const unreadSummary = ref<FeedbackUnreadSummary>({
  unread_feedback_replies: 0,
  unread_release_notes: 0,
  has_unread: false,
})

const hasUnreadFeedbackReplies = computed(() => unreadSummary.value.unread_feedback_replies > 0)
const hasUnreadReleaseNotes = computed(() => unreadSummary.value.unread_release_notes > 0)

function formatTime(value?: string | null) {
  if (!value) {
    return '-'
  }
  return new Date(value).toLocaleString('zh-CN', {
    timeZone: 'Asia/Shanghai',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
  })
}

function responseDetail(error: unknown, fallback: string) {
  const response = (error as { response?: { status?: number; data?: { detail?: unknown } } }).response
  if (response?.status === 413) return '图片总大小超过上传限制，请减少图片后重试；文字和图片已保留'
  const detail = response?.data?.detail
  return typeof detail === 'string' ? detail : `${fallback}，文字和图片已保留，请重试`
}

async function loadFeedback() {
  loading.value = true
  try {
    const data = await fetchMyFeedback()
    items.value = data.items
    dailyLimit.value = data.daily_limit
    dailyRemaining.value = data.daily_remaining
    feedbackBanned.value = data.feedback_banned
    unreadSummary.value.unread_feedback_replies = data.unread_reply_count
    unreadSummary.value.has_unread = unreadSummary.value.unread_feedback_replies + unreadSummary.value.unread_release_notes > 0
  } catch (error) {
    console.error(error)
    toastError('反馈记录加载失败')
  } finally {
    loading.value = false
  }
}

async function loadUnreadSummary() {
  try {
    unreadSummary.value = await fetchFeedbackUnreadSummary()
  } catch (error) {
    console.error(error)
  }
}

async function loadReleaseNotes() {
  releaseNotesLoading.value = true
  try {
    const data = await fetchReleaseNotes()
    releaseNotes.value = data.items
    unreadSummary.value.unread_release_notes = data.unread_count
    unreadSummary.value.has_unread = unreadSummary.value.unread_feedback_replies + unreadSummary.value.unread_release_notes > 0
  } catch (error) {
    console.error(error)
    toastError('更新日志加载失败')
  } finally {
    releaseNotesLoading.value = false
  }
}

async function switchSection(section: FeedbackSection) {
  activeSection.value = section
  if (section === 'release-notes') {
    await loadReleaseNotes()
  } else {
    await loadFeedback()
  }
}

async function markFeedbackItemRead(item: StudentFeedbackItem) {
  if (!item.student_unread) {
    return
  }
  try {
    const updated = await markFeedbackRead(item.id)
    items.value = items.value.map((current) => (current.id === updated.id ? updated : current))
    await loadUnreadSummary()
  } catch (error) {
    console.error(error)
  }
}

async function markReleaseNoteItemRead(item: ReleaseNoteItem) {
  if (item.is_read) {
    return
  }
  try {
    const updated = await markReleaseNoteRead(item.id)
    releaseNotes.value = releaseNotes.value.map((current) => (current.id === updated.id ? updated : current))
    await loadUnreadSummary()
  } catch (error) {
    console.error(error)
  }
}

async function submitFeedback() {
  const text = content.value.trim()
  if (!text) {
    toast('请先填写反馈内容', 'info')
    return
  }
  saving.value = true
  try {
    const files = selectedImages.value.map((item) => item.file)
    await createFeedback({ content: text, images: files })
    if (!mounted) {
      if (draftOwnerId && authStore.user?.id === draftOwnerId && authStore.accessToken) {
        const saved = loadFeedbackDraft(draftOwnerId)
        if (saved.text.trim() === text && saved.files.length === files.length
          && saved.files.every((file, index) => file === files[index])) {
          saveFeedbackDraft(draftOwnerId, '', [])
        }
      }
      return
    }
    content.value = ''
    clearSelectedImages()
    persistDraft()
    toastSuccess('反馈已提交')
    await loadFeedback()
  } catch (error) {
    console.error(error)
    toastError(responseDetail(error, '反馈提交失败'))
  } finally {
    saving.value = false
  }
}

function resetImageInputs() {
  if (cameraInputRef.value) {
    cameraInputRef.value.value = ''
  }
  if (galleryInputRef.value) {
    galleryInputRef.value.value = ''
  }
}

async function addSelectedImages(event: Event) {
  const input = event.target as HTMLInputElement | null
  const files = Array.from(input?.files || [])
  if (input) input.value = ''
  if (!files.length || preparingImages.value) return
  preparingImages.value = true
  try {
    for (const file of files) {
      if (selectedImages.value.length >= MAX_FEEDBACK_IMAGES) {
        toast(`每次最多上传 ${MAX_FEEDBACK_IMAGES} 张图片`, 'warning')
        break
      }
      try {
        const { file: normalized } = await prepareChatImageUpload(file)
        if (!mounted || authStore.user?.id !== draftOwnerId) break
        selectedImages.value.push({
          id: `${Date.now()}-${Math.random().toString(16).slice(2)}`,
          file: normalized,
          url: URL.createObjectURL(normalized),
        })
        persistDraft()
      } catch (error) {
        toastError(error instanceof Error ? error.message : '图片处理失败，请重试')
      }
    }
  } finally {
    preparingImages.value = false
    resetImageInputs()
  }
}

function removeSelectedImage(id: string) {
  if (saving.value || preparingImages.value) return
  const target = selectedImages.value.find((item) => item.id === id)
  if (target) {
    if (draftImagePreview.value?.id === id) draftImagePreview.value = null
    URL.revokeObjectURL(target.url)
  }
  selectedImages.value = selectedImages.value.filter((item) => item.id !== id)
  persistDraft()
}

function clearSelectedImages() {
  draftImagePreview.value = null
  selectedImages.value.forEach((item) => URL.revokeObjectURL(item.url))
  selectedImages.value = []
  resetImageInputs()
}

onBeforeUnmount(() => {
  mounted = false
  persistDraft()
  clearSelectedImages()
})

onMounted(() => {
  void loadFeedback()
  void loadReleaseNotes()
  void loadUnreadSummary()
})
</script>

<template>
  <section class="dashboard-stack student-feedback-page">
    <section class="panel">
      <div class="panel-header panel-header--wrap">
        <div>
          <h2>意见反馈</h2>
        </div>
        <div class="feedback-header-actions">
          <div class="history-tabs feedback-section-tabs" role="tablist" aria-label="反馈分区">
            <button type="button" role="tab" class="history-tab" :class="{ 'history-tab--active': activeSection === 'feedback' }" :aria-selected="activeSection === 'feedback'" @click="switchSection('feedback')">意见反馈<span v-if="hasUnreadFeedbackReplies" class="unread-dot unread-feedback-dot"></span></button>
            <button type="button" role="tab" class="history-tab" :class="{ 'history-tab--active': activeSection === 'release-notes' }" :aria-selected="activeSection === 'release-notes'" @click="switchSection('release-notes')">更新日志<span v-if="hasUnreadReleaseNotes" class="unread-dot unread-release-dot"></span></button>
          </div>
          <button type="button" class="icon-btn-refresh" aria-label="刷新反馈" title="刷新" :disabled="loading || releaseNotesLoading" @click="activeSection === 'feedback' ? loadFeedback() : loadReleaseNotes()"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 12a9 9 0 1 1-2.64-6.36"/><path d="M21 3v6h-6"/></svg></button>
        </div>
      </div>
      <div v-if="activeSection === 'feedback'" class="detail-chip-group feedback-quota">
        <span :class="['detail-chip', { 'detail-chip--muted': feedbackBanned }]">
          {{ feedbackBanned ? '反馈权限已暂停' : `今日剩余 ${dailyRemaining} / ${dailyLimit} 次` }}
        </span>
      </div>
      <form v-if="activeSection === 'feedback'" class="feedback-form" @submit.prevent="submitFeedback">
        <input
          ref="cameraInputRef"
          type="file"
          accept="image/*"
          capture="environment"
          multiple
          style="display: none"
          @change="addSelectedImages"
        />
        <input
          ref="galleryInputRef"
          type="file"
          accept="image/*"
          multiple
          style="display: none"
          @change="addSelectedImages"
        />
        <textarea
          v-model="content"
          class="textarea"
          maxlength="1000"
          rows="4"
          aria-label="反馈内容"
          :disabled="saving || preparingImages || feedbackBanned || dailyRemaining <= 0"
          placeholder="请描述你遇到的问题、建议或希望改进的地方"
        ></textarea>
        <div class="feedback-upload-row">
          <input ref="fileInputRef" type="file" multiple style="display: none" @change="addSelectedImages" />
          <button type="button" class="ghost-button" :disabled="saving || preparingImages || feedbackBanned || dailyRemaining <= 0 || selectedImages.length >= MAX_FEEDBACK_IMAGES" @click="fileInputRef?.click()">从文件选择</button>
          <button
            class="ghost-button"
            type="button"
            :disabled="saving || preparingImages || feedbackBanned || dailyRemaining <= 0 || selectedImages.length >= MAX_FEEDBACK_IMAGES"
            @click="galleryInputRef?.click()"
          >
            相册
          </button>
          <button
            class="ghost-button"
            type="button"
            :disabled="saving || preparingImages || feedbackBanned || dailyRemaining <= 0 || selectedImages.length >= MAX_FEEDBACK_IMAGES"
            @click="cameraInputRef?.click()"
          >
            拍照
          </button>
          <span class="panel-subcopy">已选 {{ selectedImages.length }} / {{ MAX_FEEDBACK_IMAGES }} 张</span>
        </div>
        <div v-if="selectedImages.length" class="feedback-image-grid">
          <div v-for="(image, index) in selectedImages" :key="image.id" class="feedback-image-item">
            <button class="feedback-image-thumb" type="button" :aria-label="`预览第 ${index + 1} 张图片`" @click="draftImagePreview = image">
              <img :src="image.url" alt="" />
            </button>
            <button
              class="feedback-image-remove"
              type="button"
              :aria-label="`移除第 ${index + 1} 张图片`"
              :disabled="saving || preparingImages"
              @click="removeSelectedImage(image.id)"
            >×</button>
          </div>
        </div>
        <van-dialog
          :show="draftImagePreview !== null"
          title="反馈图片预览"
          class="feedback-preview-dialog"
          :show-confirm-button="false"
          :show-cancel-button="false"
          :teleport="undefined"
          @update:show="draftImagePreview = null"
        >
          <img v-if="draftImagePreview" class="feedback-draft-preview" :src="draftImagePreview.url" :alt="draftImagePreview.file.name" />
        </van-dialog>
        <div class="row-actions">
          <span class="panel-subcopy">{{ content.trim().length }}/1000</span>
          <button
            class="primary-button"
            type="submit"
            :disabled="saving || preparingImages || feedbackBanned || dailyRemaining <= 0"
          >
            提交反馈
          </button>
        </div>
      </form>
    </section>

    <section v-if="activeSection === 'feedback'" class="panel">
      <div class="panel-header">
        <div>
          <h2>我的反馈记录</h2>
        </div>
      </div>
      <div v-if="!loading" class="table-like feedback-list">
        <article v-for="item in items" :key="item.id" class="table-row table-row-wrap feedback-row" @click="markFeedbackItemRead(item)">
          <div class="table-main table-main--grow">
            <strong class="feedback-history-content">
              <span v-if="item.student_unread" class="unread-dot unread-feedback-dot"></span>
              {{ item.content }}
            </strong>
            <span>提交 {{ formatTime(item.created_at) }}</span>
          </div>
          <FeedbackImages :attachments="item.attachments || []" />
          <div v-if="item.reply_content" class="feedback-reply">
            <strong>管理员回复</strong>
            <p>{{ item.reply_content }}</p>
            <span>{{ item.replied_by_name || '管理员' }} · {{ formatTime(item.replied_at) }}</span>
          </div>
          <span v-else class="detail-chip detail-chip--muted">等待回复</span>
        </article>
        <p v-if="!items.length" class="panel-subcopy">暂无反馈记录。</p>
      </div>
    </section>

    <section v-else class="panel">
      <div class="panel-header">
        <div>
          <h2>更新日志</h2>
          <p class="panel-subcopy">查看管理员发布的功能更新、使用说明和重要调整。</p>
        </div>
      </div>
      <div v-if="!releaseNotesLoading" class="table-like feedback-list">
        <article
          v-for="item in releaseNotes"
          :key="item.id"
          class="table-row table-row-wrap feedback-row release-note-row"
          @click="markReleaseNoteItemRead(item)"
        >
          <div class="table-main table-main--grow">
            <strong>
              <span v-if="!item.is_read" class="unread-dot unread-release-dot"></span>
              {{ item.title }}
            </strong>
            <span>发布 {{ formatTime(item.published_at || item.created_at) }}</span>
          </div>
          <p class="release-note-content">{{ item.content }}</p>
        </article>
        <p v-if="!releaseNotes.length" class="panel-subcopy">暂无更新日志。</p>
      </div>
    </section>
  </section>
</template>

<style scoped>
.feedback-preview-dialog {
  width: min(90vw, 720px);
}

.feedback-header-actions {
  display: flex;
  align-items: center;
  gap: 12px;
}

/* 分区切换：M3 下划线 tab，压窄宽度 */
.feedback-section-tabs { min-width: 220px; }
.feedback-section-tabs .history-tab { min-height: 32px; display: inline-flex; align-items: center; justify-content: center; }

.feedback-form {
  display: grid;
  gap: 14px;
  margin-top: 18px;
}

.feedback-quota {
  margin-top: 12px;
}

.feedback-upload-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
}

.feedback-image-grid {
  display: grid;
  gap: 10px;
  grid-template-columns: repeat(auto-fit, minmax(112px, 140px));
}

.feedback-image-thumb {
  display: grid;
  gap: 6px;
  min-width: 0;
  padding: 8px;
  border: 0;
  border-radius: 12px;
  background: rgba(96, 116, 148, 0.1);
  color: var(--muted);
  text-decoration: none;
  cursor: pointer;
}

.feedback-image-thumb img {
  width: 100%;
  aspect-ratio: 1;
  object-fit: cover;
  border-radius: 6px;
  background: #fff;
}

.feedback-image-thumb span {
  overflow: hidden;
  font-size: 12px;
  text-align: center;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.feedback-image-item {
  position: relative;
  min-width: 0;
}

.feedback-image-item .feedback-image-thumb {
  width: 100%;
}

.feedback-image-remove {
  position: absolute;
  top: 2px;
  right: 2px;
  min-width: 40px;
  min-height: 40px;
  border: 0;
  border-radius: 50%;
  background: rgba(255, 255, 255, 0.92);
  color: var(--ink);
  font-size: 22px;
  line-height: 1;
  cursor: pointer;
  box-shadow: 0 1px 4px rgba(24, 33, 47, 0.14);
}

.feedback-draft-preview {
  display: block;
  max-width: 100%;
  max-height: 70vh;
  margin: auto;
}

.feedback-list {
  display: grid;
  gap: 12px;
}

.feedback-row {
  align-items: start;
}

.feedback-history-content {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.feedback-reply {
  display: grid;
  gap: 6px;
  min-width: min(360px, 100%);
  padding: 14px 16px;
  border: 0;
  border-radius: 14px;
  background: rgba(96, 116, 148, 0.1);
}

.feedback-reply p {
  margin: 0;
  white-space: pre-wrap;
}

.feedback-reply span {
  color: var(--muted);
}

.unread-dot {
  display: inline-block;
  width: 8px;
  height: 8px;
  margin-right: 6px;
  border-radius: 999px;
  background: #dc2626;
  box-shadow: 0 0 0 3px rgba(220, 38, 38, 0.12);
  vertical-align: middle;
}

.release-note-row {
  cursor: pointer;
}

.release-note-content {
  margin: 0;
  white-space: pre-wrap;
}
</style>
