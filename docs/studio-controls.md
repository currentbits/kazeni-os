# Studio desktop and CI operations

These [Studio operations](studio-api.md) use the local project owner session. Enable private reads to inspect desktops, requests, worker registrations and CI. Desktop and package changes also require writes.

Use `desktop_status` with a local session ID to read its state. Pass its `token` as `reviewed` to `suspend`, `resume` or `desktop_take`. Refresh the status when the token is stale. Suspension applies to eligible standalone desktops and may finish after the request returns. A resumed desktop keeps its original lease.

Use `preview` to see the desktop before sending input. `desktop_take` returns the `control` value to send with the same session ID to `desktop_key`, `desktop_type`, `desktop_click` and `desktop_release`. The desktop supervisor expires control after 60 seconds without input. Type at most 256 US keyboard characters at a time and click using desktop pixel coordinates.

Use `pending_requests` to find local package requests, conversation questions and delegation requests. For a bundled package, pass the displayed `session`, `package` and `request_id` to `package_decide` with `approve` set to true or false. A client limited with `--session` can decide a package only when its owner also adds `--only package_decide`. The supervisor checks the nonce against the active request.

Use `ci_runs` to find a local CI run and pass its ID as `run_id` to `ci_status` for job outcomes and step results. `workers` lists registered worker names from the local registry. These operations do not contact workers.
