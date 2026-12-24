# Hardware qualification

Run `kazeni-hardware --qualification` in a terminal as the desktop user on the live ISO and again after first sign-in on an installed system. Redirect the output to save the JSON locally. These commands are part of Kazeni OS. To check another Linux system that runs Kazeni from source, use `python3 -m kazeni doctor`. Copy a live-session report to trusted persistent storage before shutting down.

```sh
kazeni-hardware --qualification > kazeni-hardware-live.json
```

On the installed desktop, **System settings → Hardware → Qualification report…** previews the same report. Choose **Save JSON…** to keep a copy. The report collects local evidence without changing hardware configuration or sending data.

The report includes the desktop package and upstream kernel versions, firmware boot mode, CPU signature and virtualization flags, visible and available memory, the KVM API probe, graphics and bound drivers, storage capacity, and network and audio device counts. PCI vendor and product IDs identify hardware models. Machine names, disk paths, serials, MAC and IP addresses, network names and credentials are omitted. Review the report and any handwritten notes before sharing.

## Interpret the report

- **Virtualization** displays `detected`, `not_detected` or `unknown`. A detected VM or container is evidence for that environment. A detector can miss hidden virtualization, so verify the test machine yourself. Physical qualification and the manual results start as `unverified` in every report.
- **KVM** checks whether the desktop user can open the device and query its API version. A successful response can come from nested virtualization. Start a guest to verify actual operation.
- **Graphics** reports Kazeni’s preferred mode and whether the boot options or session request software rendering. A render node and bound driver indicate availability. Record the observed session behavior and renderer where available.
- **Audio and network** report detection, default PipeWire endpoints and link state. Default endpoints can be virtual. Test playback, recording, pairing and traffic with the actual devices.
- **Memory and storage** report kernel-visible memory and the system volume available to the current session. Firmware reservations reduce visible memory on physical machines, and the live system volume may be an overlay. Use the firmware-reported installed memory for the 16 GB reference target.

## Physical test procedure

Use an x86-64 UEFI test machine and a [verified release image](live.md#build). Test a 16 GB reference machine and a dedicated worker. Include machines that exercise the GPU and peripheral families you plan to support, plus one configuration that uses software graphics. Record the ISO SHA-256, date, hardware model without serials, firmware version and installed RAM. Save separate live and installed reports for each machine.

For each applicable row, record `pass`, `fail`, `blocked` or `not applicable`, the device or route tested, and the relevant observation or timing. Give a reason for skipped or blocked checks. Use disposable accounts, peripherals and files for test evidence.

| Check | Procedure and expected result |
| --- | --- |
| Live boot | Cold boot the ISO in UEFI mode, wait for the desktop, then open a terminal and a file manager. Verify keyboard input, pointer movement and window switching work. Capture the live report. |
| Graphics | With a primary and external display where available, open **System settings → Display** on the installed desktop. Apply a supported mode and a distinct scale on each output. Unplug and reconnect the external display. Check for artifacts, lost outputs or frozen input. Record the mode, scale and driver per output. Repeat boot using the [software rendering entry](recovery.md#graphics-and-network-diagnostics) to check the fallback. |
| Connectivity | Test Ethernet and Wi-Fi independently with a trusted LAN endpoint. Disconnect the other link for each test, then fetch a known small file and verify its contents. For Wi-Fi, disconnect and rejoin. Pair a Bluetooth accessory, use it, then turn it off and confirm it reconnects and works again. |
| Audio | In the mixer, select the intended output and input, then use `pw-play` with a known local audio file. Play through the speakers and each relevant jack, USB, HDMI or Bluetooth route. Use `pw-record qualification.wav` for a few seconds with each input, stop with Ctrl+C, and play back the clip. Verify the audible result locally and keep recordings private. |
| Installed boot | Follow the [offline encrypted installation](install.md) on an authorized, dedicated blank disk of at least 24 GiB. Shut down, remove the ISO, cold boot, unlock, sign in, then lock and unlock the session. Capture a second report. On this disposable target, use the [checkpoint recovery procedure](recovery.md) to verify recovery boot and return to the main system. Keep passphrases and recovery keys private. |
| Suspend and resume | Save work, open a terminal and a window to recognize after wake, then suspend from the desktop or with `systemctl suspend`. Wait 30 seconds, wake the machine and verify lock/unlock, display, input, network and audio. Repeat three times. On a laptop include battery operation and lid close/open, with the appropriate power policy recorded. |
| Reference workload | On the installed 16 GB reference host, follow the local task procedure below. Repeat on the dedicated worker and document any differences. |

### Measure the reference workload

After sign-in, wait one minute with the desktop idle, then save an installed report. Record its visible and available memory. Run these commands in Bash to start a fixed local Git task in a disposable repository. This task uses the guest ISO and KVM without a model account, provider credentials or a network service.

```sh
trial_repo=$(mktemp -d)
git init -q "$trial_repo"
printf 'Kazeni hardware qualification\n' > "$trial_repo/README.md"
git -C "$trial_repo" add README.md
git -C "$trial_repo" -c user.name=Tester -c user.email=tester@example.invalid -c commit.gpgsign=false commit -qm "Test snapshot"
time kazeni --repo "$trial_repo" run --window --hold 20
```

While the guest window is open, switch host workspaces and type a line in a terminal. Record any hesitation and run `free -m` to sample memory. Record time to first guest frame, total elapsed time, task status and whether the window closes. Fetch the exported patch with [the local task CLI](tasks.md#run-locally) and use `git apply --check` in the same disposable repository. Repeat warm with the same commit, recording the same observations. Exercise queueing, cleanup and repeated failure trials as specified in the [first milestone](roadmap.md#first-milestone).

## Development-host results

The report ran from source on a virtual KVM host. It detected 64-bit UEFI, a usable KVM API version 12, 24,032 MiB of guest-visible RAM, QXL graphics with preferred software rendering, and a virtio Ethernet link. It found no Wi-Fi, Bluetooth or audio devices. This run exercised report collection. Physical boot, the installed desktop on bare metal, peripherals, suspend and the 16 GB reference workload remain open.
