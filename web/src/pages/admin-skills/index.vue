<script setup lang="ts">
import type { AIPurpose } from "@@/apis/admin/ai"
import type { Page } from "@@/apis/admin/jobs"
import type { Skill, SkillVersion } from "./apis"
import { usePageRequest } from "@@/composables/usePageRequest"
import { shanghaiTime } from "@@/utils/news"
import { isAxiosError, isCancel } from "axios"
import { ElMessageBox } from "element-plus"
import { onBeforeRouteLeave, onBeforeRouteUpdate } from "vue-router"
import { useUserStore } from "@/pinia/stores/user"
import { deleteVersionApi, getDiffApi, getSkillApi, getVersionApi, getVersionsApi, rollbackSkillApi, saveSkillApi } from "./apis"

const user = useUserStore()
const router = useRouter()
const route = useRoute()
const purpose = computed<AIPurpose>(() => route.query.purpose === "daily" ? "daily" : "realtime")
const current = ref<Skill>()
const viewed = ref<Skill>()
const history = ref<Page<SkillVersion>>()
const page = ref(1)
const request = usePageRequest()
const historyRequest = usePageRequest()
const versionRequest = usePageRequest()
const diffRequest = usePageRequest()
const editing = ref(false)
const content = ref("")
const changeNote = ref("")
const dirty = computed(() => editing.value && (content.value !== current.value?.content || !!changeNote.value))
const saving = ref(false)
const mutationError = ref("")
const conflict = ref(false)
const message = ref("")
const fromRevision = ref<number>()
const toRevision = ref<number>()
const diff = ref("")
const diffVisible = ref(false)
const rollback = ref<SkillVersion>()
const rollbackNote = ref("")
let disposed = false
let generation = 0
function loadHistory() {
  return historyRequest.run(() => getVersionsApi(purpose.value, page.value), value => history.value = value, "版本历史读取失败")
}
function load() {
  current.value = undefined
  viewed.value = undefined
  editing.value = false
  mutationError.value = ""
  conflict.value = false
  message.value = ""
  content.value = ""
  changeNote.value = ""
  history.value = undefined
  versionRequest.invalidate()
  diffRequest.invalidate()
  diffVisible.value = false
  void request.run(() => getSkillApi(purpose.value), (value) => {
    current.value = value
    viewed.value = value
    toRevision.value = value.revision
  }, "SKILL 读取失败")
  if (page.value !== 1) page.value = 1
  else void loadHistory()
}
function edit() {
  if (!current.value) return
  viewed.value = current.value
  content.value = current.value.content
  changeNote.value = ""
  editing.value = true
  mutationError.value = ""
  conflict.value = false
}
async function confirmLeave() {
  if (!dirty.value) return true
  try {
    await ElMessageBox.confirm("有未保存的 SKILL 修改，确定放弃并离开吗？", "未保存修改", { confirmButtonText: "放弃修改", cancelButtonText: "继续编辑", type: "warning" })
    return true
  } catch {
    return false
  }
}
async function cancelEdit() {
  if (!await confirmLeave()) return
  editing.value = false
  content.value = ""
  changeNote.value = ""
  viewed.value = current.value
}
async function viewVersion(revision: number) {
  if (!await confirmLeave()) return
  editing.value = false
  viewed.value = undefined
  void versionRequest.run(() => getVersionApi(purpose.value, revision), value => viewed.value = value, "版本正文读取失败")
}
function compare() {
  if (fromRevision.value == null || toRevision.value == null) return
  diff.value = ""
  diffVisible.value = true
  void diffRequest.run(() => getDiffApi(purpose.value, fromRevision.value!, toRevision.value!), value => diff.value = value.diff, "版本对比读取失败")
}
async function mutate(action: () => Promise<{ data: Skill | null }>, success: string) {
  if (saving.value) return
  const session = user.getSessionVersion()
  const target = purpose.value
  const currentGeneration = ++generation
  const active = () => !disposed && session === user.getSessionVersion() && target === purpose.value && currentGeneration === generation
  saving.value = true
  mutationError.value = ""
  conflict.value = false
  try {
    const response = await action()
    if (!active()) return
    if (response.data) {
      current.value = response.data
      viewed.value = response.data
      editing.value = false
      content.value = ""
      changeNote.value = ""
      toRevision.value = response.data.revision
    }
    rollback.value = undefined
    message.value = success
    void loadHistory()
  } catch (cause) {
    if (!active() || isCancel(cause)) return
    conflict.value = isAxiosError(cause) && cause.response?.status === 409
    mutationError.value = conflict.value ? "版本冲突：服务器已有新版本。本地未提交正文已保留，请先对比最新版本，不会覆盖他人更新。" : "操作失败。请检查版本限制、正文和提交说明；未模拟成功。"
  } finally {
    if (active()) saving.value = false
  }
}
function save() {
  if (!current.value || !content.value.trim() || content.value.length > 20000 || !changeNote.value.trim() || changeNote.value.length > 200 || !dirty.value) return
  const data = { content: content.value, change_note: changeNote.value, expected_revision: current.value.revision }
  void mutate(() => saveSkillApi(purpose.value, data), "新版本已保存并生效；只影响未来入队任务。")
}
function submitRollback() {
  if (!current.value || !rollback.value || !rollbackNote.value.trim() || rollbackNote.value.length > 200) return
  const data = { target_revision: rollback.value.revision, change_note: rollbackNote.value, expected_revision: current.value.revision }
  void mutate(() => rollbackSkillApi(purpose.value, data), "回滚已创建并生效为新版本，历史与任务快照保持不变。")
}
async function remove(version: SkillVersion) {
  if (version.is_current || version.origin === "builtin" || version.deleted_at || saving.value) return
  const session = user.getSessionVersion()
  const target = purpose.value
  try {
    await ElMessageBox.confirm(`逻辑删除 revision ${version.revision}？仅标记历史版本，不删除或修改任何任务快照。`, "确认逻辑删除", { confirmButtonText: "逻辑删除", cancelButtonText: "取消", type: "warning" })
  } catch {
    return
  }
  if (disposed || session !== user.getSessionVersion() || target !== purpose.value) return
  void mutate(() => deleteVersionApi(target, version.revision), "历史版本已逻辑删除，既有任务快照不受影响。")
}
function latestForComparison() {
  void versionRequest.run(() => getSkillApi(purpose.value), value => viewed.value = value, "最新版本读取失败")
}
function beforeUnload(event: BeforeUnloadEvent) {
  if (dirty.value) {
    event.preventDefault()
    event.returnValue = ""
  }
}
onBeforeRouteLeave(confirmLeave)
onBeforeRouteUpdate((to, from) => to.query.purpose === from.query.purpose || confirmLeave())
watch(purpose, () => {
  generation++
  saving.value = false
  load()
})
watch(page, loadHistory)
onMounted(() => {
  load()
  window.addEventListener("beforeunload", beforeUnload)
})
onBeforeUnmount(() => {
  disposed = true
  generation++
  window.removeEventListener("beforeunload", beforeUnload)
})
</script>

<template>
  <div class="stack">
    <div class="page-heading">
      <div><h1>SKILL 管理</h1><p>管理 AI 的分析规则，阅读、编辑与追溯每一次变更。</p></div><el-button :disabled="saving || dirty" @click="load">
        刷新版本
      </el-button>
    </div><div class="purpose-tabs">
      <button :class="{ active: purpose === 'realtime' }" :disabled="saving" @click="router.push({ query: { purpose: 'realtime' } })">
        <span class="icon" aria-hidden="true">bolt</span>实时分析 SKILL
      </button><button :class="{ active: purpose === 'daily' }" :disabled="saving" @click="router.push({ query: { purpose: 'daily' } })">
        <span class="icon" aria-hidden="true">auto_awesome</span>日报归纳 SKILL
      </button>
    </div><p v-if="request.loading.value" role="status">
      正在读取 SKILL…
    </p><p v-if="request.error.value" role="alert" class="notice error">
      {{ request.error.value }}
    </p><p v-if="message" role="status" class="notice">
      {{ message }}
    </p><div v-if="current" class="skill-grid">
      <section class="panel editor">
        <header>
          <div><h2>{{ purpose === 'realtime' ? '实时分析' : '每日归纳' }}规则</h2><span class="badge">当前 revision {{ current.revision }}</span><span class="badge">{{ current.origin === 'builtin' ? '系统内置' : '自定义版本' }}</span></div><div class="toolbar">
            <el-button v-if="!editing" :disabled="saving" @click="edit">
              编辑 SKILL
            </el-button><el-button v-else :disabled="saving" @click="cancelEdit">
              取消编辑
            </el-button>
          </div>
        </header><p class="hash mono">
          SHA256 {{ current.hash }}
        </p><p class="muted metadata">
          {{ current.created_at ? shanghaiTime(current.created_at) : '系统内置，尚无保存时间' }} · {{ current.created_by || '内置版本无作者记录' }}
        </p><p v-if="mutationError" role="alert" class="notice error">
          {{ mutationError }}
        </p><el-button v-if="conflict" @click="latestForComparison">
          读取最新版本供对比（保留本地编辑）
        </el-button><template v-if="editing">
          <label for="skill-content" class="field-label">规则正文（纯文本）<span>{{ content.length }} / 20000</span></label><textarea id="skill-content" v-model="content" :disabled="saving" maxlength="20000" spellcheck="false" aria-label="SKILL 正文" /><label for="change-note" class="field-label">提交说明</label><input id="change-note" v-model="changeNote" :disabled="saving" maxlength="200" placeholder="描述此次修改的目的" aria-label="提交说明"><div class="editor-footer">
            <span class="muted">{{ dirty ? '有未保存修改' : '无未保存修改' }}</span><el-button type="primary" :loading="saving" :disabled="!dirty || !content.trim() || !changeNote.trim()" @click="save">
              保存并生效
            </el-button>
          </div><details v-if="viewed && viewed.revision !== current.revision" open>
            <summary>服务器最新 revision {{ viewed.revision }}（只读对比）</summary><pre>{{ viewed.content }}</pre>
          </details>
        </template><template v-else>
          <p v-if="versionRequest.loading.value" role="status">
            正在读取版本…
          </p><p v-if="versionRequest.error.value" role="alert">
            {{ versionRequest.error.value }}
          </p><template v-if="viewed">
            <div class="view-label">
              <span class="badge">正在阅读 revision {{ viewed.revision }}</span><el-button v-if="viewed.revision !== current.revision" text @click="viewVersion(current.revision)">
                回到当前版本
              </el-button>
            </div><pre class="skill-content">{{ viewed.content }}</pre>
          </template>
        </template><footer class="text-safety">
          <span class="icon" aria-hidden="true">shield</span>纯文本展示，不执行 HTML、脚本或工具指令。
        </footer>
      </section><aside class="panel history">
        <h2>版本历史</h2><p class="muted">
          当前版本与系统内置版本不可删除。
        </p><p v-if="historyRequest.error.value" role="alert">
          {{ historyRequest.error.value }}
        </p><article v-for="version in history?.items" :key="version.revision" class="version" :class="{ deleted: version.deleted_at }">
          <header><strong class="mono">revision {{ version.revision }}</strong><span v-if="version.is_current" class="badge success">当前</span><span v-if="version.deleted_at" class="badge">已删除</span></header><p>{{ version.change_note || (version.origin === 'builtin' ? '系统内置规则' : '无提交说明') }}</p><small>{{ version.created_at ? shanghaiTime(version.created_at) : '无创建时间' }} · {{ version.created_by || '系统内置' }}</small><small v-if="version.rollback_from != null">回滚自 revision {{ version.rollback_from }}</small><div class="toolbar">
            <el-button text :disabled="!!version.deleted_at || saving" @click="viewVersion(version.revision)">
              阅读
            </el-button><el-button text :disabled="version.is_current || !!version.deleted_at || saving || dirty" @click="rollback = version; rollbackNote = ''">
              回滚
            </el-button><el-button text :disabled="version.is_current || version.origin === 'builtin' || !!version.deleted_at || saving" @click="remove(version)">
              删除
            </el-button>
          </div>
        </article><nav v-if="history && history.total > history.page_size" class="pagination">
          <el-button :disabled="page <= 1" @click="page--">
            上一页
          </el-button><span>{{ page }}</span><el-button :disabled="page * history.page_size >= history.total" @click="page++">
            下一页
          </el-button>
        </nav><div class="diff-controls">
          <h3>版本对比</h3><label>从 revision<input v-model.number="fromRevision" type="number" min="0" aria-label="对比起始版本"></label><label>到 revision<input v-model.number="toRevision" type="number" min="0" aria-label="对比目标版本"></label><el-button :disabled="fromRevision == null || toRevision == null" @click="compare">
            查看差异
          </el-button>
        </div>
      </aside>
    </div><aside class="notice warning">
      新版本仅影响未来入队任务，不修改已排队任务的配置 / SKILL 快照，不重跑历史结果。模型协议测试资格与 SKILL 版本独立；保存规则不会伪造上游测试。
    </aside>
  </div><el-dialog v-model="diffVisible" title="版本差异 · Unified Diff" width="1000px" @closed="diffRequest.invalidate()">
    <p v-if="diffRequest.loading.value" role="status">
      正在比较…
    </p><p v-else-if="diffRequest.error.value" role="alert">
      {{ diffRequest.error.value }}
    </p><pre v-else class="diff">{{ diff || '两个版本无正文差异。' }}</pre>
  </el-dialog><el-dialog :model-value="!!rollback" title="回滚为新版本" width="520px" @update:model-value="value => { if (!value && !saving) rollback = undefined }">
    <p>以 revision {{ rollback?.revision }} 的正文创建一个新版本，不倒改历史，也不改变任务快照。</p><label class="field-label" for="rollback-note">回滚说明</label><input id="rollback-note" v-model="rollbackNote" maxlength="200" aria-label="回滚说明"><p v-if="mutationError" role="alert" class="notice error">
      {{ mutationError }}
    </p><el-button type="primary" :loading="saving" :disabled="!rollbackNote.trim()" @click="submitRollback">
      确认回滚并生效
    </el-button>
  </el-dialog>
</template>

<style scoped lang="scss">
.stack > .page-heading {
  margin-bottom: 8px;
}
.purpose-tabs {
  display: flex;
  gap: 24px;
  border-bottom: 1px solid var(--line);
}
.purpose-tabs button {
  border: 0;
  background: none;
  border-bottom: 2px solid transparent;
  padding: 12px 0;
  display: flex;
  align-items: center;
  gap: 8px;
  color: var(--muted);
  font-size: var(--font-size-body);
}
.purpose-tabs .active {
  border-color: #003441;
  color: var(--ink);
  font-weight: 700;
}
.skill-grid {
  display: grid;
  grid-template-columns: minmax(0, 2fr) minmax(250px, 1fr);
  gap: 24px;
}
.editor > header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}
.editor h2 {
  font-size: 18px;
  margin-bottom: 12px;
}
.editor .badge {
  margin-right: 6px;
}
.hash {
  font-size: var(--font-size-small);
  overflow-wrap: anywhere;
  background: #f3f4f5;
  padding: 10px;
  margin: 20px 0 8px;
  border-radius: 4px;
}
.metadata {
  font-size: var(--font-size-small);
}
.skill-content,
pre {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  word-break: break-word;
  font-size: var(--font-size-body);
  line-height: 1.9;
  background: #f9f9fa;
  border: 1px solid #e1e5e7;
  border-radius: 6px;
  padding: 20px;
  max-height: 650px;
  overflow: auto;
  margin: 16px 0;
}
.view-label {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.view-label .el-button {
  font-size: var(--font-size-small);
}
.field-label {
  display: flex;
  justify-content: space-between;
  gap: 8px;
  font-size: var(--font-size-body);
  font-weight: 700;
  margin: 20px 0 8px;
}
.field-label > span {
  font-size: var(--font-size-small);
  font-weight: 400;
  color: var(--muted);
}
textarea {
  display: block;
  width: 100%;
  height: 500px;
  resize: vertical;
  border: 1px solid #0f4c5c;
  border-radius: 6px;
  background: #f9f9fa;
  padding: 16px;
  box-sizing: border-box;
  font:
    var(--font-size-body)/1.9 "Spline Sans Mono",
    monospace;
  color: #191c1d;
}
input {
  width: 100%;
  padding: 10px 12px;
  border: 1px solid var(--line);
  border-radius: 4px;
  background: #fff;
  box-sizing: border-box;
  font-size: var(--font-size-body);
}
.editor-footer {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  margin-top: 20px;
  font-size: var(--font-size-small);
}
.text-safety {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: var(--font-size-small);
  color: var(--muted);
  border-top: 1px solid #e1e5e7;
  padding-top: 16px;
  margin-top: 24px;
}
.text-safety .icon {
  font-size: 16px;
}
.history h2 {
  font-size: var(--font-size-section);
}
.history > .muted {
  font-size: var(--font-size-small);
}
.version {
  border-top: 1px solid #e1e5e7;
  padding: 16px 0;
}
.version header {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: var(--font-size-body);
  flex-wrap: wrap;
}
.version p {
  font-size: var(--font-size-small);
  margin: 8px 0;
}
.version small {
  display: block;
  font-size: var(--font-size-small);
  color: var(--muted);
  margin-top: 4px;
}
.version .el-button {
  padding: 4px;
  font-size: var(--font-size-small);
  min-height: 24px;
}
.version .toolbar {
  margin-top: 12px;
  justify-content: space-between;
}
.version.deleted {
  opacity: 0.65;
}
.diff-controls {
  border-top: 1px solid var(--line);
  padding-top: 20px;
}
.diff-controls label {
  display: block;
  font-size: var(--font-size-body);
  margin: 12px 0;
}
.diff-controls input {
  margin-top: 6px;
}
.notice {
  font-size: var(--font-size-small);
}
.diff {
  max-height: 70vh;
  font-size: var(--font-size-body);
  white-space: pre-wrap;
}
.history .pagination {
  gap: 8px;
  font-size: var(--font-size-small);
}
.history .pagination .el-button {
  font-size: var(--font-size-small);
  padding: 4px 8px;
}
details summary {
  cursor: pointer;
  font-size: var(--font-size-small);
  margin-top: 24px;
}
@media (max-width: 1100px) {
  .skill-grid {
    grid-template-columns: 1fr;
  }
  .history {
    max-height: none;
  }
}
@media (max-width: 767px) {
  .purpose-tabs {
    gap: 20px;
  }
  .purpose-tabs button {
    font-size: var(--font-size-body);
  }
  .skill-content,
  pre {
    padding: 12px;
    font-size: var(--font-size-small);
  }
  .editor-footer {
    flex-wrap: wrap;
  }
  .diff {
    font-size: var(--font-size-small);
  }
}
</style>
