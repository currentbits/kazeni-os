# Review a CI failure

In **Mission Control → Continuous integration**, select a run and a failed or expired job, then choose **Review failure…**. In **Studio → Fleet**, expand a CI run, select the failed job and choose the same action.

The review shows the job outcome, the failing step and exit code when recorded, and messages recognized from the saved step output. It understands common compiler output such as GCC, Clang, MSVC and TypeScript, lint messages such as Ruff and Flake8, Rust locations, Python tracebacks and test failure summaries. For other output, read the excerpt or return to the job log.

Select a message with an available source location and choose **Open in Studio**. Studio opens the file at the reported line and column in the current working tree. The review shows the run revision so you can check which commit produced the location. Edits since that revision may shift the line. Source navigation accepts project-relative paths and paths under Kazeni’s Linux or Windows guest checkout. The file must exist in the project as a regular file without symbolic links in its path.

The review reads a bounded amount of saved, redacted output from the matching local CI task. You can still see the job status and its recorded error if the job ended before producing output or the log is unavailable. Use the existing worker CI log commands for jobs whose output is stored on a remote worker.
