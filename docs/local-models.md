# Local and shared model setup

**Model setup** in the agent setup wizard shows the memory available to Kazeni, the estimated budget for inference alongside a new Linux VM, and GPUs visible to the host. The budget uses the scheduler's desktop reserve and live memory margin. Current workloads and cgroup limits affect what is available. The VRAM figure is the largest reported capacity on one accessible GPU. Check available VRAM and backend support in your own inference server before choosing a larger model.

## Install the compact CPU model

On Linux x86-64, select **Install** and review the download and destination. The pinned Qwen3-1.7B Q8 weights and llama.cpp runtime total about 1.86 GB (1.7 GiB). Kazeni reserves an estimated 3 GiB of RAM for inference, in addition to the VM. Leave room on disk for both the staged bundle and the unpacked runtime.

The first setup can download from GitHub and Hugging Face. Kazeni checks the download sizes and pinned SHA-256 digests before activating the bundle. By default the bundle lives in `~/.local/share/kazeni/local-inference`, or under `$XDG_DATA_HOME/kazeni/local-inference` when configured. In a source checkout, `make model-setup` explicitly requests the same install.

**Verify** checks the weights, original archive and unpacked runtime without a network request. **Update or repair** installs the versions pinned by this Kazeni release and can reuse matching files. The current bundle remains available if staging fails. **Remove** deletes the per-user Kazeni bundle after confirmation. The manager refuses to replace or remove a bundle while it is serving an agent. Older source-checkout installations under `out/local-inference` remain usable and can supply verified files for the per-user install. Removing the per-user bundle can make that checkout copy available again.

Choose **Use on-device model** to prefill the agent launch. The model runs offline on this host through a private Unix socket. The agent runs its commands in the VM.

## Connect an existing model server

Use **Local API** to check the model list of an OpenAI-compatible server using an HTTP loopback URL, such as `http://127.0.0.1:8080/v1`. Select a model to prefill the agent launch. Choose a server and model that support tool calls. The server receives prompts and guest output and can forward requests. Larger models and GPU backends are installed and configured through that server.

## Use a shared model

From a project, open **Shared models** and review a registered worker's inference grant. The worker receives prompts and tool output, which can include code. The task VM and checkout stay on your computer. Dispatching the whole task instead runs its VM and checkout on the worker. See [Shared models](shared-model.md) for grant setup and revocation.
