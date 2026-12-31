<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import axios from 'axios'

import { useAuthorizedAssets } from '../composables/useAuthorizedAssets'
import { api, type KnowledgeAsset } from '../utils/api'
import { infoDialog, toastError, toastSuccess, toast } from '../utils/notify'
import { collectInlineAssetIds, renderRichText, type InlineRichTextAsset } from '../utils/richText'

interface KnowledgeDoc {
  id: number
  subject: string
  filename: string
  mime_type: string
  size_bytes: number
  resource_type: string
  grade?: number | null
  chapter?: string | null
  section?: string | null
  difficulty?: string | null
  tags: string[]
  status: string
  has_active_task: boolean
  error_message?: string | null
  created_at: string
  chunk_total: number
  question_chunk_count: number
  answer_count: number
  explanation_count: number
  image_count: number
  split_mode: string
  count_mismatch: boolean
  count_mismatch_kind: string
}

interface ImportTask {
  id: number
  document_id: number
  celery_task_id?: string | null
  progress: number
  status: string
  error_message?: string | null
  status_message: string
  document_filename?: string | null
  document_subject?: string | null
  created_at: string
  updated_at: string
}

interface StatusSummary {
  total: number
  active: number
  failed: number
  completed: number
  cancelled: number
}

interface PaginatedTaskResponse {
  items: ImportTask[]
  page: number
  page_size: number
  total: number
  summary: StatusSummary
}

interface PaginatedDocumentResponse {
  items: KnowledgeDoc[]
  page: number
  page_size: number
  total: number
  summary: StatusSummary
}

interface PaginatedQuestionResponse {
  items: KnowledgeQuestion[]
  page: number
  page_size: number
  total: number
}

interface SuggestionItem {
  value: string
}

interface KnowledgeStructureOption {
  chapter: string
  sections: string[]
}

interface KnowledgeChunk {
  id: number
  document_id: number
  chunk_index: number
  content: string
  subject: string
  resource_type: string
  grade?: number | null
  chapter?: string | null
  section?: string | null
  difficulty?: string | null
  tags: string[]
  chunk_kind?: string | null
  question_number?: string | null
  question_text?: string | null
  answer_text?: string | null
  explanation_text?: string | null
  is_disabled: boolean
  contains_images: boolean
  image_count: number
  assets: KnowledgeAsset[]
}

interface KnowledgeQuestion {
  id: number
  document_id: number
  document_filename?: string | null
  subject: string
  resource_type: string
  grade?: number | null
  chapter?: string | null
  section?: string | null
  difficulty?: string | null
  tags: string[]
  question_number?: string | null
  question_text: string
  is_disabled: boolean
  contains_images: boolean
  image_count: number
  assets: KnowledgeAsset[]
  created_at: string
  updated_at: string
}

interface ChunkPreviewSummary {
  totalChunks: number
  questionChunks: number
  answerCount: number
  explanationCount: number
  imageCount: number
  chapterCount: number
  sectionCount: number
  chapters: string[]
  sections: string[]
  splitMode: string
  warnings: string[]
}

const subjectOptions = ['语文', '数学', '英语', '物理', '化学', '生物', '政治', '历史', '地理']
const gradeOptions = [
  { label: '不限年级', value: null },
  { label: '高一', value: 1 },
  { label: '高二', value: 2 },
  { label: '高三', value: 3 },
]
const resourceTypeOptions = [
  { value: 'knowledge_note', label: '知识讲义' },
  { value: 'textbook', label: '教材' },
  { value: 'exercise', label: '习题例题' },
  { value: 'question_set', label: '题库试卷' },
  { value: 'extension', label: '拓展资料' },
]
const difficultyOptions = [
  { value: 'basic', label: '基础' },
  { value: 'standard', label: '标准' },
  { value: 'advanced', label: '提高' },
  { value: 'challenge', label: '挑战' },
]
const questionResourceTypes = new Set(['exercise', 'question_set'])
const statusOptions = [
  { value: 'all', label: '全部状态' },
  { value: 'pending', label: '等待中' },
  { value: 'processing', label: '处理中' },
  { value: 'completed', label: '已完成' },
  { value: 'failed', label: '失败' },
  { value: 'cancelled', label: '已取消' },
]
const TASKS_PAGE_SIZE = 10
const DOCUMENTS_PAGE_SIZE = 20
const QUESTIONS_PAGE_SIZE = 20
const emptySummary = (): StatusSummary => ({
  total: 0,
  active: 0,
  failed: 0,
  completed: 0,
  cancelled: 0,
})

const uploadForm = reactive({
  subject: '数学',
  resource_type: 'knowledge_note',
  grade: null as number | null,
  chapter: '',
  section: '',
  difficulty: '',
  tags: '',
})

const editDialogVisible = ref(false)
const editSaving = ref(false)
const editingDocumentId = ref<number | null>(null)
const editingOriginalResourceType = ref('knowledge_note')
const editForm = reactive({
  resource_type: 'knowledge_note',
  grade: null as number | null,
  chapter: '',
  section: '',
  difficulty: '',
  tags: '',
})

const batchDialogVisible = ref(false)
const batchSaving = ref(false)
const batchForm = reactive({
  apply_resource_type: false,
  resource_type: 'knowledge_note',
  apply_grade: false,
  grade: null as number | null,
  apply_chapter: false,
  chapter: '',
  apply_section: false,
  section: '',
  apply_difficulty: false,
  difficulty: '',
  apply_tags: false,
  tags: '',
})

const documents = ref<KnowledgeDoc[]>([])
const questions = ref<KnowledgeQuestion[]>([])
const tasks = ref<ImportTask[]>([])
const latestTask = ref<ImportTask | null>(null)
const previewDialogVisible = ref(false)
const previewLoading = ref(false)
const previewDocumentId = ref<number | null>(null)
const previewDocumentSnapshot = ref<KnowledgeDoc | null>(null)
const previewChunks = ref<KnowledgeChunk[]>([])
const previewError = ref('')
const selectedDocumentIds = ref<number[]>([])
const taskStatusFilter = ref('all')
const taskPage = ref(1)
const documentSubjectFilter = ref('all')
const documentStatusFilter = ref('all')
const documentResourceTypeFilter = ref('all')
const documentGradeFilter = ref<'all' | number>('all')
const documentDifficultyFilter = ref('all')
const documentChapterFilter = ref('')
const documentSectionFilter = ref('')
const documentTagFilter = ref('')
const documentKeyword = ref('')
const documentPage = ref(1)
const questionSubjectFilter = ref('all')
const questionResourceTypeFilter = ref<'all' | 'exercise' | 'question_set'>('all')
const questionDifficultyFilter = ref('all')
const questionDisabledFilter = ref<'all' | 'enabled' | 'disabled'>('all')
const questionChapterFilter = ref('')
const questionTagFilter = ref('')
const questionKeyword = ref('')
const questionPage = ref(1)
const uploading = ref(false)
const selectedUploadFiles = ref<File[]>([])
const uploadFileInput = ref<HTMLInputElement | null>(null)
const uploadStructureLoading = ref(false)
const uploadStructureOptions = ref<KnowledgeStructureOption[]>([])
const reingestingDocumentIds = ref<number[]>([])
const deletingTaskIds = ref<number[]>([])
const deletingDocumentIds = ref<number[]>([])
const uploadTagDraft = ref('')
// 原生 datalist 数据源（替代 el-autocomplete 的 fetch-suggestions 回调）
const uploadTagSuggestions = ref<string[]>([])
const documentChapterSuggestions = ref<string[]>([])
const documentSectionSuggestions = ref<string[]>([])
const documentTagSuggestions = ref<string[]>([])
const questionChapterSuggestions = ref<string[]>([])
const questionTagSuggestions = ref<string[]>([])
const chunkCache = reactive<Record<number, KnowledgeChunk[]>>({})
const chunkSummaryCache = reactive<Record<number, ChunkPreviewSummary>>({})
const taskTotal = ref(0)
const documentTotal = ref(0)
const questionTotal = ref(0)
const taskSummary = ref<StatusSummary>(emptySummary())
const documentSummary = ref<StatusSummary>(emptySummary())
let pollingTimer: number | null = null
const { assetUrl, openAsset, preloadAssets } = useAuthorizedAssets()

const questionEditDialogVisible = ref(false)
const questionEditSaving = ref(false)
const editingQuestionId = ref<number | null>(null)
const questionActionIds = ref<number[]>([])
const questionEditForm = reactive({
  chapter: '',
  section: '',
  difficulty: '',
  tags: '',
})

const uploadSupportsDifficulty = computed(() => questionResourceTypes.has(uploadForm.resource_type))
const uploadSupportsChapter = computed(() => uploadForm.resource_type !== 'extension')
const uploadAccept = computed(() => (
  questionResourceTypes.has(uploadForm.resource_type)
    ? '.docx'
    : '.pdf,.docx,.txt,.md,.tex'
))
const uploadChapterOptions = computed(() => uploadStructureOptions.value.map((item) => item.chapter))
const uploadSelectedChapterOption = computed(() => (
  uploadStructureOptions.value.find((item) => item.chapter === uploadForm.chapter) || null
))
const uploadSectionOptions = computed(() => uploadSelectedChapterOption.value?.sections || [])
const editSupportsDifficulty = computed(() => questionResourceTypes.has(editForm.resource_type))
const editSupportsChapter = computed(() => editForm.resource_type !== 'extension')
const batchResourceTypeSupportsDifficulty = computed(() => questionResourceTypes.has(batchForm.resource_type))
const batchResourceTypeSupportsChapter = computed(() => batchForm.resource_type !== 'extension')
const questionFilterResourceOptions = computed(() => resourceTypeOptions.filter((item) => questionResourceTypes.has(item.value)))

const selectedEditableDocumentIds = computed(() => [...selectedDocumentIds.value])
const selectedEditableDocumentCount = computed(() => selectedEditableDocumentIds.value.length)
const currentPageSelectableDocuments = computed(() => documents.value.filter((item) => !item.has_active_task))
const allCurrentPageSelectableSelected = computed(() => {
  if (!currentPageSelectableDocuments.value.length) {
    return false
  }
  return currentPageSelectableDocuments.value.every((item) => selectedDocumentIds.value.includes(item.id))
})
const editingDocument = computed(() => documents.value.find((item) => item.id === editingDocumentId.value) || null)
const editNeedsReingest = computed(() => {
  return Boolean(
    editingDocument.value
    && editingDocument.value.status === 'completed'
    && editingOriginalResourceType.value !== editForm.resource_type,
  )
})
const batchNeedsReingest = computed(() => {
  return Boolean(batchForm.apply_resource_type)
})
const previewDocument = computed(() => {
  if (previewDocumentId.value === null) {
    return null
  }
  return documents.value.find((item) => item.id === previewDocumentId.value) || previewDocumentSnapshot.value
})
const editingQuestion = computed(() => questions.value.find((item) => item.id === editingQuestionId.value) || null)
const previewSummary = computed(() => {
  if (previewDocumentId.value === null) {
    return null
  }
  return chunkSummaryCache[previewDocumentId.value] || null
})
const latestTaskChunkSummary = computed(() => {
  const latestDocument = documents.value.find((item) => item.id === latestTask.value?.document_id)
  if (latestDocument && latestDocument.status === 'completed') {
    return buildStoredChunkSummary(latestDocument)
  }
  if (!latestTask.value || latestTask.value.status !== 'completed') {
    return null
  }
  return chunkSummaryCache[latestTask.value.document_id] || null
})

const autoResliceTriggeredIds = new Set<number>()

function isActiveStatus(status: string) {
  return ['pending', 'processing'].includes(status)
}

function documentHasActiveTask(documentId: number) {
  return documents.value.some((item) => item.id === documentId && item.has_active_task)
}

function statusLabel(status: string) {
  return statusOptions.find((item) => item.value === status)?.label || status
}

function resourceTypeLabel(value: string) {
  return resourceTypeOptions.find((item) => item.value === value)?.label || value
}

function difficultyLabel(value?: string | null) {
  if (!value) {
    return '-'
  }
  return difficultyOptions.find((item) => item.value === value)?.label || value
}

function gradeLabel(value?: number | null) {
  if (value === null || value === undefined) {
    return '-'
  }
  return gradeOptions.find((item) => item.value === value)?.label || `${value}年级`
}

function formatFileSize(value: number) {
  if (value < 1024) {
    return `${value} B`
  }
  if (value < 1024 * 1024) {
    return `${(value / 1024).toFixed(1)} KB`
  }
  return `${(value / (1024 * 1024)).toFixed(1)} MB`
}

function formatDateTime(value?: string | null) {
  if (!value) {
    return '-'
  }
  return new Date(value).toLocaleString('zh-CN', {
    timeZone: 'Asia/Shanghai',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
  })
}

function questionActionPending(questionId: number) {
  return questionActionIds.value.includes(questionId)
}

function progressStatus(status: string) {
  if (status === 'failed') {
    return 'exception'
  }
  if (status === 'completed') {
    return 'success'
  }
  return undefined
}

function clampPage(page: number, total: number, pageSize: number) {
  const maxPage = Math.max(1, Math.ceil(total / pageSize))
  return Math.min(Math.max(page, 1), maxPage)
}

function markBusy(target: { value: number[] }, id: number) {
  if (!target.value.includes(id)) {
    target.value = [...target.value, id]
  }
}

function clearBusy(target: { value: number[] }, id: number) {
  target.value = target.value.filter((item) => item !== id)
}

function friendlyImportMessage(value?: string | null) {
  const normalized = value?.trim()
  if (!normalized) {
    return '-'
  }
  if (normalized.includes('排队中') && normalized.includes('等待')) {
    return '排队中，等待前一条任务处理完成。'
  }
  if (
    normalized.startsWith('任务已创建')
    || normalized.startsWith('开始解析文件')
    || normalized.startsWith('文本提取完成')
    || normalized.startsWith('文本切分完成')
    || normalized.startsWith('已写入数据库')
    || normalized.startsWith('正在写入向量库')
    || normalized.startsWith('向量索引写入完成')
    || normalized.startsWith('导入完成')
    || normalized.startsWith('任务已取消')
    || normalized.startsWith('已请求取消任务')
    || normalized.startsWith('Worker 已开始执行任务')
    || normalized === '任务处理中'
    || normalized === '任务已完成'
    || normalized === '任务失败'
    || normalized === '任务已取消'
  ) {
    return normalized
  }
  if (normalized.includes('文档未提取到可用文本')) {
    return '没有提取到可用文字内容，暂时无法建立索引。'
  }
  if (normalized.includes('扫描版') || normalized.includes('文本层')) {
    return '该 PDF 更像扫描件，当前版本还不能稳定提取文字。请上传可复制文字的 PDF，或转成 Word/TXT 后再上传。'
  }
  if (normalized.includes('DOCX 文件缺少') || normalized.includes('DOCX 文件损坏') || normalized.includes('XML 解析失败')) {
    return 'Word 文件疑似损坏或格式不正确，请重新另存或导出后再上传。'
  }
  if (normalized.includes('暂不支持解析文件类型')) {
    return '当前文件类型暂不支持解析，请上传 PDF、DOCX、TXT、Markdown 或 TeX。'
  }
  if (/加密|encrypted/i.test(normalized)) {
    return '文件可能已加密或受保护，请取消加密后再上传。'
  }
  if (normalized.includes('导入任务或文档不存在')) {
    return '导入任务记录异常，建议删除该记录后重新上传。'
  }
  return '导入失败，请检查文件内容、格式与权限设置后重试。'
}

function hasTechnicalImportDetail(value?: string | null) {
  const normalized = value?.trim()
  if (normalized?.includes('排队中') && normalized.includes('等待')) {
    return false
  }
  return Boolean(normalized && friendlyImportMessage(normalized) !== normalized)
}

function extractApiErrorDetail(error: unknown) {
  if (!axios.isAxiosError(error)) {
    return ''
  }

  const payload = error.response?.data
  if (typeof payload === 'string') {
    return payload.trim()
  }
  if (payload && typeof payload === 'object' && 'detail' in payload) {
    const detail = (payload as { detail?: unknown }).detail
    if (typeof detail === 'string') {
      return detail.trim()
    }
  }
  return ''
}

function uploadErrorMessage(error: unknown) {
  if (!axios.isAxiosError(error)) {
    return '上传失败'
  }

  const status = error.response?.status
  const detail = extractApiErrorDetail(error)

  if (status === 413 || detail === 'File too large') {
    return '上传失败：文件超过当前上传上限，请控制在 50MB 以内。'
  }
  if (detail === 'Unsupported file type' || detail === 'Unsupported MIME type') {
    return '上传失败：当前仅支持 PDF、DOCX、TXT、Markdown 和 TeX。'
  }
  if (detail) {
    return `上传失败：${detail}`
  }
  if (!error.response) {
    return '上传失败：无法连接服务器'
  }
  return '上传失败'
}

function escapeHtml(value: string) {
  return value
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#39;')
}

function failureListHtml(failures: string[]) {
  return [
    '<div style="white-space: pre-wrap; line-height: 1.6; max-height: 360px; overflow: auto;">',
    escapeHtml(failures.join('\n')),
    '</div>',
  ].join('')
}

function chunkKindLabel(value?: string | null) {
  if (value === 'question_item') {
    return '题目片段'
  }
  return '通用片段'
}

function uniqueNonEmpty(values: Array<string | null | undefined>) {
  return [...new Set(values.map((item) => (item || '').trim()).filter(Boolean))]
}

function isQuestionChunk(item: KnowledgeChunk) {
  return item.chunk_kind === 'question_item' || Boolean(item.question_number || item.question_text)
}

function buildChunkSummary(document: KnowledgeDoc | null, chunks: KnowledgeChunk[]): ChunkPreviewSummary {
  const questionItems = chunks.filter((item) => isQuestionChunk(item))
  const chapters = uniqueNonEmpty(chunks.map((item) => item.chapter))
  const sections = uniqueNonEmpty(chunks.map((item) => item.section))
  const answerCount = questionItems.filter((item) => item.answer_text?.trim()).length
  const explanationCount = questionItems.filter((item) => item.explanation_text?.trim()).length
  const imageCount = chunks.reduce((total, item) => total + (item.image_count || 0), 0)
  const missingAnswerCount = questionItems.filter((item) => !item.answer_text?.trim()).length
  const missingExplanationCount = questionItems.filter((item) => !item.explanation_text?.trim()).length
  const splitMode = questionItems.length
    ? '按题目拆分'
    : document && questionResourceTypes.has(document.resource_type)
      ? '按段落切分（未识别到稳定题号）'
      : '按段落切分'

  const warnings: string[] = []
  if (document && questionResourceTypes.has(document.resource_type) && !questionItems.length) {
    warnings.push('当前没有识别出按题号拆分结果，这份题库资料实际上按通用段落切分。')
  }
  if (missingAnswerCount) {
    warnings.push(`共 ${missingAnswerCount} 道题暂未识别到答案。`)
  }
  if (missingExplanationCount) {
    warnings.push(`共 ${missingExplanationCount} 道题暂未识别到解析。`)
  }
  if (!chapters.length && !sections.length && document?.resource_type !== 'extension') {
    warnings.push('暂未识别出明确章节结构，建议抽查片段确认内容组织是否符合预期。')
  }

  return {
    totalChunks: chunks.length,
    questionChunks: questionItems.length,
    answerCount,
    explanationCount,
    imageCount,
    chapterCount: chapters.length,
    sectionCount: sections.length,
    chapters,
    sections,
    splitMode,
    warnings,
  }
}

function buildStoredChunkSummary(document: KnowledgeDoc | null): ChunkPreviewSummary | null {
  if (!document) {
    return null
  }
  const splitMode = document.split_mode || (document.question_chunk_count ? '按题目拆分' : '按段落切分')
  const warnings: string[] = []
  if (document.count_mismatch) {
    if (document.count_mismatch_kind === 'missing_answer_only') {
      warnings.push('这份资料存在“有解析但无独立答案”的题型，当前不会自动重新切片。')
    } else if (documentHasActiveTask(document.id)) {
      warnings.push('检测到切片计数不一致，已在重新切片或等待任务完成。')
    } else {
      warnings.push('检测到切片计数不一致，建议重新切片后再查看。')
    }
  }
  return {
    totalChunks: document.chunk_total || 0,
    questionChunks: document.question_chunk_count || 0,
    answerCount: document.answer_count || 0,
    explanationCount: document.explanation_count || 0,
    imageCount: document.image_count || 0,
    chapterCount: document.chapter ? 1 : 0,
    sectionCount: document.section ? 1 : 0,
    chapters: document.chapter ? [document.chapter] : [],
    sections: document.section ? [document.section] : [],
    splitMode,
    warnings,
  }
}

function cacheChunkPreview(documentId: number, chunks: KnowledgeChunk[]) {
  chunkCache[documentId] = chunks
  const document = documents.value.find((item) => item.id === documentId) || null
  chunkSummaryCache[documentId] = buildChunkSummary(document, chunks)
}

function refreshCachedChunkSummaries() {
  Object.entries(chunkCache).forEach(([documentId, chunks]) => {
    const document = documents.value.find((item) => item.id === Number(documentId)) || null
    chunkSummaryCache[Number(documentId)] = buildChunkSummary(document, chunks)
  })
}

async function fetchDocumentChunks(documentId: number, options: { force?: boolean } = {}) {
  if (!options.force && documentId in chunkCache) {
    return chunkCache[documentId]
  }
  const { data } = await api.get<KnowledgeChunk[]>(`/knowledge/documents/${documentId}/chunks`)
  cacheChunkPreview(documentId, data)
  return data
}

async function ensureLatestTaskSummary(task: ImportTask | null) {
  if (!task || task.status !== 'completed') {
    return
  }
  if (task.document_id in chunkSummaryCache) {
    return
  }
  try {
    await fetchDocumentChunks(task.document_id)
  } catch (error) {
    console.error(error)
  }
}

async function triggerAutoResliceForMismatches(list: KnowledgeDoc[]) {
  for (const document of list) {
    if (!questionResourceTypes.has(document.resource_type)) {
      continue
    }
    if (document.status !== 'completed' || document.has_active_task) {
      continue
    }
    if (!document.count_mismatch || document.count_mismatch_kind === 'missing_answer_only') {
      continue
    }
    if (autoResliceTriggeredIds.has(document.id)) {
      continue
    }
    autoResliceTriggeredIds.add(document.id)
    markBusy(reingestingDocumentIds, document.id)
    try {
      const response = await api.post<ImportTask>(`/knowledge/documents/${document.id}/reingest`)
      latestTask.value = response.data
      startPolling()
    } catch (error) {
      console.error(error)
    } finally {
      clearBusy(reingestingDocumentIds, document.id)
    }
  }
}

function taskStatusDisplay(task: ImportTask) {
  const document = documents.value.find((item) => item.id === task.document_id)
  if (document?.status === 'completed') {
    const summary = buildStoredChunkSummary(document)
    if (summary) {
      const parts = [`${summary.splitMode}`, `片段 ${summary.totalChunks}`]
      if (summary.questionChunks) {
        parts.push(`题目 ${summary.questionChunks}`)
        parts.push(`答案 ${summary.answerCount}`)
        parts.push(`解析 ${summary.explanationCount}`)
      }
      return parts.join('；')
    }
  }
  return friendlyImportMessage(task.status_message)
}

async function fetchDocumentById(documentId: number) {
  const { data } = await api.get<KnowledgeDoc>(`/knowledge/documents/${documentId}`)
  return data
}

async function openChunkPreview(document: KnowledgeDoc) {
  if (document.status !== 'completed') {
    toast('资料尚未完成导入，当前没有可预览的切分结果', 'info')
    return
  }
  previewDialogVisible.value = true
  previewLoading.value = true
  previewDocumentId.value = document.id
  previewDocumentSnapshot.value = document
  previewError.value = ''
  try {
    previewChunks.value = await fetchDocumentChunks(document.id)
    await preloadAssets(previewChunks.value.flatMap((item) => item.assets))
  } catch (error) {
    console.error(error)
    previewChunks.value = []
    previewError.value = '切分结果加载失败，请稍后重试'
  } finally {
    previewLoading.value = false
  }
}

async function openTaskChunkPreview(task: ImportTask) {
  const document = documents.value.find((item) => item.id === task.document_id)
    || await fetchDocumentById(task.document_id)
  await openChunkPreview(document)
}

function imageAssets(chunk: KnowledgeChunk) {
  const inlineAssetIds = collectInlineAssetIds(
    [chunk.question_text, chunk.answer_text, chunk.explanation_text, chunk.content].filter(Boolean).join('\n'),
    chunk.assets,
  )
  return chunk.assets.filter((asset) => asset.content_type.startsWith('image/') && !inlineAssetIds.has(asset.asset_id))
}

function otherAssets(chunk: KnowledgeChunk) {
  return chunk.assets.filter((asset) => !asset.content_type.startsWith('image/'))
}

function buildInlineAssets(assets: KnowledgeAsset[]): InlineRichTextAsset[] {
  return assets.map((asset) => ({
    asset,
    src: asset.content_type.startsWith('image/') ? assetUrl(asset) : '',
  }))
}

function renderChunkBody(content: string, assets: KnowledgeAsset[] = []): string {
  return renderRichText(content, { inlineAssets: buildInlineAssets(assets) })
}

function normalizeTagsInput(value: string) {
  return value
    .split(/[,\n，]/)
    .map((item) => item.trim())
    .filter(Boolean)
}

function currentTagFragment(value: string) {
  const parts = value.split(/[，,]/)
  return (parts.at(-1) || '').trim()
}

function mergeTagSuggestion(rawValue: string, suggestion: string) {
  const parts = rawValue.split(/([，,])/)
  if (!parts.length) {
    return suggestion
  }

  let sawContent = false
  for (let index = parts.length - 1; index >= 0; index -= 1) {
    if (!parts[index].trim() && sawContent) {
      continue
    }
    if (parts[index] === ',' || parts[index] === '，') {
      parts.push(` ${suggestion}`)
      return parts.join('').replace(/\s+/g, ' ').trim()
    }
    sawContent = true
    parts[index] = suggestion
    return parts.join('').replace(/\s+/g, ' ').trim()
  }

  return suggestion
}

async function fetchMetadataSuggestions(
  field: 'chapter' | 'section' | 'tag',
  queryString: string,
  subject?: string,
): Promise<SuggestionItem[]> {
  const trimmedQuery = queryString.trim()
  if (!trimmedQuery) {
    return []
  }

  try {
    const { data } = await api.get<string[]>('/knowledge/metadata-suggestions', {
      params: {
        field,
        query: trimmedQuery,
        subject: subject || undefined,
        limit: 8,
      },
    })
    return data.map((value) => ({ value }))
  } catch (error) {
    console.error(error)
    return []
  }
}

async function fetchUploadTagSuggestions(queryString: string) {
  uploadTagDraft.value = queryString
  const items = await fetchMetadataSuggestions('tag', currentTagFragment(queryString), uploadForm.subject)
  uploadTagSuggestions.value = items.map((item) => item.value)
}

async function loadUploadStructureOptions() {
  if (!uploadSupportsChapter.value || !uploadForm.subject.trim()) {
    uploadStructureOptions.value = []
    return
  }

  uploadStructureLoading.value = true
  try {
    const { data } = await api.get<KnowledgeStructureOption[]>('/knowledge/textbook-structure-options', {
      params: {
        subject: uploadForm.subject,
      },
    })
    uploadStructureOptions.value = data
    if (!data.some((item) => item.chapter === uploadForm.chapter)) {
      uploadForm.chapter = ''
      uploadForm.section = ''
      return
    }
    const selectedChapter = data.find((item) => item.chapter === uploadForm.chapter)
    if (uploadForm.section && !selectedChapter?.sections.includes(uploadForm.section)) {
      uploadForm.section = ''
    }
  } catch (error) {
    console.error(error)
    uploadStructureOptions.value = []
    uploadForm.chapter = ''
    uploadForm.section = ''
  } finally {
    uploadStructureLoading.value = false
  }
}

async function fetchFilterChapterSuggestions(queryString: string) {
  documentChapterSuggestions.value = (await fetchMetadataSuggestions(
    'chapter', queryString,
    documentSubjectFilter.value === 'all' ? undefined : documentSubjectFilter.value,
  )).map((item) => item.value)
}

async function fetchFilterSectionSuggestions(queryString: string) {
  documentSectionSuggestions.value = (await fetchMetadataSuggestions(
    'section', queryString,
    documentSubjectFilter.value === 'all' ? undefined : documentSubjectFilter.value,
  )).map((item) => item.value)
}

async function fetchFilterTagSuggestions(queryString: string) {
  documentTagSuggestions.value = (await fetchMetadataSuggestions(
    'tag', queryString,
    documentSubjectFilter.value === 'all' ? undefined : documentSubjectFilter.value,
  )).map((item) => item.value)
}

async function fetchQuestionMetadataSuggestions(
  field: 'chapter' | 'tag',
  queryString: string,
): Promise<SuggestionItem[]> {
  const trimmedQuery = queryString.trim()
  if (!trimmedQuery) {
    return []
  }

  try {
    const { data } = await api.get<string[]>('/knowledge/questions/metadata-suggestions', {
      params: {
        field,
        query: trimmedQuery,
        subject: questionSubjectFilter.value === 'all' ? undefined : questionSubjectFilter.value,
        resource_type: questionResourceTypeFilter.value === 'all' ? undefined : questionResourceTypeFilter.value,
        disabled: questionDisabledFilter.value === 'all'
          ? undefined
          : questionDisabledFilter.value === 'disabled',
        limit: 8,
      },
    })
    return data.map((value) => ({ value }))
  } catch (error) {
    console.error(error)
    return []
  }
}

async function fetchQuestionChapterSuggestions(queryString: string) {
  questionChapterSuggestions.value = (await fetchQuestionMetadataSuggestions('chapter', queryString))
    .map((item) => item.value)
}

async function fetchQuestionTagSuggestions(queryString: string) {
  questionTagSuggestions.value = (await fetchQuestionMetadataSuggestions('tag', queryString))
    .map((item) => item.value)
}

function applyUploadTagSuggestion(item: SuggestionItem) {
  uploadForm.tags = mergeTagSuggestion(uploadTagDraft.value || uploadForm.tags, item.value)
  uploadTagDraft.value = uploadForm.tags
}

function sanitizeUploadMetadata() {
  if (!uploadSupportsDifficulty.value) {
    uploadForm.difficulty = ''
  }
  if (!uploadSupportsChapter.value) {
    uploadForm.chapter = ''
    uploadForm.section = ''
  }
}

function sanitizeEditMetadata() {
  if (!editSupportsDifficulty.value) {
    editForm.difficulty = ''
  }
  if (!editSupportsChapter.value) {
    editForm.chapter = ''
    editForm.section = ''
  }
}

function sanitizeBatchMetadata() {
  if (!batchResourceTypeSupportsDifficulty.value) {
    batchForm.difficulty = ''
  }
  if (!batchResourceTypeSupportsChapter.value) {
    batchForm.chapter = ''
    batchForm.section = ''
  }
}

function resetBatchForm() {
  Object.assign(batchForm, {
    apply_resource_type: false,
    resource_type: 'knowledge_note',
    apply_grade: false,
    grade: null,
    apply_chapter: false,
    chapter: '',
    apply_section: false,
    section: '',
    apply_difficulty: false,
    difficulty: '',
    apply_tags: false,
    tags: '',
  })
}

function syncSelectedDocuments() {
  selectedDocumentIds.value = [...new Set(selectedDocumentIds.value)]
}

function selectCurrentPageDocuments() {
  const next = new Set(selectedDocumentIds.value)
  currentPageSelectableDocuments.value.forEach((item) => next.add(item.id))
  selectedDocumentIds.value = [...next]
}

function clearSelectedDocuments() {
  selectedDocumentIds.value = []
}

async function loadDocuments() {
  const params: Record<string, string | number> = {
    page: documentPage.value,
    page_size: DOCUMENTS_PAGE_SIZE,
  }
  if (documentSubjectFilter.value !== 'all') {
    params.subject = documentSubjectFilter.value
  }
  if (documentStatusFilter.value !== 'all') {
    params.status_filter = documentStatusFilter.value
  }
  if (documentResourceTypeFilter.value !== 'all') {
    params.resource_type = documentResourceTypeFilter.value
  }
  if (documentGradeFilter.value !== 'all') {
    params.grade = documentGradeFilter.value
  }
  if (documentDifficultyFilter.value !== 'all') {
    params.difficulty = documentDifficultyFilter.value
  }
  if (documentChapterFilter.value.trim()) {
    params.chapter = documentChapterFilter.value.trim()
  }
  if (documentSectionFilter.value.trim()) {
    params.section = documentSectionFilter.value.trim()
  }
  if (documentTagFilter.value.trim()) {
    params.tag = documentTagFilter.value.trim()
  }
  if (documentKeyword.value.trim()) {
    params.keyword = documentKeyword.value.trim()
  }

  const { data } = await api.get<PaginatedDocumentResponse>('/knowledge/documents', { params })
  const nextPage = clampPage(documentPage.value, data.total, DOCUMENTS_PAGE_SIZE)
  if (nextPage !== documentPage.value) {
    documentPage.value = nextPage
    return
  }
  documents.value = data.items
  documentTotal.value = data.total
  documentSummary.value = data.summary
  await triggerAutoResliceForMismatches(data.items)
}

async function loadQuestions() {
  const params: Record<string, string | number | boolean> = {
    page: questionPage.value,
    page_size: QUESTIONS_PAGE_SIZE,
  }
  if (questionSubjectFilter.value !== 'all') {
    params.subject = questionSubjectFilter.value
  }
  if (questionResourceTypeFilter.value !== 'all') {
    params.resource_type = questionResourceTypeFilter.value
  }
  if (questionDifficultyFilter.value !== 'all') {
    params.difficulty = questionDifficultyFilter.value
  }
  if (questionDisabledFilter.value !== 'all') {
    params.disabled = questionDisabledFilter.value === 'disabled'
  }
  if (questionChapterFilter.value.trim()) {
    params.chapter = questionChapterFilter.value.trim()
  }
  if (questionTagFilter.value.trim()) {
    params.tag = questionTagFilter.value.trim()
  }
  if (questionKeyword.value.trim()) {
    params.keyword = questionKeyword.value.trim()
  }

  const { data } = await api.get<PaginatedQuestionResponse>('/knowledge/questions', { params })
  const nextPage = clampPage(questionPage.value, data.total, QUESTIONS_PAGE_SIZE)
  if (nextPage !== questionPage.value) {
    questionPage.value = nextPage
    return
  }
  questions.value = data.items
  questionTotal.value = data.total
  await preloadAssets(data.items.flatMap((item) => item.assets))
}

async function loadTasks() {
  const params: Record<string, string | number> = {
    page: taskPage.value,
    page_size: TASKS_PAGE_SIZE,
  }
  if (taskStatusFilter.value !== 'all') {
    params.status_filter = taskStatusFilter.value
  }

  const { data } = await api.get<PaginatedTaskResponse>('/knowledge/tasks', { params })
  const nextPage = clampPage(taskPage.value, data.total, TASKS_PAGE_SIZE)
  if (nextPage !== taskPage.value) {
    taskPage.value = nextPage
    return
  }
  tasks.value = data.items
  taskTotal.value = data.total
  taskSummary.value = data.summary
}

async function loadLatestTask() {
  const { data } = await api.get<PaginatedTaskResponse>('/knowledge/tasks', {
    params: { page: 1, page_size: 1 },
  })
  latestTask.value = data.items[0] || null
  taskSummary.value = data.summary
}

async function refreshData(silent = false) {
  try {
    await Promise.all([loadLatestTask(), loadTasks(), loadDocuments(), loadQuestions()])
    syncSelectedDocuments()
    refreshCachedChunkSummaries()
  } catch (error) {
    console.error(error)
    if (!silent) {
      toastError('知识库数据加载失败')
    }
  }
}

function startPolling() {
  stopPolling()
  pollingTimer = window.setInterval(async () => {
    await refreshData(true)
    const active = taskSummary.value.active > 0
    if (!active) {
      stopPolling()
    }
  }, 2000)
}

function stopPolling() {
  if (pollingTimer) {
    window.clearInterval(pollingTimer)
    pollingTimer = null
  }
}

async function uploadSingleFile(uploadFile: File) {
  sanitizeUploadMetadata()
  const formData = new FormData()
  formData.append('file', uploadFile)
  formData.append('resource_type', uploadForm.resource_type)
  if (uploadForm.grade !== null) {
    formData.append('grade', String(uploadForm.grade))
  }
  if (uploadForm.chapter.trim()) {
    formData.append('chapter', uploadForm.chapter.trim())
  }
  if (uploadForm.section.trim()) {
    formData.append('section', uploadForm.section.trim())
  }
  if (uploadForm.difficulty) {
    formData.append('difficulty', uploadForm.difficulty)
  }
  if (uploadForm.tags.trim()) {
    formData.append('tags', uploadForm.tags.trim())
  }
  const { data } = await api.post<ImportTask>(`/knowledge/upload?subject=${encodeURIComponent(uploadForm.subject)}`, formData, {
    headers: { 'Content-Type': 'multipart/form-data' },
  })
  latestTask.value = data
}

function clearSelectedUploadFiles() {
  selectedUploadFiles.value = []
  if (uploadFileInput.value) {
    uploadFileInput.value.value = ''
  }
}

function isDocxFileName(filename: string) {
  return filename.trim().toLowerCase().endsWith('.docx')
}

function handleUploadSelection(event: Event) {
  const input = event.target as HTMLInputElement
  const picked = Array.from(input.files ?? [])
  const known = new Set(selectedUploadFiles.value.map((file) => `${file.name}:${file.size}`))
  for (const file of picked) {
    const key = `${file.name}:${file.size}`
    if (!known.has(key)) {
      selectedUploadFiles.value.push(file)
      known.add(key)
    }
  }
}

function handleUploadRemove(index: number) {
  selectedUploadFiles.value.splice(index, 1)
}

async function submitSelectedUploads() {
  const files = selectedUploadFiles.value

  if (!files.length) {
    toastError('请先选择资料')
    return
  }
  if (questionResourceTypes.has(uploadForm.resource_type) && files.some((file) => !isDocxFileName(file.name))) {
    toastError('习题例题和题库试卷仅支持 DOCX 文件')
    return
  }

  uploading.value = true
  const failures: string[] = []
  let uploadedCount = 0
  try {
    for (const file of files) {
      try {
        await uploadSingleFile(file)
        uploadedCount += 1
      } catch (error) {
        console.error(error)
        failures.push(`${file.name}：${uploadErrorMessage(error)}`)
      }
    }
    await refreshData(true)
    if (uploadedCount > 0) {
      startPolling()
    }
    if (!failures.length) {
      toastSuccess(uploadedCount > 1 ? `已提交 ${uploadedCount} 个文件，系统将自动排队处理` : '上传成功，已进入导入队列')
      clearSelectedUploadFiles()
      return
    }
    toast(`成功 ${uploadedCount} 个，失败 ${failures.length} 个`, 'warning')
    await infoDialog({
      title: '上传失败列表',
      message: failureListHtml(failures),
    })
  } finally {
    uploading.value = false
  }
}

async function cancelTask(taskId: number) {
  try {
    await api.post(`/knowledge/tasks/${taskId}/cancel`)
    await refreshData(true)
    toastSuccess('已请求取消任务')
  } catch (error) {
    console.error(error)
    toastError('取消失败')
  }
}

async function deleteTask(task: ImportTask) {
  if (isActiveStatus(task.status)) {
    toastError('进行中的任务不能直接删除，请先取消')
    return
  }
  const taskLabel = task.document_filename || `文档 #${task.document_id}`
  if (!window.confirm(`确认删除任务记录“${taskLabel}”？此操作不会删除已上传资料。`)) {
    return
  }

  markBusy(deletingTaskIds, task.id)
  try {
    await api.delete(`/knowledge/tasks/${task.id}`)
    await refreshData(true)
    toastSuccess('任务记录已删除')
  } catch (error) {
    console.error(error)
    toastError('删除任务失败')
  } finally {
    clearBusy(deletingTaskIds, task.id)
  }
}

function openEditDialog(document: KnowledgeDoc) {
  editingDocumentId.value = document.id
  editingOriginalResourceType.value = document.resource_type || 'knowledge_note'
  Object.assign(editForm, {
    resource_type: document.resource_type || 'knowledge_note',
    grade: document.grade ?? null,
    chapter: document.chapter || '',
    section: document.section || '',
    difficulty: document.difficulty || '',
    tags: document.tags.join(', '),
  })
  sanitizeEditMetadata()
  editDialogVisible.value = true
}

async function saveDocumentMetadata() {
  if (editingDocumentId.value === null) {
    return
  }
  editSaving.value = true
  sanitizeEditMetadata()
  const needsReingest = editNeedsReingest.value
  try {
    await api.put(`/knowledge/documents/${editingDocumentId.value}`, {
      resource_type: editForm.resource_type,
      grade: editForm.grade,
      chapter: editForm.chapter || null,
      section: editForm.section || null,
      difficulty: editForm.difficulty || null,
      tags: normalizeTagsInput(editForm.tags),
    })
    editDialogVisible.value = false
    await refreshData(true)
    toastSuccess(
      needsReingest
        ? '资料 metadata 已更新；资料类型变化不会自动重新切分，如需按新类型处理请删除后重新上传'
        : '资料 metadata 已更新',
    )
  } catch (error) {
    console.error(error)
    toastError('保存 metadata 失败')
  } finally {
    editSaving.value = false
  }
}

function openBatchDialog() {
  if (!selectedEditableDocumentIds.value.length) {
    toastError('请先选择至少一份可编辑资料')
    return
  }
  resetBatchForm()
  batchDialogVisible.value = true
}

async function saveBatchMetadata() {
  if (!selectedEditableDocumentIds.value.length) {
    toastError('没有可批量编辑的资料')
    return
  }

  sanitizeBatchMetadata()
  const needsReingest = batchNeedsReingest.value
  const selectedCount = selectedEditableDocumentCount.value
  const payload: Record<string, unknown> = {
    document_ids: selectedEditableDocumentIds.value,
  }
  let fieldCount = 0

  if (batchForm.apply_resource_type) {
    payload.resource_type = batchForm.resource_type
    fieldCount += 1
  }
  if (batchForm.apply_grade) {
    payload.grade = batchForm.grade
    fieldCount += 1
  }
  if (batchForm.apply_chapter) {
    payload.chapter = batchForm.chapter.trim() || null
    fieldCount += 1
  }
  if (batchForm.apply_section) {
    payload.section = batchForm.section.trim() || null
    fieldCount += 1
  }
  if (batchForm.apply_difficulty) {
    payload.difficulty = batchForm.difficulty || null
    fieldCount += 1
  }
  if (batchForm.apply_tags) {
    payload.tags = normalizeTagsInput(batchForm.tags)
    fieldCount += 1
  }

  if (!fieldCount) {
    toastError('请至少勾选一个要批量更新的字段')
    return
  }

  batchSaving.value = true
  try {
    await api.put('/knowledge/documents/bulk', payload)
    batchDialogVisible.value = false
    await refreshData(true)
    toastSuccess(
      needsReingest
        ? `已批量更新 ${selectedCount} 份资料；资料类型变化不会自动重新切分，如需按新类型处理请删除后重新上传`
        : `已批量更新 ${selectedCount} 份资料`,
    )
  } catch (error) {
    console.error(error)
    toastError('批量更新失败')
  } finally {
    batchSaving.value = false
  }
}

async function deleteDocuments(documentIds: number[]) {
  const failures: string[] = []
  let deletedCount = 0

  for (const documentId of documentIds) {
    markBusy(deletingDocumentIds, documentId)
    try {
      await api.delete(`/knowledge/documents/${documentId}`)
      delete chunkCache[documentId]
      delete chunkSummaryCache[documentId]
      selectedDocumentIds.value = selectedDocumentIds.value.filter((item) => item !== documentId)
      deletedCount += 1
    } catch (error) {
      console.error(error)
      failures.push(`${documentId}：${extractApiErrorDetail(error) || '删除失败'}`)
    } finally {
      clearBusy(deletingDocumentIds, documentId)
    }
  }

  await refreshData(true)
  return { deletedCount, failures }
}

async function reingestDocument(document: KnowledgeDoc) {
  if (documentHasActiveTask(document.id)) {
    toastError('资料仍在导入中，请稍后再试')
    return
  }
  if (!window.confirm(`确认基于原文件重新切片“${document.filename}”？现有切片会在新任务写入时被替换。`)) {
    return
  }

  markBusy(reingestingDocumentIds, document.id)
  try {
    const response = await api.post<ImportTask>(`/knowledge/documents/${document.id}/reingest`)
    latestTask.value = response.data
    await refreshData(true)
    startPolling()
    toastSuccess('已创建重新切片任务')
  } catch (error) {
    console.error(error)
    toastError(extractApiErrorDetail(error) || '重新切片失败')
  } finally {
    clearBusy(reingestingDocumentIds, document.id)
  }
}

async function deleteDocument(document: KnowledgeDoc) {
  if (documentHasActiveTask(document.id)) {
    toastError('资料仍在导入中，请先取消任务')
    return
  }
  if (!window.confirm(`确认删除资料“${document.filename}”？这会同时删除原文件、索引片段和关联任务记录。`)) {
    return
  }

  const { deletedCount, failures } = await deleteDocuments([document.id])
  if (deletedCount) {
    toastSuccess('资料已删除')
    return
  }
  toastError(failures[0] || '删除资料失败')
}

async function deleteSelectedDocuments() {
  if (!selectedEditableDocumentIds.value.length) {
    toastError('请先选择至少一份可删除资料')
    return
  }

  const documentIds = [...selectedEditableDocumentIds.value]
  if (!window.confirm(`确认批量删除已选中的 ${documentIds.length} 份资料？这会同时删除原文件、索引片段和关联任务记录。`)) {
    return
  }

  const { deletedCount, failures } = await deleteDocuments(documentIds)
  if (!failures.length) {
    toastSuccess(`已批量删除 ${deletedCount} 份资料`)
    return
  }
  if (deletedCount) {
    toast(`已删除 ${deletedCount} 份，失败 ${failures.length} 份`, 'warning')
    return
  }
  toastError(failures[0] || '批量删除失败')
}

function openQuestionEditDialog(question: KnowledgeQuestion) {
  editingQuestionId.value = question.id
  Object.assign(questionEditForm, {
    chapter: question.chapter || '',
    section: question.section || '',
    difficulty: question.difficulty || '',
    tags: question.tags.join(', '),
  })
  questionEditDialogVisible.value = true
}

async function saveQuestionMetadata() {
  if (editingQuestionId.value === null) {
    return
  }
  questionEditSaving.value = true
  try {
    const response = await api.put<KnowledgeQuestion>(`/knowledge/questions/${editingQuestionId.value}`, {
      chapter: questionEditForm.chapter || null,
      section: questionEditForm.section || null,
      difficulty: questionEditForm.difficulty || null,
      tags: normalizeTagsInput(questionEditForm.tags),
    })
    const updatedQuestion = response.data
    questions.value = questions.value.map((item) => (item.id === updatedQuestion.id ? updatedQuestion : item))
    delete chunkCache[updatedQuestion.document_id]
    delete chunkSummaryCache[updatedQuestion.document_id]
    questionEditDialogVisible.value = false
    await loadQuestions()
    toastSuccess('题目 metadata 已更新')
  } catch (error) {
    console.error(error)
    toastError('保存题目 metadata 失败')
  } finally {
    questionEditSaving.value = false
  }
}

async function toggleQuestionDisabled(question: KnowledgeQuestion) {
  const actionLabel = question.is_disabled ? '恢复' : '停用'
  if (!window.confirm(`确认${actionLabel}题目“${question.question_number ? `第${question.question_number}题` : question.question_text.slice(0, 20)}”？`)) {
    return
  }
  markBusy(questionActionIds, question.id)
  try {
    const endpoint = question.is_disabled
      ? `/knowledge/questions/${question.id}/restore`
      : `/knowledge/questions/${question.id}/disable`
    const response = await api.post<KnowledgeQuestion>(endpoint)
    const updatedQuestion = response.data
    questions.value = questions.value.map((item) => (item.id === updatedQuestion.id ? updatedQuestion : item))
    delete chunkCache[updatedQuestion.document_id]
    delete chunkSummaryCache[updatedQuestion.document_id]
    await loadQuestions()
    toastSuccess(question.is_disabled ? '题目已恢复' : '题目已停用')
  } catch (error) {
    console.error(error)
    toastError(question.is_disabled ? '恢复题目失败' : '停用题目失败')
  } finally {
    clearBusy(questionActionIds, question.id)
  }
}

watch(
  () => latestTask.value ? `${latestTask.value.document_id}-${latestTask.value.status}` : '',
  () => {
    void ensureLatestTaskSummary(latestTask.value)
  },
  { immediate: true },
)

watch(
  [
    () => uploadForm.subject,
    () => uploadForm.resource_type,
  ],
  () => {
    sanitizeUploadMetadata()
    void loadUploadStructureOptions()
  },
  { immediate: true },
)

watch(
  () => uploadForm.chapter,
  () => {
    if (!uploadSectionOptions.value.includes(uploadForm.section)) {
      uploadForm.section = ''
    }
  },
)

watch(taskStatusFilter, () => {
  if (taskPage.value !== 1) {
    taskPage.value = 1
    return
  }
  void Promise.all([loadLatestTask(), loadTasks()]).catch((error) => {
    console.error(error)
    toastError('任务列表加载失败')
  })
})

watch(taskPage, () => {
  void Promise.all([loadLatestTask(), loadTasks()]).catch((error) => {
    console.error(error)
    toastError('任务列表加载失败')
  })
})

watch(
  [
    documentSubjectFilter,
    documentStatusFilter,
    documentResourceTypeFilter,
    documentGradeFilter,
    documentDifficultyFilter,
    documentChapterFilter,
    documentSectionFilter,
    documentTagFilter,
    documentKeyword,
  ],
  () => {
    if (documentPage.value !== 1) {
      documentPage.value = 1
      return
    }
    void loadDocuments()
      .then(() => {
        syncSelectedDocuments()
        refreshCachedChunkSummaries()
      })
      .catch((error) => {
        console.error(error)
        toastError('资料列表加载失败')
      })
  },
)

watch(documentPage, () => {
  void loadDocuments()
    .then(() => {
      syncSelectedDocuments()
      refreshCachedChunkSummaries()
    })
    .catch((error) => {
      console.error(error)
      toastError('资料列表加载失败')
    })
})

watch(
  [
    questionSubjectFilter,
    questionResourceTypeFilter,
    questionDifficultyFilter,
    questionDisabledFilter,
    questionChapterFilter,
    questionTagFilter,
    questionKeyword,
  ],
  () => {
    if (questionPage.value !== 1) {
      questionPage.value = 1
      return
    }
    void loadQuestions().catch((error) => {
      console.error(error)
      toastError('题目总表加载失败')
    })
  },
)

watch(questionPage, () => {
  void loadQuestions().catch((error) => {
    console.error(error)
    toastError('题目总表加载失败')
  })
})

onMounted(async () => {
  await refreshData()
  await ensureLatestTaskSummary(latestTask.value)
  if (taskSummary.value.active > 0) {
    startPolling()
  }
})

onBeforeUnmount(() => {
  stopPolling()
})
</script>

<template>
  <section class="dashboard-stack">
    <section class="panel">
      <div class="panel-header panel-header--stack">
        <div>
          <p class="eyebrow">Knowledge Base</p>
          <h2>资料上传与任务跟踪</h2>
        </div>
        <button class="ghost-button" @click="refreshData()">刷新</button>
      </div>
      <div class="knowledge-meta-grid">
        <select v-model="uploadForm.subject" class="toolbar-field toolbar-field--input" aria-label="选择学科">
          <option v-for="item in subjectOptions" :key="item" :value="item">{{ item }}</option>
        </select>
        <select v-model="uploadForm.resource_type" class="toolbar-field toolbar-field--input" aria-label="资料类型" @change="sanitizeUploadMetadata">
          <option v-for="item in resourceTypeOptions" :key="item.value" :value="item.value">{{ item.label }}</option>
        </select>
        <select v-model="uploadForm.grade" class="toolbar-field toolbar-field--input" aria-label="适用年级">
          <option v-for="item in gradeOptions" :key="item.label" :value="item.value">{{ item.label }}</option>
        </select>
        <select v-model="uploadForm.difficulty" class="toolbar-field toolbar-field--input" v-if="uploadSupportsDifficulty" aria-label="题目难度">
          <option v-for="item in difficultyOptions" :key="item.value" :value="item.value">{{ item.label }}</option>
          <option value="">不限难度</option>
        </select>
        <select v-model="uploadForm.chapter" class="toolbar-field toolbar-field--input" v-if="uploadSupportsChapter" aria-label="选择章节">
          <option v-for="item in uploadChapterOptions" :key="item" :value="item">{{ item }}</option>
          <option value="">不选章节</option>
        </select>
        <select v-model="uploadForm.section" class="toolbar-field toolbar-field--input" v-if="uploadSupportsChapter" :disabled="!uploadForm.chapter || !uploadSectionOptions.length" aria-label="选择小节">
          <option v-for="item in uploadSectionOptions" :key="item" :value="item">{{ item }}</option>
          <option value="">不选小节</option>
        </select>
        <input
          v-model="uploadForm.tags"
          class="knowledge-meta-grid__wide toolbar-field--input"
          list="datalist-uploadForm-tags"
          placeholder="标签，多个标签用逗号分隔"
          aria-label="标签，多个标签用逗号分隔"
          @input="fetchUploadTagSuggestions($event.target.value)"
        />
        <datalist id="datalist-uploadForm-tags">
          <option v-for="s in uploadTagSuggestions" :key="s" :value="s" />
        </datalist>
      </div>
      <div class="toolbar toolbar-wrap toolbar-end">
        <span class="upload-picker">
          <input
            ref="uploadFileInput"
            class="upload-picker__input"
            type="file"
            multiple
            :accept="uploadAccept"
            aria-label="选择要上传的资料文件"
            @change="handleUploadSelection"
          />
          <button class="ghost-button" type="button" :disabled="uploading" @click="uploadFileInput?.click()">
            {{ uploading ? '选择中...' : '选择资料' }}
          </button>
        </span>
        <button class="primary-button" type="button" :disabled="uploading || !selectedUploadFiles.length" @click="submitSelectedUploads">
          {{ uploading ? '上传中...' : `上传已选资料${selectedUploadFiles.length ? `（${selectedUploadFiles.length}）` : ''}` }}
        </button>
      </div>
      <ul v-if="selectedUploadFiles.length" class="upload-selected-list" aria-label="已选择的资料">
        <li v-for="(file, index) in selectedUploadFiles" :key="`${file.name}:${file.size}:${index}`">
          <span>{{ file.name }}（{{ Math.max(1, Math.round(file.size / 1024)) }} KB）</span>
          <button type="button" class="ghost-button" :disabled="uploading" :aria-label="`移除 ${file.name}`" @click="handleUploadRemove(index)">移除</button>
        </li>
      </ul>
      <div class="meta-text-group">
        <span class="meta-text">任务总数 {{ taskSummary.total }}</span>
        <span class="meta-text">进行中 {{ taskSummary.active }}</span>
        <span class="meta-text">已完成 {{ taskSummary.completed }}</span>
        <span class="meta-text">失败 {{ taskSummary.failed }}</span>
        <span class="meta-text">已取消 {{ taskSummary.cancelled }}</span>
      </div>
      <div v-if="latestTask" class="task-card">
        <div class="task-card-head">
          <strong>最新任务</strong>
          <span>{{ latestTask.document_filename || `文档 #${latestTask.document_id}` }}</span>
        </div>
        <progress class="upload-progress" :value="latestTask.progress" max="100" aria-label="导入进度"></progress>
        <p>{{ taskStatusDisplay(latestTask) }}</p>
        <div v-if="latestTaskChunkSummary" class="meta-text-group">
          <span class="meta-text">{{ latestTaskChunkSummary.splitMode }}</span>
          <span class="meta-text">片段 {{ latestTaskChunkSummary.totalChunks }}</span>
          <span v-if="latestTaskChunkSummary.questionChunks" class="meta-text">题目 {{ latestTaskChunkSummary.questionChunks }}</span>
          <span v-if="latestTaskChunkSummary.answerCount" class="meta-text">答案 {{ latestTaskChunkSummary.answerCount }}</span>
          <span v-if="latestTaskChunkSummary.explanationCount" class="meta-text">解析 {{ latestTaskChunkSummary.explanationCount }}</span>
          <span v-if="latestTaskChunkSummary.chapterCount" class="meta-text">章节 {{ latestTaskChunkSummary.chapterCount }}</span>
          <span v-if="latestTaskChunkSummary.sectionCount" class="meta-text">小节 {{ latestTaskChunkSummary.sectionCount }}</span>
          <span v-if="latestTaskChunkSummary.imageCount" class="meta-text">图片 {{ latestTaskChunkSummary.imageCount }} 张</span>
        </div>
        <div class="toolbar toolbar-wrap">
          <div class="meta-text-group">
            <span class="meta-text">{{ latestTask.document_subject || '-' }}</span>
            <span class="detail-chip">{{ statusLabel(latestTask.status) }}</span>
            <span class="meta-text">{{ formatDateTime(latestTask.updated_at) }}</span>
          </div>
          <div class="row-actions">
            <button
              v-if="isActiveStatus(latestTask.status)"
              class="ghost-button"
              @click="cancelTask(latestTask.id)"
            >
              取消任务
            </button>
            <button
              v-else
              class="ghost-button"
              :disabled="deletingTaskIds.includes(latestTask.id)"
              @click="deleteTask(latestTask)"
            >
              {{ deletingTaskIds.includes(latestTask.id) ? '删除中...' : '删除记录' }}
            </button>
            <button
              class="ghost-button"
              :disabled="latestTask.status !== 'completed'"
              @click="openTaskChunkPreview(latestTask)"
            >
              查看切分
            </button>
          </div>
        </div>
        <details v-if="hasTechnicalImportDetail(latestTask.error_message)" class="detail-disclosure">
          <summary>技术详情</summary>
          <pre class="mono-block">{{ latestTask.error_message }}</pre>
        </details>
      </div>
    </section>

    <section class="panel">
      <div class="panel-header panel-header--stack">
        <div>
          <p class="eyebrow">Task Queue</p>
          <h2>导入任务列表</h2>
        </div>
        <div class="toolbar toolbar-wrap toolbar-end">
          <select v-model="taskStatusFilter" class="toolbar-field toolbar-field--input" aria-label="筛选任务状态">
            <option value="all">全部状态</option>
            <option v-for="item in statusOptions" :key="item.value" :value="item.value">{{ item.label }}</option>
          </select>
        </div>
      </div>
      <div class="table-like">
        <article v-for="item in tasks" :key="item.id" class="task-row">
          <div class="task-main">
            <strong>{{ item.document_filename || `文档 #${item.document_id}` }}</strong>
            <span>{{ item.document_subject || '-' }} · {{ statusLabel(item.status) }}</span>
            <span>{{ taskStatusDisplay(item) }}</span>
            <span>更新时间 {{ formatDateTime(item.updated_at) }}</span>
          </div>
          <div class="task-side task-side--stack">
            <progress class="upload-progress upload-progress--row" :value="item.progress" max="100" aria-label="导入进度"></progress>
            <div class="row-actions">
              <button
                v-if="isActiveStatus(item.status)"
                class="ghost-button"
                @click="cancelTask(item.id)"
              >
                取消
              </button>
              <button
                v-else
                class="ghost-button"
                :disabled="deletingTaskIds.includes(item.id)"
                @click="deleteTask(item)"
              >
                {{ deletingTaskIds.includes(item.id) ? '删除中...' : '删除记录' }}
              </button>
              <button
                class="ghost-button"
                :disabled="item.status !== 'completed'"
                @click="openTaskChunkPreview(item)"
              >
                查看切分
              </button>
            </div>
            <details v-if="hasTechnicalImportDetail(item.error_message)" class="detail-disclosure">
              <summary>技术详情</summary>
              <pre class="mono-block">{{ item.error_message }}</pre>
            </details>
          </div>
        </article>
        <p v-if="!tasks.length" class="panel-subcopy">暂无匹配的任务记录。</p>
      </div>
      <van-pagination
        v-if="taskTotal > TASKS_PAGE_SIZE"
        v-model:current-page="taskPage"
        class="table-pagination"
        :total-items="taskTotal"
        :items-per-page="TASKS_PAGE_SIZE"
        force-ellipses
      />
    </section>

    <section class="panel">
      <div class="panel-header panel-header--stack">
        <div>
          <p class="eyebrow">Document List</p>
          <h2>已上传资料管理</h2>
        </div>
        <div class="toolbar toolbar-wrap toolbar-end">
          <select v-model="documentSubjectFilter" class="toolbar-field toolbar-field--input" aria-label="筛选学科">
            <option value="all">全部学科</option>
            <option v-for="item in subjectOptions" :key="item" :value="item">{{ item }}</option>
          </select>
          <select v-model="documentStatusFilter" class="toolbar-field toolbar-field--input" aria-label="筛选状态">
            <option v-for="item in statusOptions" :key="item.value" :value="item.value">{{ item.label }}</option>
          </select>
          <select v-model="documentResourceTypeFilter" class="toolbar-field toolbar-field--input" aria-label="筛选资料类型">
            <option value="all">全部类型</option>
            <option v-for="item in resourceTypeOptions" :key="item.value" :value="item.value">{{ item.label }}</option>
          </select>
          <select v-model="documentGradeFilter" class="toolbar-field toolbar-field--input" aria-label="筛选年级">
            <option value="all">全部年级</option>
            <option v-for="item in gradeOptions.slice(1)" :key="item.label" :value="item.value">{{ item.label }}</option>
          </select>
          <select v-model="documentDifficultyFilter" class="toolbar-field toolbar-field--input" aria-label="筛选难度">
            <option value="all">全部难度</option>
            <option v-for="item in difficultyOptions" :key="item.value" :value="item.value">{{ item.label }}</option>
          </select>
          <input
            v-model="documentChapterFilter"
            class="toolbar-field toolbar-field--input"
            list="datalist-documentChapterFilter"
            placeholder="筛选章节"
            aria-label="筛选章节"
            @input="fetchFilterChapterSuggestions($event.target.value)"
          />
          <datalist id="datalist-documentChapterFilter">
            <option v-for="s in documentChapterSuggestions" :key="s" :value="s" />
          </datalist>
          <input
            v-model="documentSectionFilter"
            class="toolbar-field toolbar-field--input"
            list="datalist-documentSectionFilter"
            placeholder="筛选小节"
            aria-label="筛选小节"
            @input="fetchFilterSectionSuggestions($event.target.value)"
          />
          <datalist id="datalist-documentSectionFilter">
            <option v-for="s in documentSectionSuggestions" :key="s" :value="s" />
          </datalist>
          <input
            v-model="documentTagFilter"
            class="toolbar-field toolbar-field--input"
            list="datalist-documentTagFilter"
            placeholder="筛选标签"
            aria-label="筛选标签"
            @input="fetchFilterTagSuggestions($event.target.value)"
          />
          <datalist id="datalist-documentTagFilter">
            <option v-for="s in documentTagSuggestions" :key="s" :value="s" />
          </datalist>
          <input
            v-model="documentKeyword"
            class="toolbar-field toolbar-field--input toolbar-field--wide"
            placeholder="按文件名、章节、小节、标签搜索"
            aria-label="按文件名、章节、小节、标签搜索"
          />
        </div>
      </div>
      <div class="meta-text-group">
        <span class="meta-text">资料总数 {{ documentSummary.total }}</span>
        <span class="meta-text">进行中 {{ documentSummary.active }}</span>
        <span class="meta-text">已完成 {{ documentSummary.completed }}</span>
        <span class="meta-text">失败 {{ documentSummary.failed }}</span>
        <span class="meta-text">已取消 {{ documentSummary.cancelled }}</span>
      </div>
      <div class="selection-toolbar">
        <div class="meta-text-group">
          <span class="meta-text">跨页已选 {{ selectedEditableDocumentCount }} 份资料</span>
          <span class="meta-text">当前页可选 {{ currentPageSelectableDocuments.length }} 份</span>
          <span class="meta-text">导入中的资料需先取消任务后再编辑</span>
        </div>
        <div class="row-actions">
          <button
            class="ghost-button"
            :disabled="!currentPageSelectableDocuments.length || allCurrentPageSelectableSelected"
            @click="selectCurrentPageDocuments"
          >
            {{ allCurrentPageSelectableSelected ? '当前页已全选' : '选中当前页' }}
          </button>
          <button class="ghost-button" :disabled="!selectedDocumentIds.length" @click="clearSelectedDocuments">
            清空选择
          </button>
          <button class="primary-button" :disabled="!selectedEditableDocumentCount" @click="openBatchDialog">
            批量编辑 metadata
          </button>
          <button class="ghost-button" :disabled="!selectedEditableDocumentCount" @click="deleteSelectedDocuments">
            批量删除
          </button>
        </div>
      </div>
      <div class="table-like">
        <article v-for="item in documents" :key="item.id" class="table-row table-row-wrap table-row-selectable">
          <label class="selection-toggle">
            <input
              v-model="selectedDocumentIds"
              type="checkbox"
              :value="item.id"
              :disabled="documentHasActiveTask(item.id)"
            >
            <span>{{ documentHasActiveTask(item.id) ? '导入中' : '选择' }}</span>
          </label>
          <div class="table-main table-main--grow">
            <strong>{{ item.filename }}</strong>
            <span>{{ item.subject }} · {{ resourceTypeLabel(item.resource_type) }} · {{ item.mime_type }}</span>
            <span>上传时间 {{ formatDateTime(item.created_at) }}</span>
            <span v-if="item.error_message">{{ friendlyImportMessage(item.error_message) }}</span>
          </div>
          <div class="row-actions row-actions--wide row-actions--grow">
            <div class="meta-text-group">
              <span class="meta-text">{{ formatFileSize(item.size_bytes) }}</span>
              <span class="detail-chip">{{ statusLabel(item.status) }}</span>
              <span v-if="item.chunk_total" class="meta-text">片段 {{ item.chunk_total }}</span>
              <span v-if="item.question_chunk_count" class="meta-text">题目 {{ item.question_chunk_count }}</span>
              <span v-if="item.question_chunk_count" class="meta-text">答案 {{ item.answer_count }}</span>
              <span v-if="item.question_chunk_count" class="meta-text">解析 {{ item.explanation_count }}</span>
              <span v-if="item.grade" class="meta-text">{{ gradeLabel(item.grade) }}</span>
              <span v-if="item.chapter" class="meta-text">{{ item.chapter }}</span>
              <span v-if="item.section" class="meta-text">{{ item.section }}</span>
              <span v-if="item.difficulty" class="meta-text">难度 {{ difficultyLabel(item.difficulty) }}</span>
              <span v-for="tag in item.tags.slice(0, 4)" :key="`${item.id}-${tag}`" class="meta-text">#{{ tag }}</span>
              <span v-if="item.count_mismatch" class="detail-chip detail-chip--warning">
                {{
                  item.count_mismatch_kind === 'missing_answer_only'
                    ? '源文件缺独立答案'
                    : (documentHasActiveTask(item.id) || reingestingDocumentIds.includes(item.id))
                        ? '计数不一致，已自动重新切片'
                        : '计数不一致'
                }}
              </span>
            </div>
            <div class="row-actions">
              <button
                class="ghost-button"
                :disabled="documentHasActiveTask(item.id)"
                @click="openEditDialog(item)"
              >
                编辑 metadata
              </button>
              <button
                class="ghost-button"
                :disabled="item.status !== 'completed'"
                @click="openChunkPreview(item)"
              >
                查看切分
              </button>
              <button
                class="ghost-button"
                :disabled="documentHasActiveTask(item.id) || reingestingDocumentIds.includes(item.id)"
                @click="reingestDocument(item)"
              >
                {{
                  reingestingDocumentIds.includes(item.id)
                    ? '重新切片中...'
                    : documentHasActiveTask(item.id)
                      ? '导入中'
                      : '重新切片'
                }}
              </button>
              <button
                class="ghost-button"
                :disabled="documentHasActiveTask(item.id) || deletingDocumentIds.includes(item.id)"
                @click="deleteDocument(item)"
              >
                {{
                  deletingDocumentIds.includes(item.id)
                    ? '删除中...'
                    : documentHasActiveTask(item.id)
                      ? '导入中'
                      : '删除资料'
                }}
              </button>
            </div>
            <details v-if="hasTechnicalImportDetail(item.error_message)" class="detail-disclosure">
              <summary>技术详情</summary>
              <pre class="mono-block">{{ item.error_message }}</pre>
            </details>
          </div>
        </article>
        <p v-if="!documents.length" class="panel-subcopy">暂无匹配的资料记录。</p>
      </div>
      <van-pagination
        v-if="documentTotal > DOCUMENTS_PAGE_SIZE"
        v-model:current-page="documentPage"
        class="table-pagination"
        :total-items="documentTotal"
        :items-per-page="DOCUMENTS_PAGE_SIZE"
        force-ellipses
      />
    </section>

    <section class="panel">
      <div class="panel-header panel-header--stack">
        <div>
          <p class="eyebrow">Question Bank</p>
          <h2>题目总表</h2>
        </div>
        <div class="toolbar toolbar-wrap toolbar-end">
          <select v-model="questionSubjectFilter" class="toolbar-field toolbar-field--input" aria-label="筛选学科">
            <option value="all">全部学科</option>
            <option v-for="item in subjectOptions" :key="item" :value="item">{{ item }}</option>
          </select>
          <select v-model="questionResourceTypeFilter" class="toolbar-field toolbar-field--input" aria-label="筛选题库类型">
            <option value="all">全部题库类型</option>
            <option v-for="item in resourceTypeOptions" :key="item.value" :value="item.value">{{ item.label }}</option>
          </select>
          <select v-model="questionDifficultyFilter" class="toolbar-field toolbar-field--input" aria-label="筛选难度">
            <option value="all">全部难度</option>
            <option v-for="item in difficultyOptions" :key="item.value" :value="item.value">{{ item.label }}</option>
          </select>
          <select v-model="questionDisabledFilter" class="toolbar-field toolbar-field--input" aria-label="筛选状态">
            <option value="all">全部状态</option>
            <option value="enabled">已启用</option>
            <option value="disabled">已停用</option>
          </select>
          <input
            v-model="questionChapterFilter"
            class="toolbar-field toolbar-field--input"
            list="datalist-questionChapterFilter"
            placeholder="筛选章节"
            aria-label="筛选章节"
          />
          <datalist id="datalist-questionChapterFilter">
            <option v-for="s in questionChapterSuggestions" :key="s" :value="s" />
          </datalist>
          <input
            v-model="questionTagFilter"
            class="toolbar-field toolbar-field--input"
            list="datalist-questionTagFilter"
            placeholder="筛选标签"
            aria-label="筛选标签"
          />
          <datalist id="datalist-questionTagFilter">
            <option v-for="s in questionTagSuggestions" :key="s" :value="s" />
          </datalist>
          <input
            v-model="questionKeyword"
            class="toolbar-field toolbar-field--input toolbar-field--wide"
            placeholder="按题号、题干搜索"
            aria-label="按题号、题干搜索"
          />
        </div>
      </div>
      <div class="meta-text-group">
        <span class="meta-text">题目总数 {{ questionTotal }}</span>
        <span class="meta-text">当前页 {{ questions.length }} 题</span>
        <span class="meta-text">停用题目仍对教师/管理员可见，可恢复</span>
      </div>
      <div class="table-like">
        <article v-for="item in questions" :key="item.id" class="table-row table-row-wrap">
          <div class="table-main table-main--grow">
            <strong>{{ item.question_number ? `第${item.question_number}题` : `题目 #${item.id}` }}</strong>
            <span>{{ item.subject }} · {{ resourceTypeLabel(item.resource_type) }} · 来源 {{ item.document_filename || `资料 #${item.document_id}` }}</span>
            <div class="message-body" v-html="renderChunkBody(item.question_text, item.assets)"></div>
            <span>最后更新 {{ formatDateTime(item.updated_at) }}</span>
          </div>
          <div class="row-actions row-actions--wide row-actions--grow">
            <div class="meta-text-group">
              <span class="detail-chip">{{ item.is_disabled ? '已停用' : '已启用' }}</span>
              <span v-if="item.grade" class="meta-text">{{ gradeLabel(item.grade) }}</span>
              <span v-if="item.chapter" class="meta-text">{{ item.chapter }}</span>
              <span v-if="item.section" class="meta-text">{{ item.section }}</span>
              <span v-if="item.difficulty" class="meta-text">难度 {{ difficultyLabel(item.difficulty) }}</span>
              <span v-if="item.contains_images" class="meta-text">图片 {{ item.image_count }} 张</span>
              <span v-for="tag in item.tags.slice(0, 4)" :key="`${item.id}-${tag}`" class="meta-text">#{{ tag }}</span>
            </div>
            <div class="row-actions">
              <button
                class="ghost-button"
                :disabled="questionActionPending(item.id)"
                @click="openQuestionEditDialog(item)"
              >
                编辑 metadata
              </button>
              <button
                class="ghost-button"
                :disabled="questionActionPending(item.id)"
                @click="toggleQuestionDisabled(item)"
              >
                {{
                  questionActionPending(item.id)
                    ? '处理中...'
                    : item.is_disabled
                      ? '恢复题目'
                      : '停用题目'
                }}
              </button>
            </div>
          </div>
        </article>
        <p v-if="!questions.length" class="panel-subcopy">暂无匹配的题目记录。</p>
      </div>
      <van-pagination
        v-if="questionTotal > QUESTIONS_PAGE_SIZE"
        v-model:current-page="questionPage"
        class="table-pagination"
        :total-items="questionTotal"
        :items-per-page="QUESTIONS_PAGE_SIZE"
        force-ellipses
      />
    </section>

    <van-dialog :show="batchDialogVisible" title="批量编辑资料 metadata" class="wide-dialog" :show-confirm-button="false" :show-cancel-button="false" :teleport="undefined" @update:show="batchDialogVisible = $event">
      <p class="panel-subcopy">
        将对已选中的 {{ selectedEditableDocumentCount }} 份资料生效。未勾选的字段保持不变；勾选后留空表示清空。
      </p>
      <p class="panel-subcopy">
        章节/小节对拓展资料会自动忽略，难度仅对习题例题和题库试卷生效。
      </p>
      <div v-if="batchNeedsReingest" class="warning-banner">
        你正在批量修改资料类型。注意：metadata 更新不会重新切分历史内容，如需按新类型重建切分结果，请删除后重新上传。
      </div>
      <div class="batch-edit-grid">
        <label class="batch-edit-field">
          <span class="batch-edit-toggle"><input v-model="batchForm.apply_resource_type" type="checkbox"> 更新资料类型</span>
          <select v-model="batchForm.resource_type" class="toolbar-field toolbar-field--input" :disabled="!batchForm.apply_resource_type" @change="sanitizeBatchMetadata" aria-label="资料类型">
            <option v-for="item in resourceTypeOptions" :key="item.value" :value="item.value">{{ item.label }}</option>
          </select>
        </label>
        <label class="batch-edit-field">
          <span class="batch-edit-toggle"><input v-model="batchForm.apply_grade" type="checkbox"> 更新年级</span>
          <select v-model="batchForm.grade" class="toolbar-field toolbar-field--input" :disabled="!batchForm.apply_grade" aria-label="适用年级">
            <option v-for="item in gradeOptions" :key="item.label" :value="item.value">{{ item.label }}</option>
          </select>
        </label>
        <label class="batch-edit-field">
          <span class="batch-edit-toggle"><input v-model="batchForm.apply_chapter" type="checkbox"> 更新章节</span>
          <input
            v-model="batchForm.chapter"
            class="toolbar-field toolbar-field--input"
            placeholder="留空可清空章节"
            aria-label="更新章节"
            :disabled="!batchForm.apply_chapter || (batchForm.apply_resource_type && !batchResourceTypeSupportsChapter)"
          />
        </label>
        <label class="batch-edit-field">
          <span class="batch-edit-toggle"><input v-model="batchForm.apply_section" type="checkbox"> 更新小节</span>
          <input
            v-model="batchForm.section"
            class="toolbar-field toolbar-field--input"
            placeholder="留空可清空小节"
            aria-label="更新小节"
            :disabled="!batchForm.apply_section || (batchForm.apply_resource_type && !batchResourceTypeSupportsChapter)"
          />
        </label>
        <label class="batch-edit-field">
          <span class="batch-edit-toggle"><input v-model="batchForm.apply_difficulty" type="checkbox"> 更新难度</span>
          <select v-model="batchForm.difficulty" class="toolbar-field toolbar-field--input" :disabled="!batchForm.apply_difficulty || (batchForm.apply_resource_type && !batchResourceTypeSupportsDifficulty)" aria-label="题目难度">
            <option v-for="item in difficultyOptions" :key="item.value" :value="item.value">{{ item.label }}</option>
            <option value="">不限难度</option>
          </select>
        </label>
        <label class="batch-edit-field batch-edit-field--wide">
          <span class="batch-edit-toggle"><input v-model="batchForm.apply_tags" type="checkbox"> 更新标签</span>
          <input
            v-model="batchForm.tags"
            class="toolbar-field toolbar-field--input"
            placeholder="多个标签用逗号分隔；留空可清空全部标签"
            aria-label="更新标签"
            :disabled="!batchForm.apply_tags"
          />
        </label>
      </div>
      <div class="row-actions dialog-actions">
        <button class="ghost-button" @click="batchDialogVisible = false">取消</button>
        <button class="primary-button" :disabled="batchSaving" @click="saveBatchMetadata">
          {{ batchSaving ? '保存中...' : '批量保存 metadata' }}
        </button>
      </div>
    </van-dialog>

    <van-dialog :show="editDialogVisible" title="编辑资料 metadata" class="wide-dialog" :show-confirm-button="false" :show-cancel-button="false" :teleport="undefined" @update:show="editDialogVisible = $event">
      <div v-if="editNeedsReingest" class="warning-banner">
        你正在修改资料类型。注意：保存后只会更新 metadata，不会自动重新切分内容；如需按新类型处理，请删除后重新上传。
      </div>
      <div class="knowledge-meta-grid">
        <select v-model="editForm.resource_type" class="toolbar-field toolbar-field--input" aria-label="资料类型" @change="sanitizeEditMetadata">
          <option v-for="item in resourceTypeOptions" :key="item.value" :value="item.value">{{ item.label }}</option>
        </select>
        <select v-model="editForm.grade" class="toolbar-field toolbar-field--input" aria-label="适用年级">
          <option v-for="item in gradeOptions" :key="item.label" :value="item.value">{{ item.label }}</option>
        </select>
        <select v-model="editForm.difficulty" class="toolbar-field toolbar-field--input" v-if="editSupportsDifficulty" aria-label="题目难度">
          <option v-for="item in difficultyOptions" :key="item.value" :value="item.value">{{ item.label }}</option>
          <option value="">不限难度</option>
        </select>
        <input
          v-if="editSupportsChapter"
          v-model="editForm.chapter"
          class="toolbar-field toolbar-field--input"
          placeholder="章节，例如：第二章 机械运动"
          aria-label="章节"
        />
        <input
          v-if="editSupportsChapter"
          v-model="editForm.section"
          class="toolbar-field toolbar-field--input"
          placeholder="小节，例如：2.1 匀变速直线运动"
          aria-label="小节"
        />
        <input
          v-model="editForm.tags"
          class="knowledge-meta-grid__wide toolbar-field--input"
          placeholder="标签，多个标签用逗号分隔"
          aria-label="标签"
        />
      </div>
      <div class="row-actions dialog-actions">
        <button class="ghost-button" @click="editDialogVisible = false">取消</button>
        <button class="primary-button" :disabled="editSaving" @click="saveDocumentMetadata">
          {{ editSaving ? '保存中...' : '保存 metadata' }}
        </button>
      </div>
    </van-dialog>

    <van-dialog :show="questionEditDialogVisible" title="编辑题目 metadata" class="wide-dialog" :show-confirm-button="false" :show-cancel-button="false" :teleport="undefined" @update:show="questionEditDialogVisible = $event">
      <div v-if="editingQuestion" class="panel-subcopy">
        {{ editingQuestion.question_number ? `第${editingQuestion.question_number}题` : `题目 #${editingQuestion.id}` }}
        · {{ editingQuestion.document_filename || `资料 #${editingQuestion.document_id}` }}
      </div>
      <div class="knowledge-meta-grid">
        <select v-model="questionEditForm.difficulty" class="toolbar-field toolbar-field--input" aria-label="题目难度">
          <option v-for="item in difficultyOptions" :key="item.value" :value="item.value">{{ item.label }}</option>
          <option value="">不限难度</option>
        </select>
        <input
          v-model="questionEditForm.chapter"
          class="toolbar-field toolbar-field--input"
          placeholder="章节，例如：第二章 机械运动"
          aria-label="章节"
        />
        <input
          v-model="questionEditForm.section"
          class="toolbar-field toolbar-field--input"
          placeholder="小节，例如：2.1 匀变速直线运动"
          aria-label="小节"
        />
        <input
          v-model="questionEditForm.tags"
          class="knowledge-meta-grid__wide toolbar-field--input"
          placeholder="标签，多个标签用逗号分隔"
          aria-label="标签"
        />
      </div>
      <div class="row-actions dialog-actions">
        <button class="ghost-button" @click="questionEditDialogVisible = false">取消</button>
        <button class="primary-button" :disabled="questionEditSaving" @click="saveQuestionMetadata">
          {{ questionEditSaving ? '保存中...' : '保存 metadata' }}
        </button>
      </div>
    </van-dialog>

    <van-dialog :show="previewDialogVisible" title="切分结果预览" class="wide-dialog preview-dialog-wrap" :show-confirm-button="false" :show-cancel-button="false" :teleport="undefined" @update:show="previewDialogVisible = $event">
      <div v-if="previewDocument" class="preview-dialog">
        <div class="preview-summary">
          <div class="task-card-head">
            <strong>{{ previewDocument.filename }}</strong>
            <span>{{ previewDocument.subject }} · {{ resourceTypeLabel(previewDocument.resource_type) }}</span>
          </div>
          <div class="meta-text-group">
            <span v-if="previewSummary" class="meta-text">{{ previewSummary.splitMode }}</span>
            <span v-if="previewSummary" class="meta-text">片段 {{ previewSummary.totalChunks }}</span>
            <span v-if="previewSummary?.questionChunks" class="meta-text">题目 {{ previewSummary.questionChunks }}</span>
            <span v-if="previewSummary?.answerCount" class="meta-text">答案 {{ previewSummary.answerCount }}</span>
            <span v-if="previewSummary?.explanationCount" class="meta-text">解析 {{ previewSummary.explanationCount }}</span>
            <span v-if="previewSummary?.chapterCount" class="meta-text">章节 {{ previewSummary.chapterCount }}</span>
            <span v-if="previewSummary?.sectionCount" class="meta-text">小节 {{ previewSummary.sectionCount }}</span>
            <span v-if="previewSummary?.imageCount" class="meta-text">图片 {{ previewSummary.imageCount }} 张</span>
          </div>
          <p class="panel-subcopy">
            这里展示的是系统实际写入索引前的片段内容，可用于检查题干、答案、解析、图片和章节识别是否正确。
          </p>
          <div v-if="previewSummary?.warnings.length" class="warning-banner">
            <p v-for="warning in previewSummary.warnings" :key="warning">{{ warning }}</p>
          </div>
          <div v-if="previewSummary?.chapters.length" class="meta-text-group">
            <span class="meta-text">识别章节</span>
            <span
              v-for="chapter in previewSummary.chapters.slice(0, 6)"
              :key="chapter"
              class="meta-text"
            >
              {{ chapter }}
            </span>
            <span v-if="previewSummary.chapters.length > 6" class="meta-text">
              +{{ previewSummary.chapters.length - 6 }}
            </span>
          </div>
          <div v-if="previewSummary?.sections.length" class="meta-text-group">
            <span class="meta-text">识别小节</span>
            <span
              v-for="section in previewSummary.sections.slice(0, 6)"
              :key="section"
              class="meta-text"
            >
              {{ section }}
            </span>
            <span v-if="previewSummary.sections.length > 6" class="meta-text">
              +{{ previewSummary.sections.length - 6 }}
            </span>
          </div>
        </div>

        <p v-if="previewLoading" class="panel-subcopy">正在加载切分结果...</p>
        <p v-else-if="previewError" class="panel-subcopy">{{ previewError }}</p>
        <p v-else-if="!previewChunks.length" class="panel-subcopy">当前资料没有可展示的切分片段。</p>

        <div v-else class="preview-chunk-list">
          <article v-for="item in previewChunks" :key="item.id" class="preview-chunk-card">
            <div class="task-card-head">
              <strong>片段 {{ item.chunk_index + 1 }}</strong>
              <span>{{ chunkKindLabel(item.chunk_kind) }}</span>
            </div>
            <div class="meta-text-group">
              <span v-if="item.question_number" class="meta-text">第 {{ item.question_number }} 题</span>
              <span v-if="item.chapter" class="meta-text">{{ item.chapter }}</span>
              <span v-if="item.section" class="meta-text">{{ item.section }}</span>
              <span v-if="item.difficulty" class="meta-text">难度 {{ difficultyLabel(item.difficulty) }}</span>
              <span v-if="item.contains_images" class="meta-text">图片 {{ item.image_count }} 张</span>
              <span v-for="tag in item.tags.slice(0, 4)" :key="`${item.id}-${tag}`" class="meta-text">#{{ tag }}</span>
            </div>

            <div v-if="item.question_text" class="preview-field">
              <strong>题干</strong>
              <div class="message-body" v-html="renderChunkBody(item.question_text, item.assets)"></div>
            </div>
            <div v-if="item.answer_text" class="preview-field">
              <strong>答案</strong>
              <div class="message-body" v-html="renderChunkBody(item.answer_text, item.assets)"></div>
            </div>
            <div v-if="item.explanation_text" class="preview-field">
              <strong>解析</strong>
              <div class="message-body" v-html="renderChunkBody(item.explanation_text, item.assets)"></div>
            </div>
            <div class="preview-field">
              <strong>索引内容</strong>
              <div class="message-body" v-html="renderChunkBody(item.content, item.assets)"></div>
            </div>

            <div v-if="imageAssets(item).length" class="recommendation-card__images">
              <a
                v-for="asset in imageAssets(item)"
                :key="asset.asset_id"
                class="recommendation-image"
                :href="assetUrl(asset) || undefined"
                target="_blank"
                rel="noreferrer"
                @click.prevent="openAsset(asset)"
              >
                <img v-if="assetUrl(asset)" :src="assetUrl(asset)" :alt="asset.title || asset.filename" loading="lazy" />
                <span v-else>图片加载中...</span>
                <span>{{ asset.title || asset.filename }}</span>
              </a>
            </div>

            <div v-if="otherAssets(item).length" class="recommendation-card__assets">
              <a
                v-for="asset in otherAssets(item)"
                :key="asset.asset_id"
                :href="assetUrl(asset) || undefined"
                target="_blank"
                rel="noreferrer"
                @click.prevent="openAsset(asset)"
              >
                附件：{{ asset.title || asset.filename }}
              </a>
            </div>
          </article>
        </div>
      </div>
    </van-dialog>
  </section>
</template>

<style scoped>
.toolbar-field--input {
  min-height: 40px;
  padding: 6px 10px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: #fff;
  color: var(--ink);
  font: inherit;
}

.upload-picker {
  display: inline-flex;
  align-items: center;
}

.upload-picker__input {
  position: absolute;
  width: 1px;
  height: 1px;
  overflow: hidden;
  clip: rect(0 0 0 0);
  white-space: nowrap;
}

.upload-selected-list {
  margin: 10px 0;
  padding: 0;
  list-style: none;
  display: grid;
  gap: 6px;
}

.upload-selected-list li {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 6px 10px;
  border: 1px solid var(--line);
  border-radius: 8px;
  font-size: 13px;
  overflow-wrap: anywhere;
}

.upload-progress {
  width: 100%;
  height: 10px;
  appearance: none;
  border: 0;
  border-radius: 999px;
  overflow: hidden;
  background: rgba(50, 109, 96, 0.14);
}

.upload-progress--row {
  width: 160px;
}

.upload-progress::-webkit-progress-bar {
  border-radius: 999px;
  background: rgba(50, 109, 96, 0.14);
}

.upload-progress::-webkit-progress-value {
  border-radius: 999px;
  background: linear-gradient(90deg, #969696, #262626);
}

.upload-progress::-moz-progress-bar {
  border-radius: 999px;
  background: linear-gradient(90deg, #969696, #262626);
}

.dialog-actions {
  padding: 12px 16px;
}

.wide-dialog {
  width: min(94vw, 760px);
}

.preview-dialog-wrap {
  width: min(96vw, 1120px);
}

.wide-dialog :deep(.van-dialog__content) {
  max-height: 74vh;
  overflow-y: auto;
}
</style>
