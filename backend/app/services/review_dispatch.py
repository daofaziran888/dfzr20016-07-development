"""复核派工凭据领域服务。

低置信度转人工的复核由本模块统一派工与领取，负责坐席权限和席位额度：

- 主管（派工）可针对已受理的人工复核登记凭据，并可安排交班重新分派；
- 在线坐席只能在本人绑定的技能组内领取，已确认在线且有空闲席位才占额；
- 同一张已受理复核最多保留一份生效凭据，重复领取让当事人继续原单；
- 组内其他坐席对已分派记录只读，越权领取或提交均不占额；
- 复核办完后只释放本次实际占用的一个席位，结论仍可从咨询/复核记录查回。
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.services.base import BaseModuleService
from app.store import store

# 凭据生效状态：同一张复核在这两个状态下视为已被占用，不允许第二份生效凭据。
ACTIVE_STATUSES = ("待领取", "办理中")


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")


class ReviewDispatchService(BaseModuleService):
    MODULE = "review_dispatch"
    ENTITY = "复核派工凭据"
    OPERATION_TERM = "领取凭据"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "复核编号", "技能组", "来源坐席", "领取坐席", "凭据状态",
        "派工时间", "领取时间", "失效时间", "登记编号", "负责人", "生效版本", "备注说明",
    ]
    REQUIRED_FIELDS = ["复核编号", "技能组"]
    STATUS_ORDER = ["待领取", "办理中", "已完成", "已失效"]
    ACTION_RULES = {
        "领取凭据": "办理中",
        "安排交班": "待领取",
        "完成办理": "已完成",
        "撤回凭据": "已失效",
    }
    NEGATIVE_ACTIONS = ["撤回凭据"]

    # ---------- 查询辅助 ----------

    def _agent_by_name(self, name: str) -> dict[str, Any] | None:
        return next(
            (row for row in store.rows("agent") if row.get("坐席姓名") == name),
            None,
        )

    def _is_confirmed_online(self, agent: dict[str, Any]) -> bool:
        """领取只开放给拥有对应技能的已确认在线坐席。"""
        return agent.get("status") == "已确认" and agent.get("在线状态") == "在线"

    def _service_limit(self, agent: dict[str, Any]) -> int:
        try:
            return max(0, int(str(agent.get("服务上限") or 20)))
        except (ValueError, TypeError):
            return 20

    def _active_for_agent(self, agent_name: str) -> list[dict[str, Any]]:
        """坐席当前实际占用席位的生效凭据（待领取/办理中且已分派给本人）。"""
        return [
            row for row in store.rows(self.MODULE)
            if row.get("凭据状态") in ACTIVE_STATUSES
            and row.get("领取坐席") == agent_name
        ]

    def active_credential_for_review(self, review_no: str) -> dict[str, Any] | None:
        """返回某张复核当前生效（待领取/办理中）的唯一凭据。"""
        return next(
            (
                row for row in store.rows(self.MODULE)
                if row.get("复核编号") == review_no and row.get("凭据状态") in ACTIVE_STATUSES
            ),
            None,
        )

    def get_agent_quota(self) -> list[dict[str, Any]]:
        """坐席管理核实实际被占额度：上限、实际占用与剩余可用名额。"""
        quota: list[dict[str, Any]] = []
        for agent in store.rows("agent"):
            name = agent.get("坐席姓名", "")
            limit = self._service_limit(agent)
            occupied = len(self._active_for_agent(name))
            quota.append({
                "坐席姓名": name,
                "技能组": agent.get("技能组", ""),
                "在线状态": agent.get("在线状态", ""),
                "坐席状态": agent.get("status", ""),
                "服务上限": limit,
                "实际占用": occupied,
                "可用名额": max(0, limit - occupied),
            })
        return quota

    def get_review_trace(self, review_no: str) -> dict[str, Any]:
        """用复核派工凭据按复核号追踪受理、交班与领取的完整链路。"""
        credentials = [
            row for row in store.rows(self.MODULE)
            if row.get("复核编号") == review_no
        ]
        review = next(
            (row for row in store.rows("human_review") if row.get("登记编号") == review_no),
            None,
        )
        effective = next(
            (row for row in credentials if row.get("凭据状态") in ACTIVE_STATUSES),
            None,
        )
        latest = max(credentials, key=lambda row: int(row.get("id", 0)), default=None)
        return {
            "复核编号": review_no,
            "复核记录": review,
            # 生效凭据：当前仍占席的唯一凭据（待领取/办理中），办完或撤回后为 None。
            "生效凭据": effective,
            # 最近凭据：链路中最新一张，便于在无生效凭据时查看终态。
            "最近凭据": latest,
            "凭据链路": credentials,
        }

    # ---------- 登记 ----------

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        with store.edit(self.MODULE):
            return self._create_entry(values)

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        missing = [
            field for field in self.REQUIRED_FIELDS
            if not str(values.get(field) or "").strip()
        ]
        if missing:
            return None, missing

        review_no = str(values.get("复核编号", "")).strip()
        skill_group = str(values.get("技能组", "")).strip()

        review = next(
            (row for row in store.rows("human_review") if row.get("登记编号") == review_no),
            None,
        )
        if review is None:
            return None, [f"复核编号 {review_no} 不存在，无法派工"]

        # 同一张已受理复核最多一份生效凭据，重复派工不另占席位。
        if self.active_credential_for_review(review_no) is not None:
            return None, [f"复核 {review_no} 已存在生效派工凭据，请勿重复派工"]

        rows = store.rows(self.MODULE)
        entry = {"id": max((int(row.get("id", 0)) for row in rows), default=0) + 1}
        entry.update({field: values.get(field) for field in self.LIST_FIELDS})
        entry["复核编号"] = review_no
        entry["技能组"] = skill_group
        entry["来源坐席"] = entry.get("来源坐席") or review.get("复核人") or review.get("负责人") or ""
        entry["领取坐席"] = ""
        entry["凭据状态"] = "待领取"
        entry["派工时间"] = _now()
        entry["领取时间"] = ""
        entry["失效时间"] = ""
        entry["登记编号"] = entry.get("登记编号") or f"DISP-{entry['id']:04d}"
        entry["备注说明"] = entry.get("备注说明") or f"主管派工，来源复核 {review_no}"
        entry["status"] = "待领取"
        entry["pending"] = True
        entry["abnormal"] = False
        rows.append(entry)
        return entry, []

    # ---------- 动作 ----------

    def run_action(
        self, entry_id: int, action: str, actor: str = ""
    ) -> tuple[dict[str, Any] | None, str]:
        actor = str(actor or "").strip()
        with store.edit(self.MODULE):
            return self._run_action(entry_id, action, actor)

    def _run_action(
        self, entry_id: int, action: str, actor: str = ""
    ) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在"
        if action not in self.ACTION_RULES:
            return None, f"动作「{action}」不在可执行范围内"

        if action == "领取凭据":
            return self._claim(entry, actor)
        if action == "安排交班":
            return self._handover(entry, actor)
        if action == "完成办理":
            return self._complete(entry, actor)
        if action == "撤回凭据":
            return self._revoke(entry, actor)
        return None, f"动作「{action}」不在可执行范围内"

    def _claim(
        self, entry: dict[str, Any], actor: str
    ) -> tuple[dict[str, Any] | None, str]:
        if not actor:
            return None, "领取凭据需提供领取坐席姓名"
        agent = self._agent_by_name(actor)
        if agent is None:
            return None, f"坐席「{actor}」不存在，无法领取"
        if not self._is_confirmed_online(agent):
            return None, f"坐席「{actor}」不是已确认在线坐席，领取不生效且不占额"

        # 一张复核最多一份生效凭据：已被领取时让当事人继续原单，他人请求只读拒绝。
        existing = self.active_credential_for_review(entry["复核编号"])
        if existing is not None and existing["id"] != entry["id"]:
            holder = existing.get("领取坐席") or "待领取"
            return None, f"复核 {entry['复核编号']} 已由凭据 {existing['登记编号']}（{holder}）占用，本次领取不占额"

        if entry.get("凭据状态") == "办理中":
            holder = entry.get("领取坐席", "")
            if holder == actor:
                return entry, f"复核 {entry['复核编号']} 已由你领取，请继续原单办理"
            return None, f"复核 {entry['复核编号']} 已分派给坐席「{holder}」，你仅可只读查看，不能重复领取"
        if entry.get("凭据状态") != "待领取":
            return None, f"凭据状态为「{entry.get('凭据状态')}」，不可领取"

        # 技能范围校验：越权领取不占额。
        if agent.get("技能组") != entry.get("技能组"):
            return None, (
                f"坐席「{actor}」技能组为「{agent.get('技能组')}」，"
                f"与凭据技能组「{entry.get('技能组')}」不符，越权领取不占额"
            )

        # 席位额度校验：没有实际可用名额时不能占额。
        occupied = len(self._active_for_agent(actor))
        limit = self._service_limit(agent)
        if occupied >= limit:
            return None, (
                f"坐席「{actor}」实际占用 {occupied} 席已达服务上限 {limit}，"
                "请等待席位释放后再领取"
            )

        entry["领取坐席"] = actor
        entry["领取时间"] = _now()
        entry["凭据状态"] = "办理中"
        entry["status"] = "办理中"
        entry["pending"] = True
        entry["abnormal"] = False
        return entry, (
            f"领取成功：复核 {entry['复核编号']} 由坐席「{actor}」占用 1 个席位，"
            f"当前实际占用 {occupied + 1}/{limit}，可进入人工复核"
        )

    def _handover(
        self, entry: dict[str, Any], actor: str
    ) -> tuple[dict[str, Any] | None, str]:
        """主管交班：失效当前生效凭据并重新登记一张待领取凭据，不触碰已采用的修正。"""
        if entry.get("凭据状态") not in ACTIVE_STATUSES:
            return None, f"凭据状态为「{entry.get('凭据状态')}」，无法安排交班"

        rows = store.rows(self.MODULE)
        now = _now()
        previous_holder = entry.get("领取坐席", "")
        # 旧凭据失效并释放其席位，保留链路可追踪。
        entry["凭据状态"] = "已失效"
        entry["status"] = "已失效"
        entry["pending"] = False
        entry["失效时间"] = now
        entry["备注说明"] = (
            f"{entry.get('备注说明', '')} | 交班失效（原领取坐席：{previous_holder or '未领取'}，"
            f"操作人：{actor or '主管'}，时间：{now}）"
        ).strip(" |")

        new_id = max((int(row.get("id", 0)) for row in rows), default=0) + 1
        new_entry = {
            "id": new_id,
            "复核编号": entry.get("复核编号", ""),
            "技能组": entry.get("技能组", ""),
            "来源坐席": entry.get("来源坐席", ""),
            "领取坐席": "",
            "凭据状态": "待领取",
            "派工时间": now,
            "领取时间": "",
            "失效时间": "",
            "登记编号": f"DISP-{new_id:04d}",
            "负责人": actor or entry.get("负责人", "主管"),
            "生效版本": entry.get("生效版本", "v1.0"),
            "备注说明": (
                f"主管交班重新派工，来源复核 {entry.get('复核编号', '')}，"
                f"接替原凭据 {entry.get('登记编号', '')}"
            ),
            "status": "待领取",
            "pending": True,
            "abnormal": False,
        }
        rows.append(new_entry)
        return new_entry, (
            f"交班完成：原凭据 {entry['登记编号']} 已失效并释放席位，"
            f"新凭据 {new_entry['登记编号']} 待同技能组在线坐席领取；"
            "已采用的模型修正不随交班变更"
        )

    def _complete(
        self, entry: dict[str, Any] | None, actor: str
    ) -> tuple[dict[str, Any] | None, str]:
        if entry is None:
            return None, f"{self.ENTITY} 不存在"
        if entry.get("凭据状态") == "已完成":
            return entry, f"凭据 {entry['登记编号']} 已完成，席位已释放，无需重复办理"
        if entry.get("凭据状态") != "办理中":
            return None, f"凭据状态为「{entry.get('凭据状态')}」，未实际占额，不能完成办理"
        holder = entry.get("领取坐席", "")
        if actor and holder and actor != holder:
            return None, f"该凭据由坐席「{holder}」办理中，坐席「{actor}」无权提交，操作不占额"

        entry["凭据状态"] = "已完成"
        entry["status"] = "已完成"
        entry["pending"] = False
        entry["abnormal"] = False
        entry["失效时间"] = entry.get("失效时间") or _now()
        return entry, (
            f"复核 {entry['复核编号']} 办理完成，释放坐席「{holder}」本次实际占用的 1 个席位；"
            "复核结论仍可从咨询与人工复核记录查回"
        )

    def _revoke(
        self, entry: dict[str, Any], actor: str
    ) -> tuple[dict[str, Any] | None, str]:
        if entry.get("凭据状态") not in ACTIVE_STATUSES:
            return None, f"凭据状态为「{entry.get('凭据状态')}」，无需撤回"
        entry["凭据状态"] = "已失效"
        entry["status"] = "已失效"
        entry["pending"] = False
        entry["abnormal"] = True
        entry["失效时间"] = _now()
        entry["备注说明"] = (
            f"{entry.get('备注说明', '')} | 撤回凭据（操作人：{actor or '主管'}）"
        ).strip(" |")
        return entry, f"凭据 {entry['登记编号']} 已撤回失效，占用席位同步释放"

    def complete_by_review(self, review_no: str, actor: str) -> dict[str, Any] | None:
        """复核提交完成后联动收尾：把该复核的办理中凭据置为已完成，只释放一个席位。"""
        with store.edit(self.MODULE):
            entry = next(
                (
                    row for row in store.rows(self.MODULE)
                    if row.get("复核编号") == review_no and row.get("凭据状态") == "办理中"
                ),
                None,
            )
            if entry is None:
                return None
            self._complete(entry, actor)
            return entry
