<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { confirmDialog, promptDialog, toastError, toastSuccess } from '../utils/notify'

import {
  archiveAdminFeedback,
  banStudentFeedback,
  createAdminReleaseNote,
  fetchAdminFeedback,
  fetchAdminReleaseNotes,
  replyAdminFeedback,
  restoreAdminFeedback,
  type AdminFeedbackItem,
  type ReleaseNoteItem,
  unbanStudentFeedback,
  updateAdminReleaseNote,
} from '../utils/api'
import FeedbackImages from '../components/FeedbackImages.vue'

const loading = ref(false)
const releaseNotesLoading = ref(false)
const savingId = ref<number | null>(null)
const releaseNoteSaving = ref(false)
const items = ref<AdminFeedbackItem[]>([])
const releaseNotes = ref<ReleaseNoteItem[]>([])
const includeArchivedFeedback = ref(false)
const replyDrafts = reactive<Record<number, string>>({})
const releaseNoteForm = reactive({
  id: null as number | null,
  title: '',
  content: '',
  is_published: true,
})

const unrepliedCount = computed(() => items.value.filter((item) => !item.reply_content).length)
const archivedCount = computed(() => items.value.filter((item) => item.is_archived).length)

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
  const detail = (error as { response?: { data?: { detail?: string } } }).response?.data?.detail
  return detail || fallback
}

async function loadFeedback() {
  loading.value = true
  try {
    items.value = await fetchAdminFeedback(includeArchivedFeedback.value)
    for (const item of items.value) {
      replyDrafts[item.id] = item.reply_content || ''
    }
  } catch (error) {
    console.error(error)
    toastError('反馈列表加载失败')
  } finally {
    loading.value = false
  }
}

async function toggleArchivedFeedback() {
  includeArchivedFeedback.value = !includeArchivedFeedback.value
  await loadFeedback()
}

async function loadReleaseNotes() {
  releaseNotesLoading.value = true
  try {
    releaseNotes.value = await fetchAdminReleaseNotes()
  } catch (error) {
    console.error(error)
    toastError('更新日志加载失败')
  } finally {
    releaseNotesLoading.value = false
  }
}

function resetReleaseNoteForm() {
  releaseNoteForm.id = null
  releaseNoteForm.title = ''
  releaseNoteForm.content = ''
  releaseNoteForm.is_published = true
}

function editReleaseNote(item: ReleaseNoteItem) {
  releaseNoteForm.id = item.id
  releaseNoteForm.title = item.title
  releaseNoteForm.content = item.content
  releaseNoteForm.is_published = item.is_published
}

async function submitReleaseNote() {
  const title = releaseNoteForm.title.trim()
  const content = releaseNoteForm.content.trim()
  if (!title || !content) {
    toast('请填写更新日志标题和内容', 'info')
    return
  }
  releaseNoteSaving.value = true
  try {
    if (releaseNoteForm.id) {
      await updateAdminReleaseNote(releaseNoteForm.id, {
        title,
        content,
        is_published: releaseNoteForm.is_published,
      })
      toastSuccess('更新日志已保存')
    } else {
      await createAdminReleaseNote({
        title,
        content,
        is_published: releaseNoteForm.is_published,
      })
      toastSuccess(releaseNoteForm.is_published ? '更新日志已发布' : '更新日志草稿已保存')
    }
    resetReleaseNoteForm()
    await loadReleaseNotes()
  } catch (error) {
    console.error(error)
    toastError(responseDetail(error, '更新日志保存失败'))
  } finally {
    releaseNoteSaving.value = false
  }
}

async function saveReply(item: AdminFeedbackItem) {
  const reply = (replyDrafts[item.id] || '').trim()
  if (!reply) {
    toast('请填写回复内容', 'info')
    return
  }
  savingId.value = item.id
  let saved = false
  try {
    const updated = await replyAdminFeedback(item.id, { reply_content: reply })
    Object.assign(item, updated)
    replyDrafts[item.id] = updated.reply_content || reply
    toastSuccess('回复已保存')
    saved = true
  } catch (error) {
    console.error(error)
    toastError(responseDetail(error, '回复保存失败'))
  } finally {
    savingId.value = null
  }
  if (!saved) {
    return
  }
  try {
    await loadFeedback()
  } catch (error) {
    console.error(error)
    toast('回复已保存，但反馈列表刷新失败', 'warning')
  }
}

async function banFeedback(item: AdminFeedbackItem) {
  const reason = await promptDialog({
    title: '暂停反馈权限',
    message: `暂停 ${item.student_name} 的反馈权限，可填写原因。`,
    confirmText: '暂停',
    placeholder: '原因（可选）',
  })
  if (reason === null) {
    return
  }
  savingId.value = item.id
  try {
    await banStudentFeedback(item.student_id, { reason: reason.trim() || null })
    toastSuccess('已暂停该用户的反馈权限')
    await loadFeedback()
  } catch (error) {
    console.error(error)
    toastError(responseDetail(error, '反馈权限暂停失败'))
  } finally {
    savingId.value = null
  }
}

async function unbanFeedback(item: AdminFeedbackItem) {
  savingId.value = item.id
  try {
    await unbanStudentFeedback(item.student_id)
    toastSuccess('已恢复该用户的反馈权限')
    await loadFeedback()
  } catch (error) {
    console.error(error)
    toastError(responseDetail(error, '反馈权限恢复失败'))
  } finally {
    savingId.value = null
  }
}

async function archiveFeedback(item: AdminFeedbackItem) {
  savingId.value = item.id
  try {
    await archiveAdminFeedback(item.id)
    toastSuccess('反馈已归档')
    await loadFeedback()
  } catch (error) {
    console.error(error)
    toastError(responseDetail(error, '反馈归档失败'))
  } finally {
    savingId.value = null
  }
}

async function restoreFeedback(item: AdminFeedbackItem) {
  savingId.value = item.id
  try {
    await restoreAdminFeedback(item.id)
    toastSuccess('反馈已恢复到待处理列表')
    await loadFeedback()
  } catch (error) {
    console.error(error)
    toastError(responseDetail(error, '反馈恢复失败'))
  } finally {
    savingId.value = null
  }
}

onMounted(() => {
  void loadFeedback()
  void loadReleaseNotes()
})
</script>

<template>
  <section class="dashboard-stack">
    <div class="panel-header">
      <div>
        <p class="eyebrow">Feedback</p>
        <h2>意见反馈管理</h2>
        <p class="panel-subcopy">查看师生提交的意见，回复后提交人可在自己的反馈页看到处理结果。</p>
      </div>
      <div class="toolbar">
        <span class="detail-chip">待回复 {{ unrepliedCount }}</span>
        <span v-if="includeArchivedFeedback" class="detail-chip detail-chip--muted">已归档 {{ archivedCount }}</span>
        <button class="ghost-button" :disabled="loading" @click="toggleArchivedFeedback">
          {{ includeArchivedFeedback ? '隐藏已归档' : '显示已归档' }}
        </button>
        <button class="ghost-button" :disabled="loading" @click="loadFeedback">刷新</button>
      </div>
    </div>

    <section v-if="!loading" class="panel feedback-admin-list">
      <article
        v-for="item in items"
        :key="item.id"
        :class="['feedback-admin-card', { 'feedback-admin-card--archived': item.is_archived }]"
      >
        <div class="feedback-admin-head">
          <div>
            <strong>{{ item.student_name }}</strong>
            <span>{{ item.submitter_role === 'teacher' ? '教师' : item.classroom_label || item.grade_label || '未分班' }} · {{ item.student_username }}</span>
          </div>
          <div class="detail-chip-group">
            <span :class="['detail-chip', { 'detail-chip--muted': item.reply_content }]">
              {{ item.reply_content ? '已回复' : '待回复' }}
            </span>
            <span :class="['detail-chip', { 'detail-chip--muted': item.student_feedback_banned }]">
              {{ item.student_feedback_banned ? '反馈已暂停' : '可反馈' }}
            </span>
            <span v-if="item.is_archived" class="detail-chip detail-chip--muted">
              已归档
            </span>
          </div>
        </div>
        <div class="feedback-admin-content">
          <p>{{ item.content }}</p>
          <FeedbackImages :attachments="item.attachments || []" />
          <span>
            提交 {{ formatTime(item.created_at) }}
            <template v-if="item.archived_at"> · 归档 {{ formatTime(item.archived_at) }}</template>
          </span>
        </div>
        <div class="feedback-admin-reply">
          <textarea
            v-model="replyDrafts[item.id]"
            class="textarea"
            maxlength="1000"
            rows="3"
            placeholder="回复意见"
            :disabled="savingId === item.id"
          ></textarea>
          <div class="row-actions">
            <span v-if="item.reply_content" class="panel-subcopy">
              上次回复：{{ item.replied_by_name || '管理员' }} · {{ formatTime(item.replied_at) }}
            </span>
            <button class="primary-button" :disabled="savingId === item.id" @click="saveReply(item)">
              保存回复
            </button>
            <button
              v-if="!item.is_archived"
              class="ghost-button"
              :disabled="savingId === item.id"
              @click="archiveFeedback(item)"
            >
              归档
            </button>
            <button
              v-else
              class="ghost-button"
              :disabled="savingId === item.id"
              @click="restoreFeedback(item)"
            >
              恢复
            </button>
            <button
              v-if="!item.student_feedback_banned"
              class="ghost-button ghost-button--danger"
              :disabled="savingId === item.id"
              @click="banFeedback(item)"
            >
              暂停反馈
            </button>
            <button
              v-else
              class="ghost-button"
              :disabled="savingId === item.id"
              @click="unbanFeedback(item)"
            >
              恢复反馈
            </button>
          </div>
        </div>
      </article>
      <p v-if="!items.length" class="panel-subcopy">
        {{ includeArchivedFeedback ? '暂无反馈。' : '暂无待处理反馈，可切换查看已归档记录。' }}
      </p>
    </section>

    <section class="panel release-note-admin-panel">
      <div class="panel-header panel-header--wrap">
        <div>
          <p class="eyebrow">Release Notes</p>
          <h2>发布更新日志</h2>
          <p class="panel-subcopy">发布后，师生会在「意见反馈」的「更新日志」看到红点提醒。</p>
        </div>
        <button v-if="releaseNoteForm.id" class="ghost-button" :disabled="releaseNoteSaving" @click="resetReleaseNoteForm">
          取消编辑
        </button>
      </div>
      <form class="feedback-admin-reply release-note-form" @submit.prevent="submitReleaseNote">
        <input
          v-model="releaseNoteForm.title"
          class="feedback-input"
          type="text"
          maxlength="120"
          placeholder="更新日志标题"
          aria-label="更新日志标题"
          :disabled="releaseNoteSaving"
        />
        <textarea
          v-model="releaseNoteForm.content"
          class="textarea"
          maxlength="5000"
          rows="6"
          placeholder="面向师生的更新说明"
          :disabled="releaseNoteSaving"
        ></textarea>
        <label class="release-note-publish-toggle">
          <input v-model="releaseNoteForm.is_published" type="checkbox" />
          立即发布
        </label>
        <div class="row-actions">
          <span class="panel-subcopy">{{ releaseNoteForm.content.trim().length }}/5000</span>
          <button class="primary-button" type="submit" :disabled="releaseNoteSaving">
            {{ releaseNoteForm.id ? '保存更新日志' : '发布更新日志' }}
          </button>
        </div>
      </form>
    </section>

    <section v-if="!releaseNotesLoading" class="panel feedback-admin-list">
      <div class="panel-header">
        <div>
          <p class="eyebrow">Release History</p>
          <h2>更新日志记录</h2>
        </div>
        <button class="ghost-button" :disabled="releaseNotesLoading" @click="loadReleaseNotes">刷新</button>
      </div>
      <article v-for="item in releaseNotes" :key="item.id" class="feedback-admin-card">
        <div class="feedback-admin-head">
          <div>
            <strong>{{ item.title }}</strong>
            <span>{{ item.is_published ? `已发布 · ${formatTime(item.published_at)}` : '草稿' }}</span>
          </div>
          <button class="ghost-button" :disabled="releaseNoteSaving" @click="editReleaseNote(item)">编辑</button>
        </div>
        <div class="feedback-admin-content">
          <p>{{ item.content }}</p>
        </div>
      </article>
      <p v-if="!releaseNotes.length" class="panel-subcopy">暂无更新日志。</p>
    </section>
  </section>
</template>

<style scoped>
.feedback-admin-list {
  display: grid;
  gap: 14px;
}

.feedback-admin-card {
  display: grid;
  gap: 14px;
  padding: 16px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: rgba(255, 252, 246, 0.72);
}

.feedback-admin-card--archived {
  background: rgba(245, 246, 248, 0.76);
}

.feedback-admin-head,
.feedback-admin-content,
.feedback-admin-reply {
  display: grid;
  gap: 10px;
}

.feedback-admin-head {
  grid-template-columns: minmax(0, 1fr) auto;
  align-items: start;
}

.feedback-admin-head span,
.feedback-admin-content span {
  color: var(--muted);
}

.feedback-admin-content p {
  margin: 0;
  white-space: pre-wrap;
}

.release-note-admin-panel {
  display: grid;
  gap: 14px;
}

.release-note-form {
  border: 0;
  padding: 0;
  background: transparent;
}

.release-note-publish-toggle {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  color: var(--muted);
}

@media (max-width: 780px) {
  .feedback-admin-head {
    grid-template-columns: 1fr;
  }
}

.feedback-input {
  width: 100%;
  min-height: 40px;
  padding: 7px 10px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: #fff;
  color: var(--ink);
  font: inherit;
  box-sizing: border-box;
}

.feedback-input:disabled {
  opacity: 0.6;
}
</style>
