# Plan a task

Choose **Studio → Home → Plan a task…**. Describe the goal and its acceptance checks in up to 900 characters, then choose the total model turns and shared deadline for the eventual fleet.

**Offline split** uses the text you enter. List the action items on separate bullets or put `then` between them. The planner makes ordered assignments so each one can continue the previous patch. For a single goal, it pairs the change with a verification assignment. Every draft has two to six child assignments and a lead that reviews the combined patch against the original goal.

Choose **Create offline draft** to open the result in [Agent workflows](agent-workflows.md#edit-the-graph). Edit the assignments, dependencies, lead prompt and limits before you save the template or open the launch review. The planner leaves the draft in memory until you take one of those actions.

## Plan with a model

Select **Model-assisted** and choose a loopback Local API, OpenAI or Anthropic model. Enter the API model ID and, for a hosted provider, its API key. Clicking **Request model draft** sends the entered goal with the workflow format instructions. The key authenticates the connection. Repository files, workspace notes and previous conversations stay on this computer.

The planner makes one request with no tools or guest session. The request uses the [project spending limit](usage.md#set-a-project-spending-limit) and configured token prices. The fleet turn budget and deadline apply later, at launch. Closing the planner discards the reply. A request already in progress can still incur charges.

Review the model's proposed assignments and patch dependencies in Agent workflows. If the provider returns an invalid draft or the spending limit blocks the request, you can switch to **Offline split** with the same goal. Choose the fleet's agent models in the launch review.

## Test the queue

Run `make fleet-planner-test` on a KVM host with the current ISO. A scripted loopback model returns six independent assignments in one request. The test reserves the test project’s only VM slot and checks all seven supervisors queue, cancel and clean up without booting a guest. Use `make fleet-workflow-test` to run a smaller dependency chain in real guests.
