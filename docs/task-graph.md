# Task dependencies

Open **Mission Control → Fleet overview → Task graph**. Choose a fleet or
session in the selector. The graph updates as tasks start, complete, or request
approval. Closed tasks stay visible with the outcomes recorded for the project.

- In parallel fleets, an arrow connects each assignment to the lead task.
- In sequential fleets, arrows follow the assignment order and end at the lead.
- In a saved [agent workflow](agent-workflows.md), arrows trace each patch through dependent assignments. At a join, two arrows lead into the same assignment.
- An approved delegation appears as a separate task with an arrow from its
  source session. A pending delegation appears on the source session's card.

Each card shows the task's state and, for managed agents, its provider and model.
Pending package and delegation requests are highlighted. Hover over a card to
read more detail and see its prerequisites. Select a card, or focus it with
**Tab** and press **Enter** or **Space**, to open the existing session view.

On narrow windows, cards stack vertically with the arrows along the right edge.
Choose **All desktops** to return to the fleet overview.
