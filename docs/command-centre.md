# Project overview and Kitsu chat

[Mission Control](mission.md) · [Agent commands](commands.md) · [Approvals](approvals.md) · [Kitsu on the desktop](kitsu.md)

**Project overview** is the first page in Mission Control. Use [Agent Command Centre](agent-command-centre.md) for conversations, live desktops, approvals, CI and workers. It shows the open project, the choices waiting for you, live sessions, shortcuts to every agent command and Kitsu, the conversational assistant. The page updates every second. It reads host resources and CI runs every five seconds in the background.

## What the page shows

- **Header**: the project name, a greeting, a one-line summary and buttons for **New coding agent** and **New fleet**. These buttons open the launch forms. Nothing starts until you confirm the form.
- **Running, Needs you, Queued and VM slots**: counts for the open project. VM slots counts reservations from all projects on this host, out of the host limit, along with how many more VMs can start now.
- **Needs you**: one card for each package or follow-up request from a running session. **Review** opens [Approvals](approvals.md), where you decide each request separately. Select the card to open the session instead. The cards never approve or deny a request. Kitsu can, but only after you type the action and confirm it. See [Act through Kitsu](#act-through-kitsu).
- **Live activity**: up to six sessions, with sessions that need you shown first. Each row shows the state, the agent's turn progress and a factual detail, such as the requested package, queue reason or remaining lease. Select a row, or press Enter or Space on it, to open the session. **Live desktops** shows every session.
- **Recently finished**: up to three sessions that closed in the last day.
- **Shortcuts**: every command from [Agent commands](commands.md), including **Schedules** and **Set up an agent**. **Ctrl+K** also finds them.

On a wide window, Kitsu sits to the right of the overview. On a window narrower than about 1040 px, Kitsu appears below the activity list. Below 720 px, the header stacks and the counts use two columns. The page scrolls vertically and doesn't need horizontal scrolling at 420 px.

## Ask Kitsu

Type into the Kitsu box and press **Enter**, or select a suggestion. Kitsu answers these questions without a model, so nothing leaves the computer:

| Ask | Answer |
| --- | --- |
| `/status`, “how are things?” | A summary of the project, the first live sessions, VM slots and the latest CI run |
| `/pending`, “what needs me?” | The requests waiting for you, with buttons for Approvals and each session |
| `/sessions`, “what is running?” | Live sessions with state, progress and detail |
| `/resources` | VM slots, available and reserved memory, CPUs, profile and whether another VM can start |
| `/jobs`, `/ci` | The five most recent CI runs, with job progress |
| A session ID prefix | The state, model and lease of that session |
| `open approvals`, `go to schedules`, `new fleet` | A button that opens the page or form |
| `/model` | Whether a model is in use and what it receives |
| `/help`, `/clear` | The list of questions, or a new conversation |

Answers can include buttons. Buttons open a page, open a session or ask Kitsu another question. Kitsu doesn't open a page by itself, run a host command or launch work. It changes a session only through the confirmed actions below. A button for a session that has left the project does nothing and Kitsu reports that the session is gone.

**Clear** starts a new conversation. Opening a different project also clears the conversation and ignores any reply still on its way.

## Use voice with Kitsu

Open **Voice** in the message row to set up dictation or have replies read aloud. Both settings start off and are saved separately.

1. The Kazeni image includes `pipewire-audio`, `whisper-cpp` and `espeak-ng`. On other Arch hosts install those packages separately. Obtain a compatible local English Whisper model such as `ggml-base.en.bin` from the [upstream whisper.cpp model collection](https://huggingface.co/ggerganov/whisper.cpp). Choose the file with **Choose Whisper model** and select **Enable microphone dictation**. Kitsu never downloads a model.
2. Press and hold **Hold to talk** with the mouse or Space, then release to transcribe. You can also use **Start recording** followed by **Finish recording** for the same operation without holding a button. Kitsu uses the default PipeWire microphone and stops after 15 seconds. Use **Cancel dictation** to discard recording or transcription.
3. Review the recognized text in the editable message box, then choose **Send** or press Enter. To propose a session action, clear the dictated draft and type the slash command yourself.

Audio stays in memory and is passed directly to the local recognizer. Clearing the conversation or changing projects discards unsent dictated text and cancels in-progress voice work. Leaving the command centre or switching to another app cancels recording and transcription. If your microphone, voice packages or model are unavailable, you can still type.

With `espeak-ng` installed, select **Read Kitsu replies aloud** to play built-in and local chat model answers through the default audio output. Kitsu reads up to 1,200 characters per reply. Choose **Stop audio** to end playback or clear the setting to turn it off.

## Act through Kitsu

Kitsu can take four actions on a session in the open project. You must type each one as a slash command. Kitsu then shows exactly what will happen. Nothing changes until you choose the confirmation button on that preview.

| Type | What happens after you confirm |
| --- | --- |
| `/approve <session> <package>` | Installs the exact package that the session is waiting for, bound to that request's approval ID |
| `/deny <session> <package>` | Refuses that exact package request |
| `/stop <session>` | Asks the session's managed agent to stop. The VM and checkout stay open |
| `/cancel <session>` | Cancels the session and shuts down its VM. Cancel an entire fleet in Fleet overview |

`<session>` is a prefix of the session ID, with at least four characters, as `/sessions` lists it. You can leave it out when only one session matches, such as a package that only one session requested. The package name must match the request exactly. Ask `/pending` to see it.

- Each preview has its own **Approve**, **Deny**, **Stop agent** or **Cancel session** button and a **Don't** button. Either button closes the preview, so a confirmation runs at most once.
- Before the action runs, Kitsu checks the session again with the latest data and once more with a fresh project read. If the session left the project or finished, or the package request was decided, replaced or has a new approval ID, Kitsu changes nothing and tells you why.
- The action runs in the background, so the page stays responsive. Kitsu reports the result or the error. Clearing the conversation or switching projects discards open previews and ignores results that arrive afterwards.
- Only messages that you type and that start with `/` can create a preview. Model replies never create a preview or button, and the model never sees the preview or result.

Use **Control desktop** for a guest pause in Kitsu. To save and stop a standalone coding VM, use [Suspend VM](suspend.md) in Mission Control. Follow-up agent requests still need a decision in [Approvals](approvals.md).

## Chat with a local model

By default, Kitsu only gives built-in answers. To ask open questions, choose **Model** in the Kitsu header:

1. Enter the address of a model server on this computer. Kitsu accepts only plain HTTP loopback addresses, such as `http://127.0.0.1:11434/v1`. **Find models** asks that server for its model list.
2. Choose or type a model name.
3. Select **Send what I type here to this model**, then choose **Use this model**. Mission Control remembers the server, model and your opt-in.

When a model is selected, short questions like “what needs me?” and every message that starts with `/` still get built-in answers. Other messages go to the model. While Kitsu waits, **Send** changes to **Stop**. Choosing **Stop** ignores the late reply. Choose **Use offline answers** to turn the model off.

The model receives a fixed system prompt, the messages you typed in this conversation and its own earlier replies. Kitsu keeps at most 12 earlier messages, or 16,000 characters. Kitsu does not add project names, session titles, task IDs, approvals, files, resources, CI runs or built-in answers to model requests. Anything you type or paste into a model message is shared. The request has no tools, so the model can't take actions. Its replies are plain text without buttons. If the loopback server forwards requests to another service, your messages go with them.

## For integrators

`kazeni.command_centre.CommandCentre` is a `QWidget`. Call `set_mission(mission)` when a project opens, or `set_mission(None)` to reset the page. Call `set_tasks(tasks)` with `Mission.tasks()` once a second. Connect `open_task(str)` to show a session and `command(str)` to open a page. Command IDs come from `kazeni/commands.json`. The page never emits its own `centre` command from a shortcut. Kitsu can emit `centre` when you ask it to open the command centre. The page calls `Mission.resources()` and `Mission.ci_runs()` off the event thread and ignores failures and results from a previous project.

`kazeni.kitsu_chat.KitsuChat` is the conversation panel. `kazeni.kitsu_chat.answer()` gives the built-in answers without Qt widgets. The command centre sets `KitsuChat.executor`, so confirmed actions use its current mission. `kazeni.kitsu_actions` parses, previews, checks and runs actions without Qt widgets. Run the tests with `out/mission-venv/bin/python -m unittest tests.test_command_centre tests.test_kitsu_chat tests.test_kitsu_actions`.

## Not yet available

Kitsu can't pause, resume or approve a follow-up agent. It doesn't use hosted providers, the on-device model, the vault or workspace notes in chat. It doesn't keep conversations after Mission Control closes. Use [Agent Command Centre](agent-command-centre.md) to switch to a registered worker or watch a live desktop.
