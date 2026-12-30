# Project usage

In **Mission Control**, press **Ctrl+K** and choose **Usage**. The dialog refreshes while it is open and shows the current project's local session history.

- **VM session time** sums time from each guest's ready signal to VM close, or to the current time for an open session. Time spent suspended is excluded. Parallel guests each contribute their own time. Queueing and initial boot are outside this interval. A guest that never reported ready has no recorded duration.
- **Observed tokens** totals input and output tokens reported by providers for Kazeni-managed coding agents. Cache reads, when reported, are already included in input. Earlier sessions and model replies without usage have incomplete counts. Manual MCP sessions use their client's own inference and billing. The view excludes Kitsu chat, CI run history and remote worker activity.
- **Estimated token cost** uses your configured rates. See the project total above the tables, each managed agent's estimate in **Sessions**, and combined estimates in **Providers**. An attempt can have token counts while some or all of its cost remains unknown.
- **Local host** shows occupied scheduler slots, the next-start forecast, and reserved memory and CPU threads. These reservations span projects and include local CI workloads. The queue count covers this project. The live sample shows host CPU utilization between refreshes, available and total host RAM, and free and total disk space on the filesystem holding Kazeni's project state.

Hover over a session's input, output, cached reads or cost to see how many attempts have usable observations. A dash means unknown or unpriced. A dagger marks a partial observation. An asterisk marks a partial estimate that sums the categories with both observed tokens and configured prices.

## Provider rate limits

**Provider rate limits** shows the last response with a valid rate-limit header for each managed OpenAI or Anthropic session. The table shows each reported quota separately, with the time it was observed and its reset time in UTC where available. Other sessions, omitted fields and invalid values stay unknown. A response that omits rate-limit headers leaves the earlier timestamped observation in place. A later report replaces the earlier snapshot in full. Values can change between requests, including when another client uses the same quota.

These are API request and token rate limits. Subscription allowances and account billing balances are unknown. Kazeni enforces the project and agent spending limits described below. An HTTP retry delay controls retries and provides no dashboard reset time by itself. Kazeni saves only the timestamp, recognized quota categories and parsed numeric values from those headers. [OpenAI rate-limit headers](https://developers.openai.com/api/docs/guides/rate-limits) · [Anthropic rate-limit headers](https://platform.claude.com/docs/en/api/rate-limits)

## Conversation estimates

Under **Studio → Agents**, open a conversation to see the selected agent’s reported input and output tokens and estimated USD cost. In **Team**, the total covers the lead and its children. Switch to a direct conversation to see just that agent. **Token prices…** edits the same project rates as Mission Control. Changes reprice earlier observations too.

The display updates when a provider reports usage. **Awaiting usage** means no attempts are recorded yet. **Usage unreported** means the provider supplied no counts. **Unpriced** means no cost could be calculated from the available observations and rates. A **partial estimate** includes only known costs. Hover for a breakdown. These figures can differ from provider invoices.

## Set token prices

1. Open **Token prices…**. Select the provider and enter the exact model name used at launch. Selecting a session first preselects its model.
2. Enter each rate in **USD per million tokens** and choose **Save**. Leave an unknown rate blank. Enter **0** for a category you want to treat as free.
3. Clear all rates for a provider and model and save to remove that entry.

Rates are stored in the project's private Kazeni state. Changing them recalculates estimates for existing sessions as well as future sessions. Kazeni does not fetch prices or billing details. Use rates applicable to your account. Estimates cover token charges and exclude other fees, discounts, compute charges and taxes.

OpenAI Responses usage can distinguish cached from regular input. Anthropic Messages reports regular input, cache reads and cache writes separately. Kazeni adds those categories for the observed input total and prices 5-minute and 1-hour cache writes individually where the response provides that breakdown. Local and on-device models use one input rate and one output rate when their compatible endpoint reports those counts. [OpenAI token usage](https://developers.openai.com/api/docs/guides/reasoning#managing-the-context-window) · [Anthropic prompt caching](https://platform.claude.com/docs/en/build-with-claude/prompt-caching)

If a model attempt is interrupted or fails before it reports usage, Kazeni cannot infer its token count from the text or the request size. A provider can report usage for a generation that Kazeni cannot use, such as a response that has hit its output limit. Those observations still count.

## Set a project spending limit

1. In **Usage**, choose **Token prices…** and set every rate shown for each managed model you plan to use. Enter **0** for a category you want to treat as free.
2. Choose **Spending limit…**, enable the limit and save the amount in USD. The first budget window starts at zero. The session table still shows historical estimates.
3. Check **Project spending limit** for the per-agent cap, estimated spend, active reservations and funds available for new requests under the project cap. Change the limit at any time. Choose **Reset spending…** and confirm to start a new window at zero using the saved limit. Wait for active requests to finish before resetting.

Before each managed generation, including each retry, Kazeni checks that the price categories are known and the request fits the remaining estimate. The reservation accounts for the complete JSON request, including the tool schemas. It estimates input at one token per UTF-8 byte plus 1,024 tokens for provider framing, uses the highest configured input-category rate, and reserves the full requested output limit. Parallel managed agents on the same host and project share the balance. A request that cannot be reserved stops its agent. You can still review the guest and finish or cancel it manually.

Kazeni releases a reservation when it can price the provider's reported usage at the rates saved when the request started. If the provider explicitly rejects the request with HTTP 429 or refuses the connection, Kazeni releases the reservation and checks the budget before retrying. Incomplete usage, an interrupted request or a failure with uncertain billing blocks further requests while the limit is enabled. Review the provider's billing before resetting the budget.

An optional per-agent USD limit applies the same cap separately to each managed coding agent in the project. Fleet leads, child assignments and objective repair agents each have their own balance. Retries and resumed agents continue to use their existing balance. When both limits are enabled, a request needs enough room in both its agent balance and the shared project balance.

The spending window covers managed coding-agent requests started while either limit is enabled. Turning both limits off pauses accounting. Re-enabling either limit keeps the saved spend and any unresolved costs. The per-agent limit uses attributed spending recorded in the current window. Older records can contribute to the project total without agent attribution. Resetting the window clears the project and agent balances together. Manual clients, Kitsu conversations and activity on other hosts have independent billing.

The budget restricts locally estimated token spending. Actual token counts can differ from the reservation, and providers apply their own charges, rates and billing rules. If reported usage costs more than reserved, Kazeni records the higher estimate and uses it for the next preflight. Use the provider's controls for an account-level billing limit.

## Manage limits from the owner interfaces

Use the [Studio owner interfaces](studio-api.md) with private and admin access. Changes also require write access. For example, review a project limit of $20 and a per-agent limit of $3.

```sh
python3 -m kazeni --repo /path/to/project studio --allow-admin --allow-private \
  call connect_plan_budget --json '{"limit":"20","agent_limit":"3"}'
```

Check the proposed limits. Repeat the two amounts with `connect_set_budget`, adding `--allow-write` before `call` and supplying the returned token as `reviewed` in the JSON. Both amounts are required. Use an empty string to disable one limit. A zero limit allows only requests with zero estimated cost. Changing the policy preserves spending. Read the resulting limits, estimated spend, reservations and unknown attempts with `connect_budget`.

Review prices with `connect_plan_prices` and repeat the same fields plus `reviewed` with `connect_set_prices`. Include `provider`, `model`, `input` and `output`. Add `cached` for OpenAI and Anthropic. Anthropic also requires `write_5m` and `write_1h`. Rates are decimal strings in USD per million tokens. Configure all categories before starting a managed model with spending limits enabled.

HTTP uses `POST /v1/studio/operations/OPERATION` on the owner socket. MCP uses the same operation names prefixed with `studio_`. Browser invitations with `objectives` and `budget` grant read-only visibility into this project's totals and limits. Keep owner administration access private.
