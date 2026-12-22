from typing import Optional
from sqlalchemy.orm import Session
from sqlalchemy import select, func, delete, update, or_
from .schema import Actions, ActionsActionType, BonusGrants, CompositeActions, Logs


def get_actions(session: Session):
    statement = select(Actions)
    actions = session.scalars(statement).all()
    session.flush()
    return actions


def get_composite_pairs(session: Session) -> list[tuple[Actions, Actions]]:
    """The points tiers from ``composite_actions``, ordered by ``order``."""
    pairs = session.scalars(
        select(CompositeActions).order_by(
            CompositeActions.order, CompositeActions.department_action_id, CompositeActions.member_action_id
        )
    ).all()
    if not pairs:
        return []
    needed_ids = {pair.department_action_id for pair in pairs} | {pair.member_action_id for pair in pairs}
    actions = {action.id: action for action in session.scalars(select(Actions).where(Actions.id.in_(needed_ids))).all()}
    return [
        (actions[pair.department_action_id], actions[pair.member_action_id])
        for pair in pairs
        if pair.department_action_id in actions and pair.member_action_id in actions
    ]


def is_action_in_composite_pair(session: Session, action_id: int) -> bool:
    stmt = (
        select(CompositeActions.department_action_id)
        .where(or_(CompositeActions.department_action_id == action_id, CompositeActions.member_action_id == action_id))
        .limit(1)
    )
    return session.scalar(stmt) is not None


def get_action_by_id(session: Session, action_id: int):
    statement = select(Actions).where(Actions.id == action_id)
    action = session.scalars(statement).first()
    session.flush()
    return action


def create_action(session: Session, name: str, points: int, type: str, is_attendable: bool = False):
    max_order_stmt = select(func.max(Actions.order))
    max_order = session.scalar(max_order_stmt) or -1

    is_hidden = type == "bonus"

    new_action = Actions(
        action_name=name,
        points=points,
        action_type=type,
        ar_action_name=name,
        order=max_order + 1,
        is_hidden=is_hidden,
        is_attendable=is_attendable,
    )
    session.add(new_action)
    session.flush()
    return new_action


def get_bonus_action(session: Session):
    statement = select(Actions).where(Actions.action_name == "Bonus")
    action = session.scalars(statement).first()
    if not action:
        new_action = create_action(session, "Bonus", 0, "bonus")
        session.flush()
        return new_action
    session.flush()
    return action


def get_discount_action(session: Session):
    statement = select(Actions).where(Actions.action_name == "Discount")
    action = session.scalars(statement).first()
    if not action:
        new_action = create_action(session, "Discount", 0, "bonus")
        session.flush()
        return new_action
    session.flush()
    return action


def get_all_actions(session: Session):
    statement = select(Actions).order_by(Actions.order)
    actions = session.scalars(statement).all()
    session.flush()
    return actions


def get_action_usage_counts(session: Session) -> dict[int, int]:
    log_counts = session.execute(select(Logs.action_id, func.count(Logs.id)).group_by(Logs.action_id)).all()
    counts: dict[int, int] = {int(row[0]): int(row[1]) for row in log_counts}
    bonus_counts = session.execute(
        select(BonusGrants.source_action_id, func.count(BonusGrants.id))
        .where(BonusGrants.source_action_id.is_not(None))
        .group_by(BonusGrants.source_action_id)
    ).all()
    for action_id, cnt in bonus_counts:
        counts[int(action_id)] = counts.get(int(action_id), 0) + int(cnt)
    return counts


def update_action(
    session: Session,
    action_id: int,
    action_name: Optional[str] = None,
    points: Optional[int] = None,
    action_type: Optional[str] = None,
    ar_action_name: Optional[str] = None,
    is_hidden: Optional[bool] = None,
    is_attendable: Optional[bool] = None,
):
    statement = select(Actions).where(Actions.id == action_id)
    action = session.scalars(statement).first()
    if not action:
        return None
    if action_name is not None:
        action.action_name = action_name
    if points is not None:
        action.points = points
    if action_type is not None:
        action.action_type = ActionsActionType(action_type)
    if ar_action_name is not None:
        action.ar_action_name = ar_action_name
    if is_hidden is not None:
        action.is_hidden = is_hidden
    if is_attendable is not None:
        action.is_attendable = is_attendable
    session.flush()
    return action


def update_actions_order(session: Session, action_orders: list[dict]):
    for item in action_orders:
        statement = select(Actions).where(Actions.id == item["id"])
        action = session.scalars(statement).first()
        if action:
            action.order = item["order"]
    session.flush()


def get_action_usage_count(session: Session, action_id: int) -> int:
    log_count = session.scalar(select(func.count(Logs.id)).where(Logs.action_id == action_id)) or 0
    bonus_count = (
        session.scalar(select(func.count(BonusGrants.id)).where(BonusGrants.source_action_id == action_id)) or 0
    )
    return int(log_count) + int(bonus_count)


def update_logs_action(session: Session, old_action_id: int, new_action_id: int):
    statement = update(Logs).where(Logs.action_id == old_action_id).values(action_id=new_action_id)
    session.execute(statement)
    session.execute(
        update(BonusGrants).where(BonusGrants.source_action_id == old_action_id).values(source_action_id=new_action_id)
    )
    session.flush()


def delete_action_by_id(session: Session, action_id: int):
    statement = delete(Actions).where(Actions.id == action_id)
    session.execute(statement)
    session.flush()
