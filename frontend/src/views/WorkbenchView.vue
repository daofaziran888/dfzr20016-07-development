<template>
  <section class="page" :data-module="meta.key">
    <header class="page-head">
      <div>
        <h2>{{ meta.name }}</h2>
        <p class="page-desc">{{ meta.desc }}</p>
      </div>
      <div class="page-actions">
        <button class="btn primary" data-testid="open-create" type="button" @click="openCreate">
          登记{{ meta.entity }}
        </button>
        <button class="btn" data-testid="export" type="button" @click="exportRows">
          导出{{ meta.name }}清单
        </button>
      </div>
    </header>

    <div class="stat-row">
      <article v-for="item in stats" :key="item.label" class="stat-card">
        <span class="stat-label">{{ item.label }}</span>
        <strong class="stat-value">{{ item.value }}</strong>
      </article>
    </div>

    <div class="actor-bar" data-testid="actor-bar">
      <label class="filter-item">
        <span>当前办理坐席</span>
        <select v-model="currentActor" data-testid="actor-select">
          <option value="">未指定（按原流程）</option>
          <option v-for="agent in agentOptions" :key="agent.id" :value="String(agent['坐席姓名'])">
            {{ agent['坐席姓名'] }}（{{ agent['技能组'] }}·{{ agent['在线状态'] }}）
          </option>
        </select>
      </label>
      <span class="actor-hint">领取凭据、提交复核等动作将以该坐席身份鉴权，越权操作不占额。</span>
    </div>

    <section v-if="meta.key === 'review_dispatch'" class="dispatch-panel" data-testid="dispatch-panel">
      <div class="panel-block">
        <h4>坐席实际占用额度</h4>
        <table class="data-table compact">
          <thead>
            <tr><th>坐席</th><th>技能组</th><th>在线状态</th><th>实际占用</th><th>服务上限</th><th>可用名额</th></tr>
          </thead>
          <tbody>
            <tr v-for="q in quotaRows" :key="q.坐席姓名">
              <td>{{ q.坐席姓名 }}</td><td>{{ q.技能组 }}</td><td>{{ q.在线状态 }}</td>
              <td>{{ q.实际占用 }}</td><td>{{ q.服务上限 }}</td><td>{{ q.可用名额 }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <div class="panel-block">
        <h4>按复核号追踪受理 / 交班 / 领取链路</h4>
        <form class="filter-bar" @submit.prevent="lookupTrace">
          <label class="filter-item">
            <span>复核编号</span>
            <input v-model="traceNo" placeholder="如 HUMA-0021" data-testid="trace-input" />
          </label>
          <button class="btn" type="submit" data-testid="trace-query">查询链路</button>
        </form>
        <div v-if="traceResult" class="trace-result" data-testid="trace-result">
          <p>生效凭据：{{ traceResult.生效凭据 ? traceResult.生效凭据['登记编号'] + '（' + traceResult.生效凭据['凭据状态'] + '）' : '无（当前无占席凭据）' }}</p>
          <p v-if="traceResult.最近凭据 && !traceResult.生效凭据">最近凭据：{{ traceResult.最近凭据['登记编号'] }}（{{ traceResult.最近凭据['凭据状态'] }}）</p>
          <p>复核结论：{{ traceResult.复核记录 ? traceResult.复核记录['人工判定'] || '待判定' : '未找到复核记录' }}（状态：{{ traceResult.复核记录?.status ?? '—' }}）</p>
          <ul>
            <li v-for="cred in traceResult.凭据链路" :key="String(cred.id)">
              {{ cred['登记编号'] }} · {{ cred['凭据状态'] }} · 领取坐席：{{ cred['领取坐席'] || '—' }}
            </li>
          </ul>
        </div>
      </div>
    </section>

    <p class="status-legend">
      <span v-for="item in statusSummary" :key="item.status" class="legend-item">
        {{ item.status }}：{{ item.count }}
      </span>
    </p>

    <form class="filter-bar" @submit.prevent="reload">
      <label v-for="field in filterFields" :key="field" class="filter-item">
        <span>{{ field }}</span>
        <input v-model="filters[field]" :data-testid="`filter-${field}`" :placeholder="`按${field}检索`" />
      </label>
      <button class="btn" data-testid="query" type="submit">查询</button>
      <button class="btn ghost" data-testid="reset" type="button" @click="resetFilters">重置条件</button>
    </form>

    <div class="table-scroll"><table class="data-table">
      <thead>
        <tr>
          <th v-for="column in meta.fields" :key="column">{{ column }}</th>
          <th>当前状态</th>
          <th>可执行动作</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="row in rows" :key="String(row.id)" :data-testid="`row-${row.id}`" :data-status="String(row.status)">
          <td v-for="column in meta.fields" :key="column">{{ row[column] ?? '—' }}</td>
          <td>{{ row.status }}</td>
          <td class="row-actions">
            <button
              v-for="action in meta.actions"
              :key="action"
              class="link"
              type="button"
              :data-testid="`action-${row.id}-${action}`"
              @click="runAction(action, row)"
            >
              {{ action }}
            </button>
          </td>
        </tr>
        <tr v-if="!rows.length">
          <td :colspan="meta.fields.length + 2" class="empty-state">
            暂无{{ meta.name }}数据，可先登记{{ meta.entity }}
          </td>
        </tr>
      </tbody>
    </table></div>

    <div v-if="showCreate" class="modal-backdrop" data-testid="create-modal">
      <form class="modal" @submit.prevent="submitCreate">
        <h3>登记{{ meta.entity }}</h3>
        <label v-for="field in meta.fields" :key="field" class="create-field">
          <span>{{ field }}</span>
          <input v-model="createValues[field]" :data-testid="`create-${field}`" :required="meta.fields.slice(0, 3).includes(field)" />
        </label>
        <div class="page-actions">
          <button class="btn" type="button" @click="showCreate = false">取消</button>
          <button class="btn primary" data-testid="submit-create" type="submit" :disabled="creating">
            {{ creating ? '提交中…' : '确认登记' }}
          </button>
        </div>
      </form>
    </div>

    <footer class="page-foot">
      <span>共 {{ total }} 条{{ meta.name }}记录</span>
      <span v-if="errorMessage" class="error-text">{{ errorMessage }}</span>
    </footer>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import {
  createEntry,
  downloadEntries,
  getAgentQuota,
  getReviewTrace,
  listEntries,
  moduleMeta,
  runAction as applyAction,
} from '@/api/backend-service'
import type { AgentQuota, ReviewTrace } from '@/api/backend-service'
import type { EntryRow } from '@/data/types'

const props = defineProps<{ moduleKey: string }>()
const meta = moduleMeta(props.moduleKey)
const rows = ref<EntryRow[]>([])
const total = ref(0)
const errorMessage = ref('')
const filters = ref<Record<string, string>>({})
const filterFields = meta.fields.slice(0, 3)
const showCreate = ref(false)
const creating = ref(false)
const createValues = ref<Record<string, string>>({})
const currentActor = ref('')
const agentOptions = ref<EntryRow[]>([])
const quotaRows = ref<AgentQuota[]>([])
const traceNo = ref('')
const traceResult = ref<ReviewTrace | null>(null)
const stats = computed(() => [
  { label: meta.metrics[0], value: total.value },
  { label: meta.metrics[1], value: rows.value.filter((row) => row.status === meta.statuses[1]).length },
  {
    label: meta.metrics[2],
    value: rows.value.filter((row) => row.status === (meta.statuses.includes('已确认') ? '已确认' : meta.statuses[meta.statuses.length - 1])).length,
  },
])
const statusSummary = computed(() =>
  meta.statuses.map((status) => ({
    status,
    count: rows.value.filter((row) => String(row.status) === status).length,
  })),
)

function resetFilters() {
  filters.value = {}
  void reload()
}

async function exportRows() {
  errorMessage.value = ''
  try {
    await downloadEntries(meta.key, filters.value)
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '导出失败'
  }
}

function openCreate() {
  createValues.value = Object.fromEntries(meta.fields.map((field) => [field, '']))
  errorMessage.value = ''
  showCreate.value = true
}

async function submitCreate() {
  creating.value = true
  errorMessage.value = ''
  try {
    const result = await createEntry(meta.key, createValues.value)
    if (!result.ok) throw new Error(result.message)
    showCreate.value = false
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '登记失败'
  } finally {
    creating.value = false
  }
}

async function runAction(action: string, row: EntryRow) {
  errorMessage.value = ''
  try {
    const result = await applyAction(meta.key, Number(row.id), action, currentActor.value)
    if (!result.ok) throw new Error(result.message)
    await reload()
    if (meta.key === 'review_dispatch') await loadQuota()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '操作失败'
  }
}

async function loadAgents() {
  try {
    const payload = await listEntries('agent')
    agentOptions.value = payload.items
  } catch {
    agentOptions.value = []
  }
}

async function loadQuota() {
  try {
    quotaRows.value = await getAgentQuota()
  } catch {
    quotaRows.value = []
  }
}

async function lookupTrace() {
  errorMessage.value = ''
  traceResult.value = null
  if (!traceNo.value.trim()) {
    errorMessage.value = '请输入复核编号'
    return
  }
  try {
    traceResult.value = await getReviewTrace(traceNo.value.trim())
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '链路查询失败'
  }
}

let requestNumber = 0
async function reload() {
  const current = ++requestNumber
  errorMessage.value = ''
  try {
    const payload = await listEntries(meta.key, filters.value)
    if (current !== requestNumber) return
    rows.value = payload.items
    total.value = payload.total
  } catch (error) {
    if (current === requestNumber) errorMessage.value = error instanceof Error ? error.message : '业务列表读取失败'
  }
}

onMounted(() => {
  void reload()
  void loadAgents()
  if (meta.key === 'review_dispatch') void loadQuota()
})
</script>
