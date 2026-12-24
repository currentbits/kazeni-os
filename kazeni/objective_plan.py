"""Review and launch a bounded, unattended fleet for an owner-written objective."""
from . import agent, ci, fleet, remote_models, vault


_DEFAULT_ASSIGNMENTS = (
    "Implement the objective. Own the implementation files and keep changes focused on the goal.",
    "Verify the objective against the checkout and own any needed regression tests. "
    "Report the checks and gaps without changing implementation files.",
)
_LEAD_TASK = (
    "Review the combined changes against the objective, resolve integration gaps, "
    "run relevant checks, and finish with the patch and a summary."
)


def _text(value, label, limit, *, byte_limit=False):
    message = f"Enter {label} of up to {limit} {'bytes' if byte_limit else 'characters'}."
    if not isinstance(value, str) or "\0" in value or not (value := value.strip()):
        raise ValueError(message)
    try:
        encoded = value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError(message) from None
    if len(encoded if byte_limit else value) > limit:
        raise ValueError(message)
    return value


def _plan(mission, title, goal, assignments, strategy, turns, minutes, provider, model, endpoint):
    from . import studio_ops

    owner = mission._owner
    if owner.coding or owner.task_id or not owner.allow_run:
        raise PermissionError("Only the repository owner can launch a fleet.")
    title = _text(title, "a title", 120)
    goal = _text(goal, "a goal", 4096, byte_limit=True)
    if not isinstance(assignments, list) or not (len(assignments) == 0 or 2 <= len(assignments) <= 4):
        raise ValueError("Provide two to four assignments, or leave them empty to draft a team.")
    assignments = [_text(item, "an assignment", 1536, byte_limit=True) for item in assignments]
    if not assignments:
        assignments = list(_DEFAULT_ASSIGNMENTS)
    if len({item.casefold() for item in assignments}) != len(assignments):
        raise ValueError("Each assignment must describe distinct work.")
    if strategy not in ("parallel", "sequence"):
        raise ValueError("Choose parallel or sequential assignments.")
    if type(minutes) is not int or not 1 <= minutes <= 60:
        raise ValueError("Choose a shared deadline between 1 and 60 minutes.")

    endpoint = remote_models.validate(provider, model, endpoint)
    connection = dict(provider=provider, model=model)
    if endpoint is not None:
        connection["endpoint"] = endpoint
    settings = dict(prompt=_LEAD_TASK, limit=turns, strategy=strategy,
                    agent_context="Original objective:\n" + goal, **connection)
    # Fleet validation requires a nonempty placeholder for hosted providers.
    fleet.plan(_LEAD_TASK, assignments, turns, strategy=strategy, agent_context=settings["agent_context"],
               **connection, **({"key": "vault"} if endpoint is None else {}))
    commit = ci.revision(mission.repo, "HEAD")
    review = dict(title=title, goal=goal, assignments=assignments, strategy=strategy,
                  turns=turns, minutes=minutes, provider=provider, model=model, commit=commit)
    review["token"] = studio_ops._digest(dict(review, endpoint=endpoint))
    return review, settings


def plan(mission, title, goal, assignments, strategy, turns, minutes, provider, model, endpoint=None):
    review, _ = _plan(mission, title, goal, assignments, strategy, turns, minutes, provider, model, endpoint)
    return review


def _credential(mission, provider, turns, model):
    if provider == "local":
        return {}
    try:
        key = vault.lookup(provider, mission.state_dir)
        agent.validate(_LEAD_TASK, provider, model, key=key, limit=turns)
    except (OSError, ValueError):
        raise ValueError("Store a valid API key for the selected provider in the owner vault.") from None
    return dict(key=key)


def team(mission, title, goal, assignments, strategy, turns, minutes, provider, model, endpoint=None):
    """Prompts for the lead and each assignment, with the lead's model connection.

    Used when the assignments run on other workers and only the lead runs here.
    """
    _, settings = _plan(mission, title, goal, assignments, strategy, turns, minutes, provider, model, endpoint)
    settings.update(_credential(mission, provider, turns, model))
    prompts = [text for text, _ in fleet.plan(children=assignments, **settings)]
    return prompts, {key: settings[key] for key in ("provider", "model", "endpoint", "key") if key in settings}


def launch(mission, session, reviewed, title, goal, assignments, strategy, turns, minutes,
           provider, model, endpoint=None):
    from . import studio_ops

    review, settings = _plan(mission, title, goal, assignments, strategy, turns, minutes, provider, model, endpoint)
    studio_ops._check(review["token"], reviewed)
    settings.update(_credential(mission, provider, turns, model))
    return mission.launch_fleet(review["title"], minutes * 60, review["assignments"], fleet_id=session,
                                expected_commit=review["commit"], team_chat=False, **settings)
