"""Owner-reviewed managed agent spending controls for Studio operations."""
from . import budget


def _usd(value):
    if value is None:
        return None
    return format(value, "f").rstrip("0").rstrip(".") or "0"


def _status(current):
    return dict(limit=_usd(current.limit), agent_limit=_usd(current.agent_limit),
                spent=_usd(current.spent), reserved=_usd(current.reserved),
                active=current.active, unknown=current.unknown)


def status(mission):
    return _status(budget.status(mission._owner))


def _amount(value):
    if not isinstance(value, str):
        raise ValueError("Enter a USD limit or an empty string for unlimited.")
    return None if value == "" else value


def plan(mission, limit, agent_limit):
    token, current, proposed, proposed_agent = budget.plan_limits(
        mission._owner, _amount(limit), _amount(agent_limit))
    return dict(token=token, current=_status(current), limit=_usd(proposed),
                agent_limit=_usd(proposed_agent))


def configure(mission, limit, agent_limit, reviewed):
    return _status(budget.configure_limits(mission._owner, _amount(limit), _amount(agent_limit), reviewed))


def price_review(mission, provider, model, **rates):
    from . import studio_ops, usage
    usage._price_values(provider, model, rates)
    if set(rates) != set(usage.PRICE_CATEGORIES[provider]):
        raise ValueError("Set all applicable token prices for this provider")
    previous = usage.load_prices(mission).get((provider, model), {})
    current = {key: str(value) for key, value in previous.items()}
    plan = dict(provider=provider, model=model, current=current, rates=rates)
    return dict(plan, token=studio_ops._digest([mission._owner.tasks.name, plan]))
