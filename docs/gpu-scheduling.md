# Choose a worker by GPU

In **Dispatch agent** or **New remote fleet**, select a worker pool and choose a hardware policy. **Check capacity** shows the last reported GPU count and memory where available. Review the policy with the prompts before you submit. The same choice applies to every assignment in a remote fleet.

| Policy | How Kazeni chooses a worker |
| --- | --- |
| Any hardware | Use the eligible worker with the most free agent slots. This is the default. |
| Prefer GPU | Try eligible GPU workers first. Fall back to other eligible workers, including older versions that report no GPU data. |
| Require GPU | Only use workers reporting at least one supported GPU. Optionally require a minimum amount of memory on one device. The recipient checks its hardware again before accepting the task. |
| Reserve GPU | Choose a worker with an unclaimed device. At admission the worker locks one qualifying device through guest cleanup. Workers without free-device telemetry are ineligible. |

A tie goes to the first worker in the reviewed pool. The worker must also accept the reviewed commit and have a free slot under its own grant and resource limits. A single dispatch reports a refusal if no worker qualifies. A fleet retries until the placement deadline. Its saved policy survives a coordinator restart.

## Command line

Use the same policies with [agent dispatch](agent-dispatch.md) or [remote fleet launch](remote-fleet.md).

```sh
python3 -m kazeni peers agent-capacity --worker laptop --worker builder
python3 -m kazeni peers agent-dispatch --worker laptop --worker builder \
  --gpu prefer --commit "$(git rev-parse HEAD)" --prompt-file review.md
python3 -m kazeni remote-fleet launch --worker builder --worker workstation \
  --gpu reserve --min-vram-mib 8192 --assignment-file tasks.json
```

## Reserve one host GPU

For a single local agent using a local model endpoint, enable **Reserve one host GPU for this session** in the launch form. For remote dispatch and independent fleet assignments choose **Reserve GPU**. A minimum of zero accepts any supported card. Only a card with a known capacity can meet a positive minimum. The worker takes the smallest suitable free device, preferring cards of unknown size when the minimum is zero.

Reservations cover all projects sharing the same Kazeni state directory. A detached supervisor inherits the device lock so closing the launcher leaves the reservation intact. The operating system releases it when the last holder exits, including after a failed launch. A reserved session cannot suspend. Selecting **Require GPU** alone leaves the device available for reservations. Sequential remote workflows and shared inference routing do not acquire these locks.

## What Kazeni measures

The Linux host counts accessible render devices using the amdgpu, radeon, i915, xe, nvidia, nouveau, panfrost, panthor and msm drivers. The count excludes duplicate render nodes for a single device. Where a driver reports total VRAM through `mem_info_vram_total`, Kazeni reports the largest value in MiB. A device with unknown memory can meet a GPU requirement with no minimum. A positive minimum requires an actual reading. Reports may be cached for up to ten seconds.

Free counts reflect Kazeni locks. They cannot account for external workloads or separate state directories. A lock does not allocate VRAM, select a model server device, isolate hardware or attach a GPU to a guest. A worker can report a GPU while using a CPU or cloud model. The [Fleet dashboard](fleet-dashboard.md) displays the same aggregate inventory.
