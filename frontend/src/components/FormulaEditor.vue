<script setup lang="ts">
import { computed, nextTick, ref } from 'vue'
import { copiedEquationTemplate, formulaExamples, formulaTemplates, insertFormulaTemplate, readFormulaSelection, type FormulaSelection, type FormulaTemplate } from '../utils/formulaEditor'
import { renderRichText } from '../utils/richText'

const props = defineProps<{
  modelValue: string
  disabled?: boolean
  composerComposing?: boolean
  getComposerSelection: () => FormulaSelection | undefined
}>()
const emit = defineEmits<{ 'update:modelValue': [value: string]; finished: [selection: FormulaSelection] }>()
const editorOpen = ref(false)
const helpOpen = ref(false)
const mobileTab = ref('edit')
const textarea = ref<HTMLTextAreaElement | null>(null)
const selection = ref<FormulaSelection>({ selectionStart: 0, selectionEnd: 0, selectionDirection: 'none' })
const composing = ref(false)
const draft = computed({ get: () => props.modelValue, set: (value: string) => emit('update:modelValue', value) })
const preview = computed(() => renderRichText(props.modelValue))
const structures = [
  { label: '分式', fields: ['分子', '分母'], source: ([top, bottom]: string[]) => `\\frac{${top}}{${bottom}}` },
  { label: '根号', fields: ['根号内的内容'], source: ([value]: string[]) => `\\sqrt{${value}}` },
  { label: '上标', fields: ['底数', '上标'], source: ([base, exponent]: string[]) => `{${base}}^{${exponent}}` },
  { label: '下标', fields: ['主体', '下标'], subscript: true, source: ([base, subscript]: string[]) => `{${base}}_{${subscript}}` },
  { label: '上下标', fields: ['主体', '下标', '上标'], subscript: true, source: ([base, subscript, exponent]: string[]) => `{${base}}_{${subscript}}^{${exponent}}` },
]
const structure = ref<(typeof structures)[number] | null>(null)
const structureFields = ref<string[]>([])
const selectedEquation = computed(() => copiedEquationTemplate(
  props.modelValue.slice(selection.value.selectionStart, selection.value.selectionEnd),
))
const structureSource = computed(() => {
  if (!structure.value) return ''
  const values = structureFields.value.map((value) => value.trim())
  if (values.some((value) => !value || /[\\${}&#^_%~`]/.test(value))) return ''
  return `$${structure.value.source(values)}$`
})

function openStructure(item: (typeof structures)[number]) {
  rememberSelection()
  mobileTab.value = 'edit'
  structure.value = item
  structureFields.value = item.fields.map(() => '')
}

async function insertStructure() {
  if (props.disabled || composing.value || !structure.value || !structureSource.value) return
  const template = { label: structure.value.label, source: structureSource.value }
  structure.value = null
  await insert(template)
}

async function formatSelectedEquation() {
  rememberSelection()
  if (selectedEquation.value) await insert(selectedEquation.value)
}

function rememberSelection() {
  if (textarea.value && !composing.value) selection.value = readFormulaSelection(textarea.value)
}
function openEditor() {
  if (props.disabled || props.composerComposing) return
  mobileTab.value = 'edit'
  const end = props.modelValue.length
  selection.value = props.getComposerSelection() ?? { selectionStart: end, selectionEnd: end, selectionDirection: 'none' }
  editorOpen.value = true
}

defineExpose({ openEditor })
async function focusEditor() {
  await nextTick()
  if (!editorOpen.value || helpOpen.value || mobileTab.value !== 'edit') return
  const { selectionStart, selectionEnd, selectionDirection } = selection.value
  textarea.value?.setSelectionRange(selectionStart, selectionEnd, selectionDirection)
  textarea.value?.focus({ preventScroll: true })
}
function closeEditor() {
  if (textarea.value === document.activeElement) rememberSelection()
  structure.value = null
  composing.value = false
  emit('finished', selection.value)
}
async function insert(template: FormulaTemplate) {
  if (props.disabled || composing.value || props.composerComposing) return
  if (!editorOpen.value) openEditor()
  const result = insertFormulaTemplate(props.modelValue, selection.value.selectionStart, selection.value.selectionEnd, template)
  emit('update:modelValue', result.text)
  selection.value = { selectionStart: result.selectionStart, selectionEnd: result.selectionEnd, selectionDirection: 'none' }
  helpOpen.value = false
  mobileTab.value = 'edit'
  await focusEditor()
}
function endComposition() {
  composing.value = false
  rememberSelection()
}
</script>

<template>
  <div class="formula-editor-actions">
    <slot name="trigger">
      <button type="button" class="ghost-button" :disabled="disabled || composerComposing" @mousedown.prevent @click="openEditor">公式编辑</button>
    </slot>
    <button type="button" class="ghost-button" :disabled="composerComposing" @mousedown.prevent @click="helpOpen = true">语法说明</button>
  </div>
  <van-dialog
    :show="editorOpen"
    title="Markdown 公式编辑"
    class="formula-editor-dialog"
    :show-confirm-button="false"
    :show-cancel-button="false"
    :close-on-click-overlay="true"
    :teleport="undefined"
    @update:show="editorOpen = $event"
    @opened="!structure && focusEditor()"
    @close="closeEditor"
  >
    <div class="formula-editor-toolbar" aria-label="常用公式模板">
      <button v-for="item in formulaTemplates" :key="item.label" type="button" class="ghost-button" :disabled="disabled || composing" @mousedown.prevent @click="insert(item)">{{ item.label }}</button>
      <button type="button" class="ghost-button" :disabled="composing" @mousedown.prevent @click="rememberSelection(); helpOpen = true">语法说明</button>
    </div>
    <div class="formula-editor-tabs" role="tablist" aria-label="编辑和预览">
      <button id="formula-edit-tab" type="button" role="tab" aria-controls="formula-source-panel" :aria-selected="mobileTab === 'edit'" @click="mobileTab = 'edit'">编辑</button>
      <button id="formula-preview-tab" type="button" role="tab" aria-controls="formula-preview-panel" :aria-selected="mobileTab === 'preview'" :disabled="composing" @click="rememberSelection(); mobileTab = 'preview'">预览</button>
    </div>
    <div class="formula-structure" :class="{ 'formula-structure--mobile-hidden': mobileTab === 'preview' }">
      <div class="formula-editor-toolbar" aria-label="按结构填写公式">
        <button v-for="item in structures" :key="item.label" type="button" class="ghost-button" :disabled="disabled || composing" @mousedown.prevent @click="openStructure(item)">填写{{ item.label }}</button>
        <button type="button" class="ghost-button" :disabled="disabled || composing || !selectedEquation" @mousedown.prevent @click="formatSelectedEquation">整理所选公式</button>
      </div>
      <div v-if="structure" class="formula-structure-form">
        <label v-for="(field, index) in structure.fields" :key="field">
          {{ field }}
          <input v-model="structureFields[index]" :disabled="disabled" type="text" maxlength="80" @compositionstart="composing = true" @compositionend="composing = false" @change="composing = false" />
        </label>
        <p v-if="structureSource" class="message-body" v-html="renderRichText(structureSource)"></p>
        <p v-else-if="structure.subscript">下标可填多个字符，如 12。手写示例 <code>$x_{12}$</code>。</p>
        <p v-else>填写各部分，可用字母、数字和运算符。</p>
        <div class="formula-editor-toolbar">
          <button type="button" class="primary-button" :disabled="disabled || composing || !structureSource" @click="insertStructure">插入公式</button>
          <button type="button" class="ghost-button" :disabled="composing" @click="structure = null; focusEditor()">取消</button>
        </div>
      </div>
    </div>
    <div class="formula-editor-columns" :data-active-tab="mobileTab">
      <section id="formula-source-panel" class="formula-editor-source" aria-labelledby="formula-source-label">
        <label id="formula-source-label" for="formula-source">Markdown 源码</label>
        <textarea id="formula-source" ref="textarea" v-model="draft" :disabled="disabled" spellcheck="false" placeholder="输入文字和公式，例如：我认为 $F = ma$，但不知道如何确定加速度。" @input="rememberSelection" @select="rememberSelection" @click="rememberSelection" @keyup="rememberSelection" @blur="rememberSelection" @compositionstart="composing = true" @compositionend="endComposition" @change="endComposition" />
      </section>
      <section id="formula-preview-panel" class="formula-editor-preview" aria-label="渲染预览">
        <div class="formula-editor-panel-label">渲染预览</div>
        <div v-if="modelValue.trim()" class="message-body" v-html="preview"></div>
        <p v-else class="formula-editor-empty">在编辑区输入文字或插入公式，这里会显示渲染效果。</p>
      </section>
    </div>
    <div class="formula-editor-dialog__footer">
      <span class="formula-editor-note">修改自动保留在当前草稿中，完成后可在输入框发送。</span>
      <button type="button" class="primary-button" :disabled="composing" @click="editorOpen = false">完成编辑</button>
    </div>
  </van-dialog>
  <van-dialog
    :show="helpOpen"
    title="Markdown 与公式语法说明"
    class="formula-help-dialog"
    :show-confirm-button="false"
    :show-cancel-button="false"
    :teleport="undefined"
    @closed="editorOpen && focusEditor()"
  >
    <p>文字使用 Markdown，公式内部使用 LaTeX 语法。用 <code>$…$</code> 写行内公式，用 <code>$$…$$</code> 写独立公式；也支持 <code>\(…\)</code> 和 <code>\[…\]</code>。</p>
    <p>在已有公式内插入模板时只插入 LaTeX 内容，不重复添加定界符。嵌套分式时，可选中根号中的 x 再点“分式”，得到 <code>$\sqrt{\frac{a}{b}}$</code>。</p>
    <p>可以用「填写上下标」输入带编号又带平方的物理量。粘贴含等号或不等号的算式后，可选中算式，点「整理所选公式」，再检查预览。复制时丢失的上下标需要手动补填。</p>
    <p>公式定界符应成对闭合，花括号用于分组，例如 <code>x_{12}</code>。命令前输入一个反斜杠；公式请写在代码块之外，三个反引号包裹的代码块不会渲染公式。未闭合或错误公式会保留可读内容，部分未知命令会标红显示。</p>
    <div class="formula-help-examples">
      <article v-for="item in formulaExamples" :key="item.label" class="formula-help-example">
        <div class="formula-help-example-heading"><strong>{{ item.label }}</strong><button type="button" class="ghost-button" :disabled="disabled" @click="insert(item)">插入示例</button></div>
        <pre><code>{{ item.source }}</code></pre>
        <div class="message-body" v-html="renderRichText(item.source)"></div>
      </article>
    </div>
    <div class="formula-help-dialog__footer"><button type="button" class="primary-button" @click="helpOpen = false">知道了</button></div>
  </van-dialog>
</template>

<style scoped>
.formula-editor-dialog {
  width: min(1100px, 96vw);
}

.formula-editor-dialog :deep(.van-dialog__content),
.formula-help-dialog :deep(.van-dialog__content) {
  max-height: 74vh;
  overflow-y: auto;
}

.formula-editor-dialog__footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 16px;
}

.formula-help-dialog {
  width: min(900px, 96vw);
}

.formula-help-dialog__footer {
  display: flex;
  justify-content: flex-end;
  padding: 10px 16px;
}

.formula-structure-form {
  display: flex;
  align-items: end;
  flex-wrap: wrap;
  gap: 8px;
  margin-block: 8px;
}

.formula-structure-form label {
  display: grid;
  gap: 4px;
}

.formula-structure-form input {
  width: 9rem;
  max-width: 100%;
  padding: 6px;
}

.formula-structure-form p {
  flex-basis: 100%;
  margin: 0;
}
</style>
