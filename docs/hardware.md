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

### PCI driver firmware

**System settings → Hardware** checks detected PCI hardware against the seven drivers flagged during the 0.55.0 image build. These are QLogic parallel SCSI (`qla1280`), QLogic Fibre Channel (`qla2xxx`), Brocade Fibre Channel (`bfa`), QLogic FastLinQ (`qed`), Renesas USB 3 (`xhci_pci_renesas`), Western Digital SCSI (`wd719x`) and Adaptec SAS (`aic94xx`). A build warning describes a module included in the build. Whether the machine needs firmware from that module depends on its hardware.

- **Load failure observed** means a recent matching message in the current boot's kernel journal recorded a failed load attempt for that PCI device. A retry or fallback can still work.
- **Driver bound** means the kernel has attached a driver. The diagnostic has no confirmation of firmware load success.
- **Possibly missing** means the device has no bound driver and the check found none of the matched driver's firmware files declared by the running kernel on disk. Individual devices may use different files, firmware in the initramfs or firmware on the card.
- **Unknown** means available data could not establish a status. PCI data, the running kernel's module metadata or the kernel journal can be missing or inaccessible to the desktop user. The check looks for failures in a limited set of kernel messages.
- **No matching hardware** means the detected PCI hardware did not match the drivers checked.

The qualification JSON includes the results under `firmware.pci_drivers`, with driver names, PCI model IDs and binding status. Kernel log text and PCI slot addresses are omitted. The check runs offline with desktop permissions and makes no downloads or installations.

The standard build includes QLogic and Adaptec firmware. If the build mentions WD719x or Renesas and you have neither controller, no action is needed. A [Renesas card with working onboard firmware](https://github.com/torvalds/linux/blob/master/drivers/usb/host/xhci-pci-renesas.c) may work without a separate file. If your controller fails to load firmware, check the exact file name in the kernel log and see [Build with local firmware](live.md#build-with-local-firmware). Installed systems use normal mkinitcpio firmware detection.

## Physical test procedure

Use an x86-64 UEFI test machine and a [verified release image](live.md#build). Test a 16 GB reference machine and a dedicated worker. Include machines that exercise the GPU and peripheral families you plan to support, plus one configuration that uses software graphics. Record the ISO SHA-256, date, hardware model without serials, firmware version and installed RAM. Save separate live and installed reports for each machine.

For each applicable row, record `pass`, `fail`, `blocked` or `not applicable`, the device or route tested, and the relevant observation or timing. Give a reason for skipped or blocked checks. Use disposable accounts, peripherals and files for test evidence.

| Check | Procedure and expected result |
| --- | --- |
| Live boot | Cold boot the ISO in UEFI mode, wait for the desktop, then open a terminal and a file manager. Verify keyboard input, pointer movement and window switching work. Capture the live report. |
| Graphics | With a primary and external display where available, open **System settings → Display** on the installed desktop. Apply a supported mode and a distinct scale on each output. Unplug and reconnect the external display. Check for artifacts, lost outputs or frozen input. Record the mode, scale and driver per output. Repeat boot using the [software rendering entry](recovery.md#graphics-and-network-diagnostics) to check the fallback. |
| [Window recording](daily-use.md#screen-recording) | Record a terminal running a clock with seconds. Cover it with a different window for five seconds, move the terminal between displays at different scales, resize it and close it. Play the saved video. Check that the time advanced under the cover, only the terminal appeared and recording ended on close. |
| Connectivity | Test Ethernet and Wi-Fi independently with a trusted LAN endpoint. Disconnect the other link for each test, then fetch a known small file and verify its contents. For Wi-Fi, disconnect and rejoin. Pair a Bluetooth accessory, use it, then turn it off and confirm it reconnects and works again. |
| Audio | In the mixer, select the intended output and input, then use `pw-play` with a known local audio file. Play through the speakers and each relevant jack, USB, HDMI or Bluetooth route. Use `pw-record qualification.wav` for a few seconds with each input, stop with Ctrl+C, and play back the clip. Verify the audible result locally and keep recordings private. |
| Installed boot | Follow the [offline encrypted installation](install.md) on an authorized, dedicated blank disk of at least 24 GiB. Shut down, remove the ISO, cold boot, unlock, sign in, then lock and unlock the session. Capture a second report. On this disposable target, use the [checkpoint recovery procedure](recovery.md) to verify recovery boot and return to the main system. Keep passphrases and recovery keys private. |
| Suspend and resume | Save work, open a terminal and a window to recognize after wake, then suspend from the desktop or with `systemctl suspend`. Wait 30 seconds, wake the machine and verify lock/unlock, display, input, network and audio. Repeat three times. On a laptop include battery operation and lid close/open, with the appropriate power policy recorded. |
| Reference workload | On the installed 16 GB reference host, follow the local task procedure below. Repeat on the dedicated worker and document any differences. |

### Desktop follow-ups on the installed system

Start with the AMD desktop. Compare the GPU, bound drivers, PCI firmware findings and available audio devices in the live and installed reports. Record each of these checks separately.

- **[Window sharing](daily-use.md#screen-sharing).** Share a terminal showing a ticking clock in Chromium. Check the receiving view while another window completely covers it, first at 100% scale and again at 200%. Enlarge and shrink the terminal, drag its edge continuously for a few seconds and move it back to the first display. Check that the time advances after each change and the cover stays out of view. With no other shares active, close the terminal. Within ten seconds the receiving track should end and **Screen shared** should disappear. If either check fails, stop sharing in Chromium. Repeat once with two windows shared separately and check that closing one leaves the other stream running.
- **Sound and video.** Repeat the window recording above with **Microphone** selected. Speak a short phrase as you change the picture, then play the clip and check the words and timing. For the hardware encoder check, record a whole monitor. While recording, run `pgrep -a -x wf-recorder` and check again after a few seconds. Record whether it stayed on `h264_vaapi` or used `libx264`, then play the file. Window recording uses software encoding.
- **[USB storage](daily-use.md#usb-drives).** Plug in a labelled test drive during suspend. Note whether it wakes the computer. After unlocking, check `lsblk -o NAME,LABEL,MOUNTPOINTS` before opening Files. The drive should have no mount point. Choose **Open**, read a known file, then choose **Remove safely** and verify that the mount point disappears.
- **[USB printing](settings.md#printers).** Connect a driverless printer by USB with its network connection off. Choose **Find printers**, add it, open a one-page test PDF from Files in Papers and print. Compare the paper copy with the PDF.
- **[Firewall](settings.md#firewall).** Use two authorised machines on the same LAN and tailnet with a test service on an unused TCP port. Verify locally that it listens on both addresses. With the firewall on and no matching exceptions, try a fresh connection from the peer to each address. Both should fail. Add **Tailscale only** for that port. Only the Tailscale address should work. Remove the exception and retry both with new connections. Both should fail again. Stop the service and record any other network policy that prevented the test.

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

## 0.59.0 virtual hardware

On 1 January 2027 the [first 0.59.0 candidate](image-history.md#first-candidate) in UEFI live mode switched between Balanced and Battery Saver in Settings. QEMU did not offer Performance. The update helper held the sleep and shutdown inhibitor during the trial and released it afterward. The desktop remembered a simulated second display to the left of the first after reconnection. Removing it during confirmation left the first display usable without changing the saved configuration.

We [checked the Windows preview](install.md#repeat-the-preview-trial) with the installer and Setup files on the ISO. Both matched the checkout by SHA-256. A 32 GiB Windows test disk had no suitable gap. An expanded copy showed proposed 2 GiB and 30 GiB partitions. Back and Cancel left both overlays empty with zero writes or discards. Windows started on a new overlay of the second result. Changed-layout rejection was tested separately with synthetic disk data. Installation alongside Windows remains disabled.

The [rebuilt candidate](image-history.md#rebuilt-candidate) booted with UEFI, completed an encrypted installation and unlocked on restart. The 3 GiB QEMU guest connected to wired Ethernet, ran Linux 7.3.7-arch1-1 and created a complete checkpoint. The installed system activated 723 MiB of compressed swap and applied the [desktop resource settings](desktop-pressure.md).

No physical computer was available. Battery runtime, lid close, physical docks, real power cuts and suspend on laptop hardware remain unverified.

## Development-host results

The report ran from source on a virtual KVM host. It detected 64-bit UEFI, a usable KVM API version 12, 24,032 MiB of guest-visible RAM, QXL graphics with preferred software rendering, and a virtio Ethernet link. It found no Wi-Fi, Bluetooth or audio devices. This run exercised report collection. Physical boot, the installed desktop on bare metal, peripherals, suspend and the 16 GB reference workload remain open.
