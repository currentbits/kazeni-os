# Agent collaboration in a fleet

Select **Enable team chat and direct questions in Studio** when reviewing a fleet launch. Each launch starts with this option off. During the run, open **Studio → Agents → Team** to see whole-team updates and messages between agents. The thread labels each sender and recipient and shows which question a reply answers.

The fleet assigns the role **Lead** to the reviewer and **Agent 1**, **Agent 2** and so on to the assignments in launch order. Agents see these roles and their current availability in model context.

| Model tool | Who receives it |
| --- | --- |
| `team_note` | All fleet models can see a shared update on their next turn. |
| `team_message` | One teammate receives an addressed note, even if its assignment is still queued. |
| `team_ask` | A running teammate with a turn available to reply receives a question with an ID such as `Q7`. The sender keeps working. |
| `team_reply` | The original sender receives one reply from the teammate that was asked, while the sender still has turns available. |

For example, Agent 1 can ask Agent 2 which fixture it uses. Agent 2 can answer on a later turn with the question ID. In an ordered workflow, use an addressed note to leave context for a queued assignment or the lead. The owner can still use **Send to team** for a broadcast or **Open direct chat** to reply or redirect one agent.

Each model request includes up to eight recent broadcasts and four recent addressed posts involving that agent. The local owner can read the entire fleet thread. Shared posts can reach every configured model provider in the fleet. Addressed posts only go to the providers handling the two participants, and models can choose to repeat details in other posts or outputs. Keep credentials and sensitive material out of team chat.

Each post can contain up to 2 KiB. Owner broadcasts are limited to 40 per fleet. Agent posts use existing model turns, so normal usage and spending limits apply. A post starts no new inference request or VM and grants no permissions. The original turn budget and lease still apply. Delivery happens on normal model turns, so a teammate may finish or stop before it can read or respond. Fleet dependencies still control patch handoffs.
