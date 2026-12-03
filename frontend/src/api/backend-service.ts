import { request } from './client'
import { moduleMeta } from '@/data/modules'
import type { ActionResult, EntryRow, OverviewResult, PageResult } from '@/data/types'

export { moduleMeta }

export async function listEntries(
  key: string,
  filters: Record<string, string> = {},
): Promise<PageResult> {
  const query = new URLSearchParams(filters)
  query.set('size', '200')
  const items: EntryRow[] = []
  for (let page = 1; ; page++) {
    query.set('page', String(page))
    const response = await request(`/api/${key}?${query}`)
    if (!response.ok) throw new Error('业务数据读取失败')
    const result: PageResult = await response.json()
    items.push(...result.items)
    if (!result.items.length || items.length >= result.total) {
      return { ...result, items, total: items.length }
    }
  }
}

export async function createEntry(
  key: string,
  values: Record<string, string>,
): Promise<ActionResult> {
  const response = await request(`/api/${key}`, {
    method: 'POST',
    body: JSON.stringify({ values }),
  })
  return await response.json()
}

export async function runAction(
  key: string,
  id: number,
  action: string,
  actor = '',
): Promise<ActionResult> {
  const response = await request(`/api/${key}/${id}/actions`, {
    method: 'POST',
    body: JSON.stringify({ action, actor }),
  })
  return await response.json()
}

export async function downloadEntries(
  key: string,
  filters: Record<string, string> = {},
): Promise<void> {
  const query = new URLSearchParams(filters).toString()
  const response = await request(`/api/${key}/export?${query}`)
  if (!response.ok) throw new Error('业务数据导出失败')
  const url = URL.createObjectURL(await response.blob())
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = `${key}.csv`
  document.body.appendChild(anchor)
  anchor.click()
  document.body.removeChild(anchor)
  URL.revokeObjectURL(url)
}

export async function loadOverview(): Promise<OverviewResult> {
  const response = await request('/api/overview')
  if (!response.ok) throw new Error('运营概览读取失败')
  return await response.json()
}

export type AgentQuota = {
  坐席姓名: string
  技能组: string
  在线状态: string
  坐席状态: string
  服务上限: number
  实际占用: number
  可用名额: number
}

export async function getAgentQuota(): Promise<AgentQuota[]> {
  const response = await request('/api/feature/agent-quota')
  if (!response.ok) throw new Error('坐席额度读取失败')
  return (await response.json()).items as AgentQuota[]
}

export type ReviewTrace = {
  复核编号: string
  复核记录: EntryRow | null
  生效凭据: EntryRow | null
  最近凭据: EntryRow | null
  凭据链路: EntryRow[]
}

export async function getReviewTrace(reviewNo: string): Promise<ReviewTrace> {
  const query = new URLSearchParams({ review_no: reviewNo })
  const response = await request(`/api/feature/review-trace?${query}`)
  if (!response.ok) throw new Error('复核链路读取失败')
  return await response.json()
}
