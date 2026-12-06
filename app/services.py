"""领域逻辑：稿件校验、循环等待检测、改版失效、就绪受理与发令。"""
from __future__ import annotations

from collections import deque
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Cue, Draft, FiringRecord, ReadyReport
from app.schemas import PositionIn


class DomainError(Exception):
    """业务规则违例，由路由层映射为 4xx JSON。"""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


# ---------- 稿件结构校验 ----------

def normalize(positions: list[PositionIn]) -> list[dict]:
    """转成可入库的 dict 列表，并做结构校验（重名、悬空引用、自等待、循环）。"""
    names: list[str] = []
    seen: set[str] = set()
    for p in positions:
        if p.position in seen:
            raise DomainError(f"岗位 {p.position} 在同一版稿件中重复出现")
        seen.add(p.position)
        names.append(p.position)

    name_set = set(names)
    requires_map: dict[str, list[str]] = {}
    for p in positions:
        reqs: list[str] = []
        for r in p.requires:
            if r not in name_set:
                raise DomainError(f"岗位 {p.position} 等待的岗位 {r} 不在本版稿件中")
            if r == p.position:
                raise DomainError(f"岗位 {p.position} 不能等待自身")
            if r not in reqs:
                reqs.append(r)
        requires_map[p.position] = reqs

    cycle = _find_cycle(names, requires_map)
    if cycle is not None:
        raise DomainError("存在循环等待，已退回：" + " -> ".join(cycle + [cycle[0]]))

    return [
        {"position": p.position, "command": p.command, "requires": requires_map[p.position]}
        for p in positions
    ]


def _find_cycle(names: list[str], requires: dict[str, list[str]]) -> list[str] | None:
    """DFS 三色标记，返回环上的岗位序列；无环返回 None。"""
    WHITE, GRAY, BLACK = 0, 1, 2
    color = {n: WHITE for n in names}
    stack: list[str] = []

    def dfs(node: str) -> list[str] | None:
        color[node] = GRAY
        stack.append(node)
        for nxt in requires[node]:
            if color[nxt] == GRAY:
                idx = stack.index(nxt)
                return stack[idx:]
            if color[nxt] == WHITE:
                found = dfs(nxt)
                if found is not None:
                    return found
        stack.pop()
        color[node] = BLACK
        return None

    for n in names:
        if color[n] == WHITE:
            found = dfs(n)
            if found is not None:
                return found
    return None


# ---------- 取数辅助 ----------

def get_cue(session: Session, cue_id: int) -> Cue:
    cue = session.get(Cue, cue_id)
    if cue is None:
        raise DomainError(f"提示 {cue_id} 不存在", 404)
    return cue


def current_draft(session: Session, cue: Cue) -> Draft:
    draft = session.scalar(
        select(Draft).where(Draft.cue_id == cue.id, Draft.version == cue.current_version)
    )
    if draft is None:  # 理论不可达，防御性处理
        raise DomainError("现行稿缺失，数据异常", 500)
    return draft


def ready_map(session: Session, cue_id: int) -> dict[str, ReadyReport]:
    rows = session.scalars(select(ReadyReport).where(ReadyReport.cue_id == cue_id)).all()
    return {r.position: r for r in rows}


# ---------- 状态视图 ----------

def build_state(session: Session, cue: Cue) -> dict:
    """汇总现行稿下各岗位的就绪/等待情况。"""
    draft = current_draft(session, cue)
    reports = ready_map(session, cue.id)
    positions_out = []
    all_ready = True

    for item in draft.positions:
        pos = item["position"]
        reqs = list(item["requires"])
        report = reports.get(pos)
        is_ready = bool(report and report.ready_version == cue.current_version)
        if not is_ready:
            all_ready = False
        missing = [
            r for r in reqs
            if not (reports.get(r) is not None
                    and reports[r].ready_version == cue.current_version)
        ]
        # 报就绪受理条件：稿号现行 + 前置岗位均已按现行稿就绪
        accepted = (not is_ready) and not missing
        positions_out.append({
            "position": pos,
            "command": item["command"],
            "requires": reqs,
            "ready": is_ready,
            "ready_version": report.ready_version if report else None,
            "missing_requires": missing,
            "accepted": accepted,
        })

    return {
        "cue_id": cue.id,
        "title": cue.title,
        "current_version": cue.current_version,
        "fired": cue.fired,
        "all_ready": all_ready,
        "positions": positions_out,
    }


# ---------- 改版失效集 ----------

def compute_invalidated(
    old_positions: list[dict], new_positions: list[dict]
) -> tuple[list[str], list[str], list[str]]:
    """计算改版后须重报、保留就绪与被删除的岗位。

    规则：
    - 口令变化或等待关系变化的岗位必须重报；
    - 新版中直接或间接等待这些岗位的岗位，一并重报；
    - 新增岗位无旧就绪可言，同样进入须重报集合；
    - 其余岗位保留旧版就绪状态（也允许自行重报）。
    """
    old_by = {p["position"]: p for p in old_positions}
    new_by = {p["position"]: p for p in new_positions}

    old_names = set(old_by)
    new_names = set(new_by)
    removed = sorted(old_names - new_names)

    changed: set[str] = set()
    for name, p in new_by.items():
        old = old_by.get(name)
        if old is None:  # 新增岗位
            changed.add(name)
        elif old["command"] != p["command"] or list(old["requires"]) != list(p["requires"]):
            changed.add(name)

    # 反向邻接：谁直接等待我
    dependents: dict[str, list[str]] = {n: [] for n in new_names}
    for name, p in new_by.items():
        for req in p["requires"]:
            dependents[req].append(name)

    invalidated: set[str] = set(changed)
    queue = deque(changed)
    while queue:
        node = queue.popleft()
        for dep in dependents.get(node, []):
            if dep not in invalidated:
                invalidated.add(dep)
                queue.append(dep)

    carried = sorted(new_names - invalidated)
    return sorted(invalidated), carried, removed


# ---------- 写操作 ----------

def create_cue(session: Session, title: str, positions: list[PositionIn]) -> Cue:
    normalized = normalize(positions)
    cue = Cue(title=title.strip(), current_version=1)
    session.add(cue)
    session.flush()
    session.add(Draft(cue_id=cue.id, version=1, positions=normalized, note="初稿"))
    session.flush()
    return cue


def revise_cue(
    session: Session, cue: Cue, positions: list[PositionIn], note: str | None
) -> dict:
    if cue.fired:
        raise DomainError("提示已发令，留档封档，不能再改稿", 409)

    old_draft = current_draft(session, cue)
    normalized = normalize(positions)  # 含循环等待校验，失败则整体退回、不留新版
    invalidated, carried, removed = compute_invalidated(old_draft.positions, normalized)

    new_version = cue.current_version + 1
    session.add(Draft(
        cue_id=cue.id, version=new_version, positions=normalized, note=note
    ))
    cue.current_version = new_version

    reports = ready_map(session, cue.id)
    new_names = {p["position"] for p in normalized}
    # 被删除岗位与失效岗位的旧回报一律清除：旧稿回报不能算进新版，
    # 失效岗位须凭新稿号重新报就绪。
    for pos, report in list(reports.items()):
        if pos not in new_names or pos in invalidated:
            session.delete(report)
    # 未受影响的岗位保留就绪，直接登记到现行稿号（也允许其自行重报）。
    for pos in carried:
        report = reports.get(pos)
        if report is not None:
            report.ready_version = new_version
            report.reported_at = datetime.now(timezone.utc)

    session.flush()
    return {
        "cue_id": cue.id,
        "version": new_version,
        "invalidated": invalidated,
        "carried": carried,
        "removed": removed,
    }


def report_ready(session: Session, cue: Cue, position: str, version: int) -> ReadyReport:
    if cue.fired:
        raise DomainError("提示已发令，不再受理就绪回报", 409)
    draft = current_draft(session, cue)
    names = {p["position"] for p in draft.positions}
    if position not in names:
        raise DomainError(f"岗位 {position} 不在现行稿（v{cue.current_version}）中")
    if version != cue.current_version:
        raise DomainError(
            f"稿号 {version} 不是现行稿（现行 v{cue.current_version}），旧稿回报不能算进新版",
            409,
        )

    # 前置岗位须已按现行稿就绪才受理
    item = next(p for p in draft.positions if p["position"] == position)
    reports = ready_map(session, cue.id)
    missing = [
        r for r in item["requires"]
        if not (reports.get(r) is not None
                and reports[r].ready_version == cue.current_version)
    ]
    if missing:
        raise DomainError(
            f"前置岗位未齐备，{position} 的就绪回报暂不受理；尚在等待：{', '.join(missing)}",
            409,
        )

    report = reports.get(position)
    if report is None:
        report = ReadyReport(
            cue_id=cue.id, position=position, ready_version=version
        )
        session.add(report)
    else:
        report.ready_version = version
        report.reported_at = datetime.now(timezone.utc)
    session.flush()
    return report


def fire_cue(session: Session, cue: Cue, version: int) -> FiringRecord:
    if cue.fired:
        raise DomainError("每条提示只发一次，该提示已发令并留档", 409)
    if version != cue.current_version:
        raise DomainError(
            f"稿号 {version} 不是现行稿（现行 v{cue.current_version}），拒绝发令", 409
        )
    state = build_state(session, cue)
    if not state["all_ready"]:
        pending = [p["position"] for p in state["positions"] if not p["ready"]]
        raise DomainError(
            "现行稿尚未全员就绪，不能发令；未就绪岗位：" + ", ".join(pending), 409
        )

    draft = current_draft(session, cue)
    record = FiringRecord(
        cue_id=cue.id, version=version, snapshot=[dict(p) for p in draft.positions]
    )
    session.add(record)
    cue.fired = True
    session.flush()
    return record


def wait_overview(session: Session, cue: Cue) -> dict:
    """舞监视图：各岗位在等谁（直接 + 传递）。"""
    draft = current_draft(session, cue)
    reports = ready_map(session, cue.id)

    def is_ready(pos: str) -> bool:
        r = reports.get(pos)
        return r is not None and r.ready_version == cue.current_version

    # 传递闭包
    closure: dict[str, set[str]] = {}
    for item in draft.positions:
        seen: set[str] = set()
        queue = deque(item["requires"])
        while queue:
            node = queue.popleft()
            if node in seen:
                continue
            seen.add(node)
            nxt = next((p for p in draft.positions if p["position"] == node), None)
            if nxt:
                queue.extend(nxt["requires"])
        closure[item["position"]] = seen

    rows = []
    for item in draft.positions:
        pos = item["position"]
        direct_unready = [r for r in item["requires"] if not is_ready(r)]
        transitive = sorted(
            n for n in closure[pos] - set(item["requires"]) if not is_ready(n)
        )
        rows.append({
            "position": pos,
            "waiting_for": direct_unready,
            "transitive_unready": transitive,
            "ready": is_ready(pos),
        })
    return {"cue_id": cue.id, "current_version": cue.current_version, "rows": rows}
