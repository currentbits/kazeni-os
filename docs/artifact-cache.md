# Remote CI artifact cache

Kazeni stores downloaded worker artifacts in a private cache on the controller. Use the usual download command for a [dispatched workflow or job](distributed.md#follow-a-dispatched-run).

```sh
python3 -m kazeni ci remote artifact DISPATCH_ID build binary --output /tmp/binary
```

The cache uses the artifact’s SHA-256 digest so identical bytes share a single copy within the project, even across jobs, workers and runs. Kazeni checks the artifact’s size and digest on download and on each reuse. A corrupted copy is fetched again.

Keep the original worker reachable. Before serving a cache hit, Kazeni contacts that worker over the pinned peer connection. The worker checks the dispatch, current CI grant and the requested artifact’s source file, then returns its size and digest. A removed registration, narrowed grant or missing source can block the download even if the cached bytes are still on disk. Older workers send the full file on every request.

Each project cache holds up to 64 MiB of artifact data and 512 files. The cache removes the least recently used copies when it needs space. Individual artifacts are limited to 4 MiB, because one reply between workers carries the whole file. The cache is separate from the [worker’s CI outputs](retention.md) and from the files you explicitly download.

## Inspect or clear the cache

Open **Continuous integration → Cache** to see how much space this project uses. **Clear cached copies** removes the local cache for this project. **Done** closes the dialog.

Run these commands from the project checkout, or pass `--repo` before `ci`.

```sh
python3 -m kazeni ci artifact-cache inspect
python3 -m kazeni ci artifact-cache clear
```

`inspect` reports the number of copies, their total size in bytes and the two limits. `clear` removes the current project’s cached copies and reports the number and size removed. Subsequent authorized downloads populate the cache again.
