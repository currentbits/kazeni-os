"""Turn an owner-written goal into a draft agent workflow."""
import json
import re

from . import agent_workflows as workflows, budget, fleet, providers


# Leave room for an instruction around an entire goal in one child field.
GOAL_LIMIT = 900
REPLY_LIMIT = 16 * 1024
REQUEST_TIMEOUT = 60
PLAN_FIELDS = {"title", "children", "needs", "prompt"}
ITEM_START = re.compile(r"(?m)^[ \t]*(?:[-*•]|[0-9]{1,2}[.)])[ \t]+")
ACTION = (r"(?:add|build|check|clean|create|document|fix|implement|move|remove|"
          r"rename|replace|review|run|test|update|verify|write)\b")
STEP_BREAK = re.compile(
    r"\s*;\s*|(?:,\s*|\s+)(?:and\s+)?then\s+|"
    rf"(?:(?:,\s*|\s+)and\s+|[.!?]\s+|\n\s*)(?={ACTION})", re.IGNORECASE,
)


def validate_goal(goal):
    if not isinstance(goal, str) or not (goal := goal.strip()):
        raise ValueError("Describe the task you want to plan.")
    if len(goal) > GOAL_LIMIT or len(goal.encode("utf-16-le")) // 2 > GOAL_LIMIT:
        raise ValueError(f"Keep the task description within {GOAL_LIMIT} characters.")
    if "\x00" in goal:
        raise ValueError("The task contains an invalid character.")
    if workflows.SECRET.search(goal):
        raise ValueError("The task looks like it contains a credential. Remove it before planning.")
    return goal


def _assignment_limit(limit, minutes):
    if type(limit) is not int or not workflows.MIN_TURNS <= limit <= workflows.MAX_TURNS:
        raise ValueError(f"Choose between {workflows.MIN_TURNS} and {workflows.MAX_TURNS} total model turns.")
    if type(minutes) is not int or not workflows.MIN_MINUTES <= minutes <= workflows.MAX_MINUTES:
        raise ValueError("Choose a shared deadline between 1 and 60 minutes.")
    return min(workflows.MAX_ASSIGNMENTS, limit - 1)


def _workflow(goal, plan, limit, minutes):
    clean = workflows.normalize({**plan, "limit": limit, "minutes": minutes})
    if len({child.casefold() for child in clean["children"]}) != len(clean["children"]):
        raise ValueError("Each assignment must describe distinct work.")
    clean["prompt"] += "\n\nOriginal goal:\n" + goal
    lead = fleet.LEAD + "".join(f"- {child}\n" for child in clean["children"]) + "\nLead task: " + clean["prompt"]
    if len(lead.encode()) > workflows.PROMPT_LIMIT:
        raise ValueError("The lead task and assignments are too long. Use a shorter description.")
    return clean


def offline_plan(goal, *, limit=workflows.DEFAULT_TURNS, minutes=workflows.DEFAULT_MINUTES):
    """Split recognizable action items, or pair implementation with verification."""
    goal = validate_goal(goal)
    maximum = _assignment_limit(limit, minutes)
    intro, *items = ITEM_START.split(goal)
    if items:
        items[0] = intro + items[0]
    else:
        items = STEP_BREAK.split(goal)
    children, seen = [], set()
    for item in items:
        child = " ".join(item.split())
        if child and child.casefold() not in seen:
            children.append(child)
            seen.add(child.casefold())
    if not children:
        raise ValueError("Describe the task you want to plan.")
    if len(children) > maximum:
        children[maximum - 1:] = ["; ".join(children[maximum - 1:])]

    title = children[0]
    title_bytes = title.encode("utf-16-le")
    if len(title_bytes) > 2 * workflows.TITLE_LIMIT:
        title = title_bytes[:2 * (workflows.TITLE_LIMIT - 1)].decode("utf-16-le", errors="ignore").rstrip() + "…"

    if len(children) == 1:
        children.append("Verify the changes and report the checks run. Add regression checks where "
                        "appropriate. Goal: " + children[0])
    return _workflow(goal, {
        "title": title,
        "children": children,
        "needs": [[]] + [[index - 1] for index in range(1, len(children))],
        "prompt": "Review the combined patch against the original goal. Run the relevant checks "
                  "and report any gaps or remaining work.",
    }, limit, minutes)


def _unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def _invalid_constant(_):
    raise ValueError


def _parse(reply, goal, limit, minutes, key):
    try:
        body = reply.get("text")
        if (reply.get("calls") != [] or not isinstance(body, str) or len(body.encode()) > REPLY_LIMIT
                or (key and key in body)):
            raise ValueError
        plan = json.loads(body, object_pairs_hook=_unique_fields, parse_constant=_invalid_constant)
        if not isinstance(plan, dict) or set(plan) != PLAN_FIELDS:
            raise ValueError
        workflow = _workflow(goal, plan, limit, minutes)
        if key and any(key in entry for entry in [workflow["title"], workflow["prompt"], *workflow["children"]]):
            raise ValueError
        return workflow
    except (ValueError, RecursionError):
        raise ValueError("The model returned an invalid workflow. Try again or create an offline draft.") from None


def model_plan(owner, goal, *, provider, model, key="", endpoint=providers.DEFAULT_ENDPOINT,
               limit=workflows.DEFAULT_TURNS, minutes=workflows.DEFAULT_MINUTES):
    """Make one budgeted, tool-free request. Call only after explicit owner action."""
    goal = validate_goal(goal)
    maximum = _assignment_limit(limit, minutes)
    providers.validate(provider, model, key=key, endpoint=endpoint)
    if workflows.SECRET.search(model) or (key and (key in goal or key in model)):
        raise ValueError("Keep the API key in the password field.")
    messages = [
        {"role": "system", "content": (
            "Draft a coding workflow for the owner's goal. Return a single JSON object with exactly "
            'these keys: "title", "children", "needs", "prompt". '
            f"Give the workflow a short title of at most {workflows.TITLE_LIMIT} characters. "
            f"Give {maximum} or fewer distinct child assignments, with at least two. Make each a "
            f"single actionable line of at most {workflows.CHILD_LIMIT} characters. Prefer independent "
            "tasks on separate files when the goal allows. In needs, give one array per child with "
            "the zero-based indexes of earlier children whose changes it requires, in ascending order. "
            "Each child's patch can feed at most one later child. Use prompt for the lead's integration "
            "and verification instructions. Use only the supplied goal. Output only JSON."
        )},
        {"role": "user", "content": goal},
    ]
    tools = []
    with budget.generation(owner, provider, model, messages, tools) as charge:
        try:
            reply = providers.complete(provider, model, messages, tools, key=key, endpoint=endpoint,
                                       timeout=REQUEST_TIMEOUT)
        except providers.ProviderError as exc:
            charge.report(getattr(exc, "usage", None), rejected=getattr(exc, "rejected", False))
            raise
        charge.report(reply.get("usage"))
    return _parse(reply, goal, limit, minutes, key)
