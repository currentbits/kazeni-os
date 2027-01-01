# Secure Boot design for Kazeni

**Proposal only.** Current [installation media](install.md) require Secure Boot off. No Kazeni boot certificate is enrolled, no signed boot chain has been qualified and the Windows layout preview changes no firmware settings. Package signatures and ISO checksums do not enable Secure Boot.

## What would be signed

- **Live and rescue media.** Sign the fallback EFI executable, systemd-boot and each bootable unified kernel image (UKI) with a dedicated release signing key. Include the expected root image digest in the signed boot payload. The early boot environment must check it before mounting the live system. Reject a missing or altered root image.
- **Installed system.** Keep Kazeni on its own EFI partition. Sign systemd-boot and its fallback copy. Replace separate kernel, initramfs and editable boot options with a signed UKI for each normal, software graphics and [checkpoint](recovery.md) boot. Each UKI would contain the EFI stub, kernel, microcode, initramfs and command line including the root, encryption and checkpoint identifiers. Keep unlock secrets out of the image. Require signed kernel modules and reject unauthorized boot extensions. The [systemd stub documentation](https://www.freedesktop.org/software/systemd/man/latest/systemd-stub.html) describes the UKI sections and command line handling.
- **Local changes.** A release signer cannot pre-sign a machine's storage identifiers or locally generated initramfs. For an initial managed pilot, require an owner-controlled hardware token for signing local UKIs after reviewing the verified inputs and intended boot configuration. Never ship a private key. Build replacements beside the running and recovery images, verify signatures and reserve space for both generations before changing the default. If signing or verification fails, keep the working entries. This design does not authenticate all contents of a writable installed root or prevent rollback to every older signed version.

## Enrollment and replacement

Limit the pilot to firmware that permits the owner to add trust without removing factory keys. Require a separate, explicit enrollment step with physical presence. Preserve the platform key, key exchange keys, existing allow and deny lists and Windows Boot Manager. Leave the TPM, Windows protection settings and Windows EFI files alone. Decline enrollment where the required trust cannot be added safely. See [Microsoft's firmware key guidance](https://learn.microsoft.com/en-us/windows-hardware/manufacture/desktop/windows-secure-boot-key-creation-and-management-guidance?view=windows-11).

Keep the release key in offline hardware under two-person control, separate from the package signer. Record certificate fingerprints, signed artifact digests and recovery contacts. Retain a protected backup and rehearse loss of the local signing token. For planned rotation, add the successor certificate first, sign replacement live, rescue, normal and recovery images, then boot each and Windows with enforcement enabled. Remove superseded trust only after verifying an independent rescue path. On compromise, halt signing, authenticate replacements through an independent channel and coordinate revocation with the firmware owner. Verify that revoked images fail even if still present on disk.

## Rescue and acceptance

Before enrollment, require a tested rescue USB and offline copies of the user's recovery keys. A boot configuration change can trigger [BitLocker recovery](https://learn.microsoft.com/en-us/windows/security/operating-system-security/data-protection/bitlocker/recovery-overview). Kazeni must never collect a Windows recovery key.

If a new image fails, select a previously verified Kazeni entry or Windows Boot Manager from the firmware menu. If Kazeni entries are unavailable, start trusted rescue media, unlock the Kazeni system locally, verify the target disk and restore a matching signed loader and UKI to the Kazeni EFI partition. After revocation, use only replacements trusted by current firmware. Stop if none are available. Never clear firmware keys or silently disable verification to make a boot succeed.

Before enablement, repeat installation, update, checkpoint restore, interrupted replacement, token loss and revocation on disposable UEFI guests and representative physical machines. Reject altered loaders, UKIs and live root images. Confirm the Windows boot files remain byte-for-byte unchanged and both systems still start after every successful transition.
