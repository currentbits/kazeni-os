"""Review and launch a Studio agent with an explicitly selected model."""
from . import agent, ci, providers, vault


def validate(provider, model, endpoint=None):
    """Validate a model selection without contacting a provider or opening the vault."""
    if not isinstance(model, str) or not model.isprintable():
        raise ValueError("Enter a model name of at most 256 characters.")
    if provider == "local":
        endpoint = providers.DEFAULT_ENDPOINT if endpoint is None else endpoint
        if not isinstance(endpoint, str) or len(endpoint) > 512:
            raise ValueError("Local model endpoint must be an HTTP loopback URL.")
        providers.validate(provider, model, endpoint=endpoint)
        return providers._local_url(endpoint)
    if provider not in ("openai", "anthropic"):
        raise ValueError("Unknown model provider.")
    if endpoint is not None:
        raise ValueError("Only a local model can specify an endpoint.")
    providers.validate(provider, model, key="vault")
    return None


def _options(prompt, title, turns, minutes):
    if (not isinstance(prompt, str) or "\0" in prompt or not prompt.strip()
            or len(prompt.encode()) > 16384):
        raise ValueError("Enter a task of up to 16 KiB.")
    if not isinstance(title, str) or "\0" in title or len(title) > 120:
        raise ValueError("Enter a title of at most 120 characters.")
    title.encode()
    if type(turns) is not int or not 1 <= turns <= 40:
        raise ValueError("Choose between 1 and 40 model turns.")
    if type(minutes) is not int or not 1 <= minutes <= 60:
        raise ValueError("Choose between 1 and 60 minutes.")
    return dict(prompt=prompt, turns=turns, minutes=minutes, **({"title": title} if title else {}))


def _plan(mission, provider, model, endpoint, prompt, title, turns, minutes):
    from . import studio_ops

    if mission._owner.task_id or mission._owner.coding:
        raise PermissionError("Studio requires a project owner session")
    endpoint = validate(provider, model, endpoint)
    options = dict(_options(prompt, title, turns, minutes), model=model)
    if provider == "local":
        options.update(endpoint=endpoint, stream=True)
        local = studio_ops.call(mission, "plan_launch", options, allow_private=True)
        return dict(commit=local["settings"]["expected_commit"], provider=provider, model=model,
                    token=local["token"]), options

    commit = ci.revision(mission.repo, "HEAD")
    settings = dict(provider=provider, model=model, prompt=prompt, title=title,
                    limit=turns, lease=minutes * 60, expected_commit=commit, chat=True)
    return dict(commit=commit, provider=provider, model=model, token=studio_ops._digest(settings)), settings


def plan(mission, provider, model, endpoint, prompt, title, turns, minutes):
    review, _ = _plan(mission, provider, model, endpoint, prompt, title, turns, minutes)
    return review


def launch(mission, provider, model, endpoint, prompt, title, turns, minutes, reviewed):
    from . import studio_ops

    review, settings = _plan(mission, provider, model, endpoint, prompt, title, turns, minutes)
    studio_ops._check(review["token"], reviewed)
    if provider == "local":
        return studio_ops.call(mission, "launch", dict(settings, reviewed=reviewed),
                               allow_write=True, allow_private=True)

    try:
        key = vault.lookup(provider, mission.state_dir)
        agent.validate(prompt, provider, model, key=key, limit=turns)
    except (OSError, ValueError):
        raise ValueError("Store a valid API key for the selected provider in the owner vault.") from None
    result = mission.launch_agent(**settings, key=key)
    return {field: result[field] for field in ("id", "state", "commit", "expires_at") if field in result}
