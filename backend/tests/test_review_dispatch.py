"""复核派工凭据：领取权限、唯一凭据、交班追踪、席位额度与越权拦截的端到端场景。

叙事主线：
售后甲提交低置信复核 H21 并收到「已受理」提示 -> 主管安排交班 ->
售后乙在技能范围内领取 H21 -> 乙进入人工复核并提交 -> 只释放实际占用的一个席位。
"""
import os
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


@pytest.fixture(autouse=True)
def isolated_store():
    with tempfile.NamedTemporaryFile(suffix=".sqlite3", delete=False) as tf:
        db_path = tf.name
    os.environ["WORKBENCH_DB"] = db_path
    for mod in [k for k in list(sys.modules) if k.startswith("app")]:
        del sys.modules[mod]
    yield
    for path in (db_path, os.path.join(os.path.dirname(db_path), "triage.sqlite3")):
        try:
            os.unlink(path)
        except OSError:
            pass


def _seed(module: str, **fields):
    from app.store import store
    with store.edit(module):
        rows = store.rows(module)
        nid = max((int(r.get("id", 0)) for r in rows), default=0) + 1
        entry = {"id": nid, "pending": False, "abnormal": False}
        entry.update(fields)
        rows.append(entry)
    return nid


def _make_agents(limit_b: int = 20):
    """搭建售后甲/乙、技术支持丙、离线丁与跨技能戊。"""
    _seed("agent", 坐席姓名="售后甲", 技能组="售后服务", 在线状态="在线", 服务上限="20",
          登记编号="AGEN-A", status="已确认", 负责人="主管", 生效版本="v1", 备注说明="")
    _seed("agent", 坐席姓名="售后乙", 技能组="售后服务", 在线状态="在线", 服务上限=str(limit_b),
          登记编号="AGEN-B", status="已确认", 负责人="主管", 生效版本="v1", 备注说明="")
    _seed("agent", 坐席姓名="技术支持丙", 技能组="技术支持", 在线状态="在线", 服务上限="20",
          登记编号="AGEN-C", status="已确认", 负责人="主管", 生效版本="v1", 备注说明="")
    _seed("agent", 坐席姓名="离线丁", 技能组="售后服务", 在线状态="离线", 服务上限="20",
          登记编号="AGEN-D", status="已确认", 负责人="主管", 生效版本="v1", 备注说明="")
    _seed("agent", 坐席姓名="草稿戊", 技能组="售后服务", 在线状态="在线", 服务上限="20",
          登记编号="AGEN-E", status="草稿", 负责人="主管", 生效版本="v1", 备注说明="")


def _make_review(review_no="HUMA-0021", owner="售后甲"):
    return _seed("human_review", 原预测分类="支付退款", 人工判定="", 修正原因="低置信度自动转复核",
                 复核人=owner, 登记编号=review_no, 负责人=owner, 生效版本="v1.0",
                 备注说明="低置信复核 H21", status="草稿", pending=True, abnormal=False)


class TestAcceptanceOpensCredential:

    def test_accept_low_confidence_review_opens_pending_credential(self):
        from app.services.human_review import HumanReviewService
        from app.services.review_dispatch import ReviewDispatchService
        _make_agents()
        rid = _make_review()
        review_svc = HumanReviewService()

        entry, msg = review_svc.run_action(rid, "受理复核", actor="售后甲")
        assert entry is not None
        assert entry["status"] == "待确认"
        assert "已受理" in msg

        credential = ReviewDispatchService().active_credential_for_review("HUMA-0021")
        assert credential is not None
        assert credential["凭据状态"] == "待领取"
        assert credential["技能组"] == "售后服务"
        assert credential["领取坐席"] == ""

    def test_duplicate_acceptance_keeps_single_effective_credential(self):
        from app.services.human_review import HumanReviewService
        from app.services.review_dispatch import ReviewDispatchService
        _make_agents()
        rid = _make_review()
        svc = HumanReviewService()
        svc.run_action(rid, "受理复核", actor="售后甲")
        svc.run_action(rid, "受理复核", actor="售后甲")
        creds = [
            c for c in ReviewDispatchService().list_entries()[0]
            if c["复核编号"] == "HUMA-0021" and c["凭据状态"] in ("待领取", "办理中")
        ]
        assert len(creds) == 1


class TestClaimPermission:

    def _accepted(self):
        from app.services.human_review import HumanReviewService
        _make_agents()
        rid = _make_review()
        HumanReviewService().run_action(rid, "受理复核", actor="售后甲")
        from app.services.review_dispatch import ReviewDispatchService
        credential = ReviewDispatchService().active_credential_for_review("HUMA-0021")
        return credential["id"]

    def test_skill_match_online_agent_claims_and_occupies_one_seat(self):
        from app.services.review_dispatch import ReviewDispatchService
        svc = ReviewDispatchService()
        cid = self._accepted()

        entry, msg = svc.run_action(cid, "领取凭据", actor="售后乙")
        assert entry is not None
        assert entry["凭据状态"] == "办理中"
        assert entry["领取坐席"] == "售后乙"
        assert "占用 1 个席位" in msg

        quota = {q["坐席姓名"]: q for q in svc.get_agent_quota()}
        assert quota["售后乙"]["实际占用"] == 1
        assert quota["售后乙"]["可用名额"] == 19

    def test_cross_skill_claim_rejected_and_does_not_occupy_quota(self):
        from app.services.review_dispatch import ReviewDispatchService
        svc = ReviewDispatchService()
        cid = self._accepted()
        entry, msg = svc.run_action(cid, "领取凭据", actor="技术支持丙")
        assert entry is None
        assert "技能组" in msg
        quota = {q["坐席姓名"]: q for q in svc.get_agent_quota()}
        assert quota["技术支持丙"]["实际占用"] == 0

    def test_offline_or_unconfirmed_agent_cannot_claim(self):
        from app.services.review_dispatch import ReviewDispatchService
        svc = ReviewDispatchService()
        cid = self._accepted()
        for name in ("离线丁", "草稿戊"):
            entry, msg = svc.run_action(cid, "领取凭据", actor=name)
            assert entry is None
            assert "已确认在线" in msg
        assert svc.active_credential_for_review("HUMA-0021")["凭据状态"] == "待领取"

    def test_unknown_agent_rejected(self):
        from app.services.review_dispatch import ReviewDispatchService
        svc = ReviewDispatchService()
        cid = self._accepted()
        entry, msg = svc.run_action(cid, "领取凭据", actor="不存在的人")
        assert entry is None
        assert "不存在" in msg

    def test_second_claim_lets_holder_continue_original_order(self):
        from app.services.review_dispatch import ReviewDispatchService
        svc = ReviewDispatchService()
        cid = self._accepted()
        first, _ = svc.run_action(cid, "领取凭据", actor="售后乙")
        assert first is not None
        # 持有人重复领取：继续原单，不产生新凭据、不重复占额。
        again, msg = svc.run_action(cid, "领取凭据", actor="售后乙")
        assert again is not None
        assert "继续原单" in msg
        quota = {q["坐席姓名"]: q for q in svc.get_agent_quota()}
        assert quota["售后乙"]["实际占用"] == 1
        # 同组其他坐席只能只读，领取被拒且不占额。
        other, other_msg = svc.run_action(cid, "领取凭据", actor="售后甲")
        assert other is None
        assert "只读" in other_msg
        assert quota["售后甲"]["实际占用"] == 0

    def test_claim_without_available_seat_is_blocked(self):
        from app.services.review_dispatch import ReviewDispatchService
        _make_agents(limit_b=1)
        from app.services.human_review import HumanReviewService
        rid = _make_review()
        HumanReviewService().run_action(rid, "受理复核", actor="售后甲")
        svc = ReviewDispatchService()
        cid = svc.active_credential_for_review("HUMA-0021")["id"]
        first, _ = svc.run_action(cid, "领取凭据", actor="售后乙")
        assert first is not None
        # 第二张复核派给同一坐席，已无可用名额。
        rid2 = _make_review(review_no="HUMA-0022")
        HumanReviewService().run_action(rid2, "受理复核", actor="售后甲")
        cid2 = svc.active_credential_for_review("HUMA-0022")["id"]
        blocked, msg = svc.run_action(cid2, "领取凭据", actor="售后乙")
        assert blocked is None
        assert "服务上限" in msg


class TestHandover:

    def test_supervisor_handover_reassigns_without_touching_correction(self):
        from app.services.human_review import HumanReviewService
        from app.services.review_dispatch import ReviewDispatchService
        _make_agents()
        rid = _make_review()
        HumanReviewService().run_action(rid, "受理复核", actor="售后甲")
        svc = ReviewDispatchService()
        old = svc.active_credential_for_review("HUMA-0021")
        # 甲先领取，随后主管交班。
        svc.run_action(old["id"], "领取凭据", actor="售后甲")
        new_cred, msg = svc.run_action(old["id"], "安排交班", actor="值班主管")
        assert new_cred is not None
        assert new_cred["凭据状态"] == "待领取"
        assert new_cred["id"] != old["id"]
        assert "已采用的模型修正不随交班变更" in msg
        # 旧凭据失效、释放席位；同复核号仍只有一份生效凭据。
        old_refreshed = svc.get_entry(old["id"])
        assert old_refreshed["凭据状态"] == "已失效"
        assert svc.active_credential_for_review("HUMA-0021")["id"] == new_cred["id"]
        quota = {q["坐席姓名"]: q for q in svc.get_agent_quota()}
        assert quota["售后甲"]["实际占用"] == 0

        # 乙按复核号可追踪甲受理但未完成的链路。
        trace = svc.get_review_trace("HUMA-0021")
        assert trace["复核记录"] is not None
        assert trace["生效凭据"]["id"] == new_cred["id"]
        assert len(trace["凭据链路"]) == 2
        assert any(c["凭据状态"] == "已失效" for c in trace["凭据链路"])

    def test_yi_claims_after_handover_and_cannot_skip_pending_acceptance(self):
        from app.services.human_review import HumanReviewService
        from app.services.review_dispatch import ReviewDispatchService
        _make_agents()
        rid = _make_review()
        HumanReviewService().run_action(rid, "受理复核", actor="售后甲")
        svc = ReviewDispatchService()
        old_id = svc.active_credential_for_review("HUMA-0021")["id"]
        new_cred, _ = svc.run_action(old_id, "安排交班", actor="值班主管")

        entry, msg = svc.run_action(new_cred["id"], "领取凭据", actor="售后乙")
        assert entry is not None and entry["领取坐席"] == "售后乙"
        # 乙收到领取结果后，复核记录仍是甲受理的待确认状态，乙不能跳过它直接发布结论。
        from app.store import store
        review = next(r for r in store.rows("human_review") if r["登记编号"] == "HUMA-0021")
        assert review["status"] == "待确认"


class TestReviewSubmission:

    def _claimed_by_yi(self):
        from app.services.human_review import HumanReviewService
        from app.services.review_dispatch import ReviewDispatchService
        _make_agents()
        rid = _make_review()
        HumanReviewService().run_action(rid, "受理复核", actor="售后甲")
        svc = ReviewDispatchService()
        cid = svc.active_credential_for_review("HUMA-0021")["id"]
        svc.run_action(cid, "领取凭据", actor="售后乙")
        return rid, cid

    def test_only_holder_can_submit_and_one_seat_released(self):
        from app.services.human_review import HumanReviewService
        from app.services.review_dispatch import ReviewDispatchService
        from app.store import store
        rid, cid = self._claimed_by_yi()
        review_svc = HumanReviewService()
        dispatch = ReviewDispatchService()

        # 越权提交：甲不是该凭据持有人，拒绝且不占额、不改变状态。
        forbidden, fmsg = review_svc.run_action(rid, "提交复核", actor="售后甲")
        assert forbidden is None
        assert "无权提交" in fmsg
        assert store.find("human_review", rid)["status"] == "待确认"

        # 持有人乙补全人工判定后提交，获得有效确认。
        with store.edit("human_review"):
            store.find("human_review", rid)["人工判定"] = "账户登录"
        done, msg = review_svc.run_action(rid, "提交复核", actor="售后乙")
        assert done is not None and done["status"] == "已确认"
        assert "释放 1 个席位" in msg

        credential = dispatch.get_entry(cid)
        assert credential["凭据状态"] == "已完成"
        quota = {q["坐席姓名"]: q for q in dispatch.get_agent_quota()}
        assert quota["售后乙"]["实际占用"] == 0
        assert quota["售后乙"]["可用名额"] == 20

        # 复核结论仍可从咨询链路查回（复核记录保留人工判定与来源）。
        trace = dispatch.get_review_trace("HUMA-0021")
        assert trace["复核记录"]["人工判定"] == "账户登录"

    def test_submit_without_claim_is_blocked(self):
        from app.services.human_review import HumanReviewService
        _make_agents()
        rid = _make_review()
        HumanReviewService().run_action(rid, "受理复核", actor="售后甲")
        blocked, msg = HumanReviewService().run_action(rid, "提交复核", actor="售后乙")
        assert blocked is None
        assert "尚待领取" in msg

    def test_correction_feedback_still_flows_after_dispatch_completion(self):
        from app.services.human_review import HumanReviewService
        from app.store import store
        rid, _ = self._claimed_by_yi()
        with store.edit("human_review"):
            review = store.find("human_review", rid)
            review["人工判定"] = "账户登录"
        HumanReviewService().run_action(rid, "提交复核", actor="售后乙")
        labels = [
            r for r in store.rows("label_tool")
            if r.get("标注类别") == "账户登录"
            and f"HUMA-{rid:04d}" in str(r.get("备注说明", ""))
        ]
        assert labels and labels[0]["标注类别"] == "账户登录"

    def test_next_claim_uses_actual_available_quota(self):
        from app.services.human_review import HumanReviewService
        from app.services.review_dispatch import ReviewDispatchService
        rid, cid = self._claimed_by_yi()
        dispatch = ReviewDispatchService()
        # 乙办完释放席位后，下一笔领取应使用实际可用名额（重新可占 1 席）。
        rid2 = _make_review(review_no="HUMA-0022")
        HumanReviewService().run_action(rid2, "受理复核", actor="售后甲")
        cid2 = dispatch.active_credential_for_review("HUMA-0022")["id"]
        # 先完成第一笔。
        from app.store import store
        with store.edit("human_review"):
            review = store.find("human_review", rid)
            review["人工判定"] = "账户登录"
        HumanReviewService().run_action(rid, "提交复核", actor="售后乙")
        entry, _ = dispatch.run_action(cid2, "领取凭据", actor="售后乙")
        assert entry is not None and entry["凭据状态"] == "办理中"
        quota = {q["坐席姓名"]: q for q in dispatch.get_agent_quota()}
        assert quota["售后乙"]["实际占用"] == 1


class TestCredentialLifecycle:

    def test_revoke_releases_seat(self):
        from app.services.review_dispatch import ReviewDispatchService
        _make_agents()
        rid = _make_review()
        from app.services.human_review import HumanReviewService
        HumanReviewService().run_action(rid, "受理复核", actor="售后甲")
        svc = ReviewDispatchService()
        cid = svc.active_credential_for_review("HUMA-0021")["id"]
        svc.run_action(cid, "领取凭据", actor="售后乙")
        revoked, msg = svc.run_action(cid, "撤回凭据", actor="值班主管")
        assert revoked["凭据状态"] == "已失效"
        assert "释放" in msg
        assert {q["坐席姓名"]: q for q in svc.get_agent_quota()}["售后乙"]["实际占用"] == 0

    def test_complete_idempotent_when_already_done(self):
        from app.services.review_dispatch import ReviewDispatchService
        _make_agents()
        rid = _make_review()
        from app.services.human_review import HumanReviewService
        HumanReviewService().run_action(rid, "受理复核", actor="售后甲")
        svc = ReviewDispatchService()
        cid = svc.active_credential_for_review("HUMA-0021")["id"]
        svc.run_action(cid, "领取凭据", actor="售后乙")
        first, _ = svc.run_action(cid, "完成办理", actor="售后乙")
        again, msg = svc.run_action(cid, "完成办理", actor="售后乙")
        assert first["凭据状态"] == "已完成"
        assert "已完成" in msg
        # 席位只释放一次，不会变成负数。
        assert {q["坐席姓名"]: q for q in svc.get_agent_quota()}["售后乙"]["实际占用"] == 0

    def test_dispatch_requires_existing_review(self):
        from app.services.review_dispatch import ReviewDispatchService
        _make_agents()
        entry, missing = ReviewDispatchService().create_entry({
            "复核编号": "HUMA-9999", "技能组": "售后服务",
        })
        assert entry is None
        assert any("不存在" in m for m in missing)
