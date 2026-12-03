"""人工复核领域服务：低置信度预测转人工判定，修正结果回流到分类反馈训练。

与复核派工凭据联动：
- 「受理复核」：受理低置信复核并登记一张待领取的派工凭据（受理但未完成可追踪）；
- 「提交复核」：仅持有生效凭据的领取坐席可提交，越权提交不占额；办完联动释放一个席位。
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.services.base import BaseModuleService
from app.store import store


class HumanReviewService(BaseModuleService):
    MODULE = "human_review"
    ENTITY = "复核记录"
    OPERATION_TERM = "提交复核"
    ACTION_HOLD = None
    LIST_FIELDS = ["原预测分类", "人工判定", "修正原因", "复核人", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["原预测分类", "人工判定", "修正原因"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"受理复核": "待确认", "提交复核": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def run_action(
        self, entry_id: int, action: str, actor: str = ""
    ) -> tuple[dict[str, Any] | None, str]:
        """重写 run_action，将本模块修改与跨模块反馈/派工分开。"""
        actor = str(actor or "").strip()
        credential_info: dict[str, Any] | None = None
        with store.edit(self.MODULE):
            entry, msg = self._run_action_core(entry_id, action, actor)
        if entry is None:
            return None, msg

        if action == "受理复核":
            credential_info = self._open_dispatch_credential(entry)
            if credential_info is not None:
                msg = f"{msg}；{credential_info['登记编号']} 已进入待领取队列"
        elif action == "提交复核":
            if entry.get("人工判定") != entry.get("原预测分类"):
                self._feedback_to_label_training(entry)
            credential_info = self._finish_dispatch_credential(entry, actor)
            if credential_info is not None:
                msg = f"{msg}；凭据 {credential_info['登记编号']} 已完成并释放 1 个席位"
        return entry, msg

    def _run_action(self, entry_id: int, action: str, actor: str = "") -> tuple[dict[str, Any] | None, str]:
        return self._run_action_core(entry_id, action, actor)

    def _run_action_core(
        self, entry_id: int, action: str, actor: str = ""
    ) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在"
        target = self.ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不在可执行范围内"

        if action == "受理复核":
            if entry.get("status") in ("已确认", "已撤回"):
                return None, f"复核 {entry.get('登记编号')} 当前状态为「{entry.get('status')}」，无需重复受理"
            entry["status"] = "待确认"
            entry["pending"] = True
            entry["abnormal"] = entry.get("abnormal", False)
            return entry, f"{self.ENTITY}已受理（{entry.get('登记编号')}）"

        if action == "提交复核":
            blocked = self._check_submit_permission(entry, actor)
            if blocked is not None:
                return None, blocked
            if entry.get("人工判定") != entry.get("原预测分类"):
                entry["abnormal"] = True
            else:
                entry["abnormal"] = False
            entry["复核人"] = actor or entry.get("复核人") or entry.get("负责人", "系统")
            entry["status"] = "已确认"
            entry["pending"] = False
            return entry, f"{self.ENTITY}已{action}"

        entry["status"] = target
        entry["pending"] = target not in ("已确认", self.STATUS_ORDER[-1])
        entry["abnormal"] = action in self.NEGATIVE_ACTIONS
        return entry, f"{self.ENTITY}已{action}"

    # ---------- 派工凭据联动 ----------

    def _check_submit_permission(
        self, entry: dict[str, Any], actor: str
    ) -> str | None:
        """提交复核前校验派工凭据：只有生效凭据的领取坐席能办理，越权提交不占额。

        无 actor 的历史调用沿用原流程（工作台未携带办理人时不强制凭据）；
        一旦标明办理人，就必须是生效凭据的领取坐席才可提交。
        """
        from app.services.review_dispatch import ReviewDispatchService

        if not actor:
            return None
        review_no = entry.get("登记编号", "")
        credential = ReviewDispatchService().active_credential_for_review(review_no)
        if credential is None:
            return None
        holder = credential.get("领取坐席", "")
        if credential.get("凭据状态") != "办理中" or not holder:
            return (
                f"复核 {review_no} 凭据 {credential.get('登记编号')} 尚待领取，"
                "请先由具备对应技能的在线坐席领取后再提交"
            )
        if actor != holder:
            return (
                f"复核 {review_no} 已分派给坐席「{holder}」，坐席「{actor}」只读且无权提交，"
                "越权提交不占额"
            )
        return None

    def _resolve_skill_group(self, entry: dict[str, Any]) -> str:
        """根据复核负责人/复核人绑定的坐席技能组确定派工技能范围。"""
        from app.services.review_dispatch import ReviewDispatchService

        dispatch = ReviewDispatchService()
        for name in (entry.get("复核人"), entry.get("负责人")):
            if name:
                agent = dispatch._agent_by_name(str(name))
                if agent is not None and agent.get("技能组"):
                    return str(agent["技能组"])
        return ""

    def _open_dispatch_credential(self, review: dict[str, Any]) -> dict[str, Any] | None:
        """受理后登记一张待领取派工凭据；已存在生效凭据时不重复占额。

        create_entry 自带独立写事务，按跨模块写在 edit 上下文外执行的约定调用。
        """
        from app.services.review_dispatch import ReviewDispatchService

        dispatch = ReviewDispatchService()
        review_no = str(review.get("登记编号", ""))
        existing = dispatch.active_credential_for_review(review_no)
        if existing is not None:
            return existing
        skill_group = self._resolve_skill_group(review)
        if not skill_group:
            return None
        credential, missing = dispatch.create_entry({
            "复核编号": review_no,
            "技能组": skill_group,
            "来源坐席": review.get("复核人") or review.get("负责人", ""),
            "负责人": review.get("负责人", "主管"),
            "生效版本": review.get("生效版本", "v1.0"),
            "备注说明": f"受理低置信复核自动派工，来源复核 {review_no}",
        })
        return credential if not missing else None

    def _finish_dispatch_credential(
        self, review: dict[str, Any], actor: str
    ) -> dict[str, Any] | None:
        """复核办完后联动凭据收尾，只释放本次实际占用的一个席位。"""
        from app.services.review_dispatch import ReviewDispatchService

        review_no = str(review.get("登记编号", ""))
        dispatch = ReviewDispatchService()
        if dispatch.active_credential_for_review(review_no) is None:
            return None
        return dispatch.complete_by_review(review_no, actor)

    def _feedback_to_label_training(self, review: dict[str, Any]) -> None:
        """复核修正结果回流到标注工具（在 edit 上下文外）。"""
        with store.edit("label_tool"):
            label_rows = store.rows("label_tool")
            label_id = max((int(row.get("id", 0)) for row in label_rows), default=0) + 1
            now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
            label_rows.append({
                "id": label_id,
                "原始文本": review.get("修正原因", ""),
                "标注类别": review.get("人工判定", ""),
                "标注人员": review.get("复核人", "系统反馈"),
                "标注日期": now,
                "登记编号": f"LABE-{label_id:04d}",
                "负责人": review.get("负责人", ""),
                "生效版本": review.get("生效版本", "v1.0"),
                "备注说明": f"来源：复核修正 HUMA-{review['id']:04d}",
                "status": "草稿",
                "pending": True,
                "abnormal": False,
            })
