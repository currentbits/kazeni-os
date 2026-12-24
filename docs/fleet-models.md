# Choose models for a fleet

[Mission Control](mission.md#run-a-fleet) · [Provider credential vault](vault.md)

In **Fleet overview → New fleet**, choose the lead’s provider and model with the controls under **Lead agent**. Open **Agent models…** to change the model for any of the two to six child assignments.

1. Select the child’s tab in assignment order. **Use lead’s model** shares the lead’s provider, model and connection.
2. Select **Local API**, **OpenAI**, **Anthropic**, or **On device** when the [on-device model](mission.md#model-choices) is installed. Enter the exact model ID if it is missing from the suggestions. For **Local API**, use an HTTP loopback base URL. For a hosted provider, enter its key in the masked field or leave it empty to use `OPENAI_API_KEY` or `ANTHROPIC_API_KEY`, then the optional vault.
3. Choose **Apply** to return to the fleet launch. To switch an assignment back, select **Use lead’s model** on its tab. **Reset all** restores inheritance on every tab when you apply the change.

Each selected provider receives its agent’s assignment and model context, including guest command output that can contain repository code. In a sequential fleet, a child can read the prior child’s patch. The lead can read child patches during review. If any of those agents use a hosted provider, code produced by another agent can reach that provider. Provider usage can incur charges.
